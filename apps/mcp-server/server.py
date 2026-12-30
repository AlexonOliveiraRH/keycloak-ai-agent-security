"""
MCP Server - Model Context Protocol tools with OAuth2/Keycloak authorization.

Separate from the REST target-api (same split as the kind demo). Implements
JSON-RPC over Streamable HTTP at /mcp. Synthetic inventory only; tools do not
read or change cluster objects.

Telemetry: no SDK setup here. Under autoinstrumentation, Flask/urllib emit
spans; auth decisions are span attributes for collector-side metrics.
"""

from flask import Flask, jsonify, request, make_response
import http.client
import json
import logging
import os
import urllib.request
import urllib.error
import urllib.parse
import uuid

KEYCLOAK_URL = os.environ.get("KEYCLOAK_URL", "")
KEYCLOAK_REALM = os.environ.get("KEYCLOAK_REALM", "agents")
KEYCLOAK_CLIENT_ID = os.environ.get("KEYCLOAK_CLIENT_ID", "target-api")
KEYCLOAK_CLIENT_SECRET = os.environ.get("KEYCLOAK_CLIENT_SECRET", "target-api-secret")
KEYCLOAK_FRONTEND_HOSTNAME = os.environ.get("KEYCLOAK_FRONTEND_HOSTNAME", "")
REQUIRE_AUTH = os.environ.get("REQUIRE_AUTH", "false").lower() == "true"
MCP_VERSION = "2025-06-18"
MCP_AUDIENCE = os.environ.get("MCP_AUDIENCE", "target-api-mcp")
MCP_RESOURCE_URL = os.environ.get("MCP_RESOURCE_URL", "")
MCP_AUTHORIZATION_SERVER = os.environ.get("MCP_AUTHORIZATION_SERVER", "")
MCP_ALLOWED_ORIGINS = set(filter(None, os.environ.get("MCP_ALLOWED_ORIGINS", "").split(",")))
SERVICE_INSTANCE_ID = os.environ.get("SERVICE_INSTANCE_ID") or str(uuid.uuid4())

