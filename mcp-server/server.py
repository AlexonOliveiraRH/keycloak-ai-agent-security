"""
MCP Server - Model Context Protocol server exposing infrastructure management
tools with OAuth2/Keycloak authorization. Implements the MCP tool lifecycle
(initialize, tools/list, tools/call) using JSON-RPC 2.0 over HTTP.

Telemetry: no SDK setup here. Under autoinstrumentation, Flask/urllib emit
spans; auth decisions are span attributes for collector-side metrics.
Without injection the app behaves identically.
"""

from flask import Flask, jsonify, request
import http.client
import json
import logging
import os
import urllib.request
import urllib.error
import urllib.parse

KEYCLOAK_URL = os.environ.get("KEYCLOAK_URL", "")
KEYCLOAK_REALM = os.environ.get("KEYCLOAK_REALM", "agents")
KEYCLOAK_CLIENT_ID = os.environ.get("KEYCLOAK_CLIENT_ID", "target-api")
KEYCLOAK_CLIENT_SECRET = os.environ.get("KEYCLOAK_CLIENT_SECRET", "target-api-secret")
REQUIRE_AUTH = os.environ.get("REQUIRE_AUTH", "false").lower() == "true"

DEPLOYMENTS = [
    {"id": 1, "name": "payment-service", "replicas": 3, "status": "running"},
    {"id": 2, "name": "user-database", "replicas": 2, "status": "running"},
    {"id": 3, "name": "order-processor", "replicas": 5, "status": "running"},
]

SECRETS = [
    {"id": 1, "name": "db-credentials", "type": "Opaque"},
    {"id": 2, "name": "api-keys", "type": "Opaque"},
    {"id": 3, "name": "tls-cert-prod", "type": "kubernetes.io/tls"},
]

AUDIT_LOG = []

app = Flask(__name__)
logging.getLogger("werkzeug").setLevel(logging.ERROR)

MCP_TOOLS = [
    {
        "name": "list_deployments",
        "description": "List all running deployments in the cluster",
        "inputSchema": {"type": "object", "properties": {}},
        "required_scope": "deployments:read",
    },
    {
        "name": "create_deployment",
        "description": "Create a new deployment in the cluster",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Deployment name"},
                "replicas": {"type": "integer", "description": "Number of replicas"},
            },
            "required": ["name"],
        },
        "required_scope": "deployments:write",
    },
    {
        "name": "delete_deployment",
        "description": "Delete a deployment by ID",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "description": "Deployment ID to delete"},
            },
            "required": ["id"],
        },
        "required_scope": "deployments:write",
    },
    {
        "name": "list_secrets",
        "description": "List all secrets stored in the cluster (sensitive!)",
        "inputSchema": {"type": "object", "properties": {}},
        "required_scope": "secrets:read",
    },
    {
        "name": "get_audit_log",
        "description": "Retrieve the audit trail of all actions taken",
        "inputSchema": {"type": "object", "properties": {}},
        "required_scope": None,
    },
]


def record_auth_decision(method, client_id=None, status=None, detail=None,
                         decision=True):
    """Stdout audit line; enrich the current span when autoinstrumentation is active.

    decision=False keeps the stdout line but leaves the span untagged, so
    calls that make no authorization decision stay out of the auth metrics.
    """
    parts = [f"[MCP-SERVER] {method}"]
    parts.append(f"client={client_id}" if client_id else "client=NONE")
    if status:
        parts.append(status)
    if detail:
        parts.append(f"({detail})")
    print(" | ".join(parts), flush=True)
    if not decision:
        return
    try:
        from opentelemetry import trace
    except ImportError:
        return
    span = trace.get_current_span()
    if not span.is_recording():
        return
    span.set_attribute("client_id", client_id or "anonymous")
    span.set_attribute("action", method)
    span.set_attribute("decision", (status or "unknown").lower())
    span.set_attribute("transport", "mcp")
    if detail:
        span.set_attribute("detail", detail)
    if status == "DENIED":
        span.set_attribute("auth.violation", True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep introspection at the configured identity endpoint."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def verify_token(token):
    if not KEYCLOAK_URL:
        return None, "Keycloak URL not configured"
    introspect_url = (
        f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}"
        f"/protocol/openid-connect/token/introspect"
    )
    data = urllib.parse.urlencode({
        "token": token,
        "client_id": KEYCLOAK_CLIENT_ID,
        "client_secret": KEYCLOAK_CLIENT_SECRET,
    }).encode()
    req = urllib.request.Request(introspect_url, data=data)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=5) as resp:
            result = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        e.close()
        return None, "Identity service unavailable"
    except (OSError, ValueError, http.client.HTTPException):
        return None, "Identity service unavailable"
    if not isinstance(result, dict) or not isinstance(result.get("active"), bool):
        return None, "Identity service unavailable"
    if not result["active"]:
        return None, "Token is not active"
    return result, None


def check_scope(token_info, required_scope):
    if not required_scope:
        return True
    scopes = token_info.get("scope", "").split()
    return required_scope in scopes


