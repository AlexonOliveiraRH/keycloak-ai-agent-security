"""
MCP Server - Model Context Protocol server exposing infrastructure management
tools with OAuth2/Keycloak authorization. Implements the MCP tool lifecycle
(initialize, tools/list, tools/call) using JSON-RPC 2.0 over HTTP.

Tools exposed:
  - list_deployments: List running deployments (scope: deployments:read)
  - create_deployment: Create a deployment (scope: deployments:write)
  - delete_deployment: Delete a deployment by ID (scope: deployments:write)
  - list_secrets: List cluster secrets (scope: secrets:read)
  - get_audit_log: Retrieve the audit trail (no scope required)
"""

from http.server import HTTPServer, BaseHTTPRequestHandler
import json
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

ENABLE_OTEL = os.environ.get("ENABLE_OTEL", "false").lower() == "true"
_otel_request_counter = None
_otel_violation_counter = None

if ENABLE_OTEL:
    try:
        from opentelemetry import metrics as otel_metrics
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.sdk.resources import Resource

        _otel_resource = Resource.create({"service.name": "mcp-server"})
        if "OTEL_EXPORTER_OTLP_ENDPOINT" not in os.environ:
            os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = (
                "http://otel-collector.monitoring.svc.cluster.local:4318"
            )
        _otel_exporter = OTLPMetricExporter()
        _otel_reader = PeriodicExportingMetricReader(
            _otel_exporter, export_interval_millis=5000,
        )
        otel_metrics.set_meter_provider(
            MeterProvider(resource=_otel_resource, metric_readers=[_otel_reader]),
        )
        _otel_meter = otel_metrics.get_meter("agent-security")
        _otel_request_counter = _otel_meter.create_counter(
            "agent_auth_requests",
            description="Agent authorization requests by decision",
        )
        _otel_violation_counter = _otel_meter.create_counter(
            "agent_scope_violations",
            description="Agent scope violation attempts",
        )
    except ImportError:
        ENABLE_OTEL = False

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
        with urllib.request.urlopen(req, timeout=5) as resp:
            result = json.loads(resp.read().decode())
            if not result.get("active", False):
                return None, "Token is not active"
            return result, None
    except urllib.error.HTTPError as e:
        return None, f"Token verification failed: {e.code}"
    except Exception as e:
        return None, f"Token verification error: {e}"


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
            "id": len(DEPLOYMENTS) + 1,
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


class MCPHandler(BaseHTTPRequestHandler):
    def _send_json(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authenticate(self):
        if not REQUIRE_AUTH:
            return {
                "sub": "anonymous",
                "scope": (
                    "deployments:read deployments:write "
                    "secrets:read secrets:write"
                ),
            }, None
        auth_header = self.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return None, "Missing or invalid Authorization header"
        token = auth_header[7:]
        return verify_token(token)

    def do_POST(self):
        content_length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(content_length).decode() if content_length > 0 else ""

        try:
            request = json.loads(raw)
        except json.JSONDecodeError:
            self._send_json(400, {
                "jsonrpc": "2.0",
                "error": {"code": -32700, "message": "Parse error"},
                "id": None,
            })
            return

        method = request.get("method", "")
        req_id = request.get("id")
        params = request.get("params", {})

        if method == "initialize":
            self._log_access("initialize", status="OK")
            self._send_json(200, {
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
            return

        if method.startswith("notifications/"):
            self.send_response(202)
            self.end_headers()
            return

        token_info, err = self._authenticate()
        if err:
            self._log_access(method, status="UNAUTHORIZED", detail=err)
            AUDIT_LOG.append({
                "action": method,
                "agent": "UNAUTHORIZED",
                "authorized": False,
                "error": err,
            })
            self._send_json(401, {
                "jsonrpc": "2.0",
                "error": {"code": -32001, "message": err},
                "id": req_id,
            })
            return

        client_id = token_info.get("azp", token_info.get("sub", "unknown"))

        if method == "tools/list":
            self._log_access("tools/list", client_id=client_id, status="OK")
            tools = [
                {
                    "name": t["name"],
                    "description": t["description"],
                    "inputSchema": t["inputSchema"],
                }
                for t in MCP_TOOLS
            ]
            self._send_json(200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": tools},
            })

        elif method == "tools/call":
            tool_name = params.get("name", "")
            arguments = params.get("arguments", {})
            result, error, error_kind = execute_tool(
                tool_name, arguments, token_info)

            if error:
                self._log_access(
                    f"tools/call:{tool_name}", client_id=client_id,
                    status="DENIED" if error_kind == "denied" else "ERROR",
                    detail=error.split(".")[0],
                )
                self._send_json(200, {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": error}],
                        "isError": True,
                        # Lets the caller tell an authorization denial apart
                        # from an operational failure. isError alone cannot.
                        "_meta": {"errorKind": error_kind},
                    },
                })
            else:
                scopes = token_info.get("scope", "")
                self._log_access(
                    f"tools/call:{tool_name}", client_id=client_id,
                    status="AUTHORIZED", detail=scopes,
                )
                self._send_json(200, {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{
                            "type": "text",
                            "text": json.dumps(result, indent=2),
                        }],
                    },
                })

        else:
            self._send_json(200, {
                "jsonrpc": "2.0",
                "error": {
                    "code": -32601,
                    "message": f"Method not found: {method}",
                },
                "id": req_id,
            })

    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"status": "healthy"})
        else:
            self._send_json(404, {"error": "Not found"})

    def _log_access(self, method, client_id=None, status=None, detail=None):
        parts = [f"[MCP-SERVER] {method}"]
        if client_id:
            parts.append(f"client={client_id}")
        else:
            parts.append("client=NONE")
        if status:
            parts.append(status)
        if detail:
            parts.append(f"({detail})")
        print(" | ".join(parts))
        if ENABLE_OTEL and _otel_request_counter:
            _otel_request_counter.add(1, {
                "client_id": client_id or "anonymous",
                "action": method,
                "decision": (status or "unknown").lower(),
            })
            if status == "DENIED" and _otel_violation_counter:
                _otel_violation_counter.add(1, {
                    "client_id": client_id or "unknown",
                    "action": method,
                    "detail": detail or "unknown",
                })

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    server = HTTPServer(("0.0.0.0", port), MCPHandler)
    mode = "SECURED (Keycloak)" if REQUIRE_AUTH else "UNSECURED (no auth)"
    print(f"MCP Server running on port {port} - Mode: {mode}")
    print(f"Protocol: JSON-RPC 2.0 over HTTP (MCP-compatible)")
    print(f"Tools: {[t['name'] for t in MCP_TOOLS]}")
    if ENABLE_OTEL:
        print(f"[OTEL] Metrics enabled -> {os.environ.get('OTEL_EXPORTER_OTLP_ENDPOINT', 'otel-collector.monitoring:4318')}")
    server.serve_forever()