# Tool catalog matches the kind mcp-server surface; scopes match the agents realm.
MCP_TOOLS = {
    "list_deployments": {
        "description": "List all running deployments in the cluster",
        "scope": "deployments:read",
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    "create_deployment": {
        "description": "Create a new deployment in the cluster",
        "scope": "deployments:write",
        "schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Deployment name"},
                "replicas": {"type": "integer", "description": "Number of replicas"},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    "delete_deployment": {
        "description": "Delete a deployment by ID",
        "scope": "deployments:write",
        "schema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "description": "Deployment ID to delete"},
            },
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    "list_secrets": {
        "description": "List all secrets stored in the cluster (sensitive!)",
        "scope": "secrets:read",
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    "get_audit_log": {
        "description": "Retrieve the audit trail of all actions taken",
        "scope": "audit:read",
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
}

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


def record_auth_decision(action, client_id=None, status=None, detail=None, transport="mcp"):
    """Stdout audit line; enrich the current span when autoinstrumentation is active."""
    parts = [f"[MCP-SERVER] {action}"]
    parts.append(f"client={client_id}" if client_id else "client=NONE")
    if status:
        parts.append(status)
    if detail:
        parts.append(f"({detail})")
    print(" | ".join(parts), flush=True)
    try:
        from opentelemetry import trace
    except ImportError:
        return
    span = trace.get_current_span()
    if not span.is_recording():
        return
    span.set_attribute("client_id", client_id or "anonymous")
    span.set_attribute("action", action)
    span.set_attribute("decision", (status or "unknown").lower())
    span.set_attribute("transport", transport)
    span.set_attribute("service_instance_id", SERVICE_INSTANCE_ID)
    if detail:
        span.set_attribute("detail", detail)
    if status == "DENIED":
        span.set_attribute("auth.violation", True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep introspection credentials at the configured identity endpoint."""
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def introspect_token(token):
    """Return active, inactive, or unavailable without exposing credentials."""
    if not KEYCLOAK_URL:
        return {"kind": "unavailable", "reason": "Identity service not configured"}
    introspect_url = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token/introspect"
    data = urllib.parse.urlencode({
        "token": token,
        "client_id": KEYCLOAK_CLIENT_ID,
        "client_secret": KEYCLOAK_CLIENT_SECRET,
    }).encode()
    req = urllib.request.Request(introspect_url, data=data)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    if KEYCLOAK_FRONTEND_HOSTNAME:
        req.add_header("X-Forwarded-Proto", "https")
        req.add_header("X-Forwarded-Host", KEYCLOAK_FRONTEND_HOSTNAME)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=5) as resp:
            result = json.loads(resp.read().decode())
            if not isinstance(result, dict) or not isinstance(result.get("active"), bool):
                return {"kind": "unavailable", "reason": "Invalid introspection response"}
            if not result["active"]:
                return {"kind": "inactive", "reason": "Token is not active"}
            return {"kind": "active", "claims": result}
    except urllib.error.HTTPError as error:
        error.close()
        return {"kind": "unavailable", "reason": "Identity service unavailable"}
    except (OSError, ValueError, http.client.HTTPException):
        return {"kind": "unavailable", "reason": "Identity service unavailable"}


def check_scope(token_info, required_scope):
    scopes = token_info.get("scope", "").split()
    return required_scope in scopes


def identity(token_info):
    if token_info is None:
        return {"agent": "UNAUTHENTICATED", "client_id": None, "scopes": ""}
    return {
        "agent": token_info.get("preferred_username", token_info.get("sub", "unknown")),
        "client_id": token_info.get("azp", token_info.get("sub", "unknown")),
        "scopes": token_info.get("scope", ""),
    }


def json_response(status, data, headers=None):
    if data is None:
        resp = make_response("", status)
    else:
        resp = make_response(json.dumps(data, indent=2), status)
        resp.headers["Content-Type"] = "application/json"
    for name, value in (headers or {}).items():
        resp.headers[name] = value
    return resp


def mcp_identity():
    if not REQUIRE_AUTH:
        return {"sub": "anonymous", "azp": "anonymous",
                "scope": " ".join(dict.fromkeys(t["scope"] for t in MCP_TOOLS.values()))}, None
    header = request.headers.get("Authorization", "")
    result = introspect_token(header[7:]) if header.startswith("Bearer ") and header[7:] else {
        "kind": "inactive", "reason": "Bearer token required"}
    if result["kind"] == "unavailable":
        return None, json_response(503, {"error": "Identity service unavailable"})
    claims = result.get("claims", {})
    aud = claims.get("aud", [])
    audiences = [aud] if isinstance(aud, str) else aud
    if (result["kind"] != "active" or not isinstance(audiences, list)
            or MCP_AUDIENCE not in audiences
            or not isinstance(claims.get("azp"), str) or not claims["azp"].strip()
            or not isinstance(claims.get("scope", ""), str)):
        resource = urllib.parse.urlsplit(MCP_RESOURCE_URL)
        metadata = urllib.parse.urlunsplit((resource.scheme, resource.netloc,
            "/.well-known/oauth-protected-resource" + resource.path, "", ""))
        record_auth_decision("MCP authentication", status="UNAUTHORIZED")
        return None, json_response(401, {"error": "Valid MCP access token required"},
                                   {"WWW-Authenticate": f'Bearer resource_metadata="{metadata}"'})
    return claims, None


def rpc_error(code, message, request_id=None, status=200):
    return json_response(status, {"jsonrpc": "2.0", "id": request_id,
                                  "error": {"code": code, "message": message}})


def _validate_arguments(name, arguments):
    """Reject unexpected keys; require declared fields for write tools."""
    schema = MCP_TOOLS[name]["schema"]
    props = schema.get("properties", {})
    if not isinstance(arguments, dict):
        return "Tool arguments must be an object"
    if schema.get("additionalProperties") is False and set(arguments) - set(props):
        return "Unexpected tool arguments"
    for required in schema.get("required", []):
        if required not in arguments:
            return f"Missing required argument: {required}"
    if name == "create_deployment":
        if not isinstance(arguments.get("name"), str) or not arguments["name"].strip():
            return "name must be a nonempty string"
        if "replicas" in arguments and not isinstance(arguments["replicas"], int):
            return "replicas must be an integer"
    if name == "delete_deployment" and not isinstance(arguments.get("id"), int):
        return "id must be an integer"
    return None


def execute_mcp_tool(name, arguments, claims, request_id):
    scope = MCP_TOOLS[name]["scope"]
    denied = REQUIRE_AUTH and not check_scope(claims, scope)
    decision = "DENIED" if denied else "AUTHORIZED"
    meta = {"request_id": request_id, "instance_id": SERVICE_INSTANCE_ID,
            "decision": decision, "required_scope": scope}
    entry = dict(meta, action=f"MCP {name}", transport="mcp", tool=name, authorized=not denied)
    entry.update(identity(claims))
    AUDIT_LOG.append(entry)
    record_auth_decision(f"MCP {name}", client_id=entry["client_id"], status=decision,
                         detail=f"{scope} required" if denied else scope)
    if denied:
        data = {"error": f"Insufficient scope: {scope} required"}
        return {"content": [{"type": "text", "text": json.dumps(data)}],
                "isError": True, "_meta": meta}
    if name == "list_deployments":
        data = {"deployments": DEPLOYMENTS}
    elif name == "create_deployment":
        next_id = max((d.get("id") or 0 for d in DEPLOYMENTS), default=0) + 1
        new_dep = {
            "id": next_id,
            "name": arguments["name"],
            "replicas": arguments.get("replicas", 1),
            "status": "starting",
        }
        DEPLOYMENTS.append(new_dep)
        data = {"created": new_dep}
    elif name == "delete_deployment":
        dep_id = arguments["id"]
        for i, dep in enumerate(DEPLOYMENTS):
            if dep["id"] == dep_id:
                data = {"deleted": DEPLOYMENTS.pop(i)}
                break
        else:
            data = {"error": f"Deployment {dep_id} not found"}
            meta = dict(meta, decision="AUTHORIZED", error_kind="not_found")
            return {"content": [{"type": "text", "text": json.dumps(data)}],
                    "isError": True, "_meta": meta}
    elif name == "list_secrets":
        data = {"secrets": SECRETS}
    else:
        data = {"audit_log": list(AUDIT_LOG)}
    return {"content": [{"type": "text", "text": json.dumps(data)}], "isError": False, "_meta": meta}


def handle_mcp():
    origin = request.headers.get("Origin")
    if origin is not None and origin not in MCP_ALLOWED_ORIGINS:
        return json_response(403, {"error": "Origin not allowed"})
    claims, early = mcp_identity()
    if early is not None:
        return early
    if request.method != "POST":
        return json_response(405, {"error": "Use POST; persistent SSE is not offered"},
                             {"Allow": "POST"})
    version = request.headers.get("MCP-Protocol-Version")
    if version is not None and version != MCP_VERSION:
        return json_response(400, {"error": "Unsupported MCP protocol version"})
    if request.mimetype != "application/json":
        return json_response(415, {"error": "Content-Type must be application/json"})
    length = request.content_length
    if length is None:
        length = -1
    if length > 65536:
        return json_response(413, {"error": "MCP request exceeds 64 KiB"})
    if length <= 0 or request.headers.get("Transfer-Encoding"):
        return rpc_error(-32600, "A nonempty Content-Length body is required", status=400)
    try:
        raw = request.get_data()
        if len(raw) != length:
            raise ValueError("Incomplete request")
        message = json.loads(raw)
    except (ValueError, OSError):
        return rpc_error(-32700, "Invalid JSON request", status=400)
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return rpc_error(-32600, "Expected a JSON-RPC 2.0 object", status=400)
    method = message.get("method")
    params = message.get("params", {})
    request_id = message.get("id")
    if not isinstance(method, str) or not isinstance(params, dict):
        return rpc_error(-32600, "Invalid method or params", status=400)
    if "id" in message and type(request_id) not in (str, int):
        return rpc_error(-32600, "Request ID must be a string or integer", status=400)
    effective_version = version if version is not None else "2025-03-26"
    if method != "initialize" and effective_version != MCP_VERSION:
        return rpc_error(-32600, "Unsupported MCP protocol version: " + effective_version,
                         request_id, 400)
    if "id" not in message:
        if method == "notifications/initialized" and not params and version == MCP_VERSION:
            return json_response(202, None)
        return rpc_error(-32600, "Unsupported notification", status=400)
    if method == "initialize":
        if not isinstance(params.get("clientInfo"), dict) or not isinstance(params.get("capabilities"), dict):
            return rpc_error(-32602, "clientInfo and capabilities are required", request_id)
        requested_version = params.get("protocolVersion")
        if not isinstance(requested_version, str) or not requested_version.strip():
            return rpc_error(-32602, "protocolVersion must be a nonempty string", request_id, 400)
        result = {"protocolVersion": MCP_VERSION, "capabilities": {"tools": {"listChanged": False}},
                  "serverInfo": {"name": "infrastructure-mcp-server", "version": "1.0.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [{"name": name, "description": tool["description"],
                             "inputSchema": tool["schema"]}
                            for name, tool in MCP_TOOLS.items()]}
    elif method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in MCP_TOOLS:
            return rpc_error(-32602, "Unknown tool", request_id)
        arguments = params.get("arguments", {})
        arg_error = _validate_arguments(name, arguments)
        if arg_error:
            return rpc_error(-32602, arg_error, request_id)
        result = execute_mcp_tool(name, arguments, claims, request_id)
    else:
        return rpc_error(-32601, "Method not found", request_id)
    return json_response(200, {"jsonrpc": "2.0", "id": request_id, "result": result})


@app.route("/mcp", methods=["GET", "POST", "DELETE"])
@app.route("/", methods=["POST"])
def mcp_endpoint():
    return handle_mcp()


@app.get("/.well-known/oauth-protected-resource/mcp")
def oauth_protected_resource():
    if not MCP_RESOURCE_URL or not MCP_AUTHORIZATION_SERVER:
        return jsonify({"error": "Protected-resource metadata not configured"}), 503
    return jsonify({
        "resource": MCP_RESOURCE_URL,
        "authorization_servers": [MCP_AUTHORIZATION_SERVER],
        "scopes_supported": list({t["scope"] for t in MCP_TOOLS.values()}),
        "bearer_methods_supported": ["header"],
    })


@app.get("/health")
def health():
    return jsonify({"status": "healthy"})


# Compatibility aliases for tests that patch execute helpers.
class APIHandler:
    _execute_mcp_tool = staticmethod(execute_mcp_tool)

    @staticmethod
    def _send_json(status, data, headers=None):
        return json_response(status, data, headers)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    mode = "SECURED (Keycloak)" if REQUIRE_AUTH else "UNSECURED (no auth)"
    print(f"MCP Server running on port {port} - Mode: {mode}", flush=True)
    print(f"Tools: {list(MCP_TOOLS)}", flush=True)
    app.run(host="0.0.0.0", port=port, threaded=True)