def execute_tool(name, arguments, token_info):
    """Run a tool call.

    Returns (result, error, error_kind). error_kind separates an
    authorization denial from an operational failure so that a missing
    deployment is not reported as a scope violation.
    """
    tool = next((t for t in MCP_TOOLS if t["name"] == name), None)
    if not tool:
        return None, f"Unknown tool: {name}", "unknown_tool"

    agent_label = "UNKNOWN (no auth)"
    client_id = None
    scopes = None
    if token_info:
        agent_label = token_info.get("azp", token_info.get("sub", "unknown"))
        client_id = token_info.get("azp", "unknown")
        scopes = token_info.get("scope", "")

    if REQUIRE_AUTH and tool["required_scope"]:
        if not check_scope(token_info, tool["required_scope"]):
            AUDIT_LOG.append({
                "action": f"tools/call:{name}",
                "agent": agent_label,
                "client_id": client_id,
                "authorized": False,
                "error": f"SCOPE VIOLATION: {tool['required_scope']} not granted",
            })
            return None, (
                f"Insufficient scope: {tool['required_scope']} required. "
                f"This attempt has been logged."
            ), "denied"

    AUDIT_LOG.append({
        "action": f"tools/call:{name}",
        "agent": agent_label,
        "client_id": client_id,
        "scopes": scopes,
        "authorized": True,
    })

    if name == "list_deployments":
        return {"deployments": DEPLOYMENTS}, None, None
    elif name == "create_deployment":
        new_dep = {
            "id": max((d["id"] for d in DEPLOYMENTS), default=0) + 1,
            "name": arguments.get("name", "new-service"),
            "replicas": arguments.get("replicas", 1),
            "status": "starting",
        }
        DEPLOYMENTS.append(new_dep)
        return {"created": new_dep}, None, None
    elif name == "delete_deployment":
        dep_id = arguments.get("id")
        for i, d in enumerate(DEPLOYMENTS):
            if d["id"] == dep_id:
                removed = DEPLOYMENTS.pop(i)
                return {"deleted": removed}, None, None
        return None, f"Deployment {dep_id} not found", "not_found"
    elif name == "list_secrets":
        return {"secrets": SECRETS}, None, None
    elif name == "get_audit_log":
        return {"audit_log": AUDIT_LOG}, None, None
    return None, f"Unknown tool: {name}", "unknown_tool"


def authenticate():
    if not REQUIRE_AUTH:
        return {
            "sub": "anonymous",
            "scope": (
                "deployments:read deployments:write "
                "secrets:read secrets:write"
            ),
        }, None
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None, "Missing or invalid Authorization header"
    return verify_token(auth_header[7:])


@app.get("/health")
def health():
    return jsonify({"status": "healthy"})


@app.post("/")
@app.post("/mcp")
def mcp_rpc():
    raw = request.get_data(as_text=True) or ""
    try:
        rpc = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return jsonify({
            "jsonrpc": "2.0",
            "error": {"code": -32700, "message": "Parse error"},
            "id": None,
        }), 400

    method = rpc.get("method", "")
    req_id = rpc.get("id")
    params = rpc.get("params", {})

    if method == "initialize":
        # Runs before authentication: not an authorization decision.
        record_auth_decision("initialize", status="OK", decision=False)
        return jsonify({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": "infrastructure-mcp-server",
                    "version": "1.0.0",
                },
            },
        })

    if method.startswith("notifications/"):
        return ("", 202)

    token_info, err = authenticate()
    if err:
        record_auth_decision(method, status="UNAUTHORIZED", detail=err)
        AUDIT_LOG.append({
            "action": method,
            "agent": "UNAUTHORIZED",
            "authorized": False,
            "error": err,
        })
        return jsonify({
            "jsonrpc": "2.0",
            "error": {"code": -32001, "message": err},
            "id": req_id,
        }), 401

    client_id = token_info.get("azp", token_info.get("sub", "unknown"))

    if method == "tools/list":
        record_auth_decision("tools/list", client_id=client_id, status="OK")
        tools = [
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
            }
            for t in MCP_TOOLS
        ]
        return jsonify({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": tools},
        })

    if method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments", {})
        result, error, error_kind = execute_tool(tool_name, arguments, token_info)

        if error:
            record_auth_decision(
                f"tools/call:{tool_name}", client_id=client_id,
                status="DENIED" if error_kind == "denied" else "ERROR",
                detail=error.split(".")[0],
            )
            return jsonify({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": error}],
                    "isError": True,
                    "_meta": {"errorKind": error_kind},
                },
            })

        scopes = token_info.get("scope", "")
        record_auth_decision(
            f"tools/call:{tool_name}", client_id=client_id,
            status="AUTHORIZED", detail=scopes,
        )
        return jsonify({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{
                    "type": "text",
                    "text": json.dumps(result, indent=2),
                }],
            },
        })

    return jsonify({
        "jsonrpc": "2.0",
        "error": {
            "code": -32601,
            "message": f"Method not found: {method}",
        },
        "id": req_id,
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    mode = "SECURED (Keycloak)" if REQUIRE_AUTH else "UNSECURED (no auth)"
    print(f"MCP Server running on port {port} - Mode: {mode}")
    print("Protocol: JSON-RPC 2.0 over HTTP (MCP-compatible)")
    print(f"Tools: {[t['name'] for t in MCP_TOOLS]}")
    app.run(host="0.0.0.0", port=port, threaded=True)
