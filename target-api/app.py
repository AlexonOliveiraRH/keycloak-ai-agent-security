"""
Target API - Simulates a sensitive infrastructure API that AI agents interact with.
Demonstrates the security gap when agents operate without identity controls.

Telemetry: no SDK setup here. Under autoinstrumentation (opentelemetry-instrument
or an operator inject), Flask/urllib emit spans; auth decisions are attached as
span attributes for the collector to turn into metrics. Without injection the
app behaves identically.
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


def record_auth_decision(action, client_id=None, status=None, detail=None, transport="rest"):
    """Stdout audit line; enrich the current span when autoinstrumentation is active."""
    parts = [f"[TARGET-API] {action}"]
    parts.append(f"client={client_id}" if client_id else "client=NONE")
    if status:
        parts.append(status)
    if detail:
        parts.append(f"({detail})")
    # flush=True: container stdout is block-buffered without a TTY.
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
    introspect_url = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token/introspect"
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
    scopes = token_info.get("scope", "").split()
    return required_scope in scopes


def identity(token_info):
    if not REQUIRE_AUTH:
        return "UNKNOWN (no auth)", None, None
    return (
        token_info.get("preferred_username",
                       token_info.get("sub", "unknown")),
        token_info.get("azp", "unknown"),
        token_info.get("scope", ""),
    )


def audit(decision, action, agent="UNKNOWN", client_id=None, scopes=None,
          required_scope=None, reason=None):
    """Record the outcome that was actually enforced."""
    entry = {
        "action": action,
        "agent": agent,
        "decision": decision,
        "authorized": decision == "allowed",
    }
    if client_id:
        entry["client_id"] = client_id
    if scopes is not None:
        entry["scopes"] = scopes
    if required_scope:
        entry["required_scope"] = required_scope
    if reason:
        entry["error"] = reason
    if not REQUIRE_AUTH:
        entry["note"] = "NO AUTHENTICATION ENFORCED"
    AUDIT_LOG.append(entry)


def authenticate():
    if not REQUIRE_AUTH:
        return {
            "sub": "anonymous",
            "scope": "deployments:read deployments:write secrets:read secrets:write",
        }, None

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None, "Missing or invalid Authorization header"

    return verify_token(auth_header[7:])


@app.get("/health")
def health():
    return jsonify({"status": "healthy"})


@app.get("/api/audit")
def get_audit():
    return jsonify({"audit_log": AUDIT_LOG})


@app.get("/api/deployments")
def list_deployments():
    action = f"GET {request.path}"
    token_info, err = authenticate()
    if err:
        record_auth_decision(action, status="UNAUTHORIZED", detail=err)
        audit("unauthenticated", action, agent="UNAUTHENTICATED", reason=err)
        return jsonify({"error": err}), 401

    agent, client_id, scopes = identity(token_info)
    if REQUIRE_AUTH and not check_scope(token_info, "deployments:read"):
        record_auth_decision(action, client_id=client_id, status="DENIED",
                             detail="deployments:read required")
        audit("denied", action, agent, client_id, scopes,
              required_scope="deployments:read",
              reason="SCOPE VIOLATION: deployments:read not granted")
        return jsonify({"error": "Insufficient scope: deployments:read required"}), 403

    record_auth_decision(action, client_id=client_id, status="AUTHORIZED", detail=scopes)
    audit("allowed", action, agent, client_id, scopes, required_scope="deployments:read")
    return jsonify({"deployments": DEPLOYMENTS})


@app.get("/api/secrets")
def list_secrets():
    action = f"GET {request.path}"
    token_info, err = authenticate()
    if err:
        record_auth_decision(action, status="UNAUTHORIZED", detail=err)
        audit("unauthenticated", action, agent="UNAUTHENTICATED", reason=err)
        return jsonify({"error": err}), 401

    agent, client_id, scopes = identity(token_info)
    if REQUIRE_AUTH and not check_scope(token_info, "secrets:read"):
        record_auth_decision(action, client_id=client_id, status="DENIED",
                             detail="secrets:read required")
        audit("denied", action, agent, client_id, scopes,
              required_scope="secrets:read",
              reason="SCOPE VIOLATION: secrets:read not granted")
        return jsonify({
            "error": "Insufficient scope: secrets:read required. This attempt has been logged."
        }), 403

    record_auth_decision(action, client_id=client_id, status="AUTHORIZED", detail=scopes)
    audit("allowed", action, agent, client_id, scopes, required_scope="secrets:read")
    return jsonify({"secrets": SECRETS})


@app.post("/api/deployments")
def create_deployment():
    action = f"POST {request.path}"
    token_info, err = authenticate()
    if err:
        record_auth_decision(action, status="UNAUTHORIZED", detail=err)
        audit("unauthenticated", action, agent="UNAUTHENTICATED", reason=err)
        return jsonify({"error": err}), 401

    agent, client_id, scopes = identity(token_info)
    if REQUIRE_AUTH and not check_scope(token_info, "deployments:write"):
        record_auth_decision(action, client_id=client_id, status="DENIED",
                             detail="deployments:write required")
        audit("denied", action, agent, client_id, scopes,
              required_scope="deployments:write",
              reason="SCOPE VIOLATION: deployments:write not granted")
        return jsonify({"error": "Insufficient scope: deployments:write required"}), 403

    body = request.get_json(silent=True) or {}
    new_dep = {
        "id": max((d["id"] for d in DEPLOYMENTS), default=0) + 1,
        "name": body.get("name", "new-service"),
        "replicas": body.get("replicas", 1),
        "status": "starting",
    }
    DEPLOYMENTS.append(new_dep)
    record_auth_decision(action, client_id=client_id, status="AUTHORIZED", detail=scopes)
    audit("allowed", action, agent, client_id, scopes, required_scope="deployments:write")
    return jsonify({"created": new_dep}), 201


@app.delete("/api/deployments/<int:dep_id>")
def delete_deployment(dep_id):
    action = f"DELETE /api/deployments/{dep_id}"
    token_info, err = authenticate()
    if err:
        record_auth_decision(action, status="UNAUTHORIZED", detail=err)
        audit("unauthenticated", action, agent="UNAUTHENTICATED", reason=err)
        return jsonify({"error": err}), 401

    agent, client_id, scopes = identity(token_info)
    if REQUIRE_AUTH and not check_scope(token_info, "deployments:write"):
        record_auth_decision(action, client_id=client_id, status="DENIED",
                             detail="deployments:write required")
        audit("denied", action, agent, client_id, scopes,
              required_scope="deployments:write",
              reason="SCOPE VIOLATION: deployments:write not granted")
        return jsonify({"error": "Insufficient scope: deployments:write required"}), 403

    for i, d in enumerate(DEPLOYMENTS):
        if d["id"] == dep_id:
            removed = DEPLOYMENTS.pop(i)
            record_auth_decision(action, client_id=client_id, status="AUTHORIZED",
                                 detail=scopes)
            audit("allowed", action, agent, client_id, scopes,
                  required_scope="deployments:write")
            return jsonify({"deleted": removed})

    # Authorization succeeded; the resource simply does not exist.
    record_auth_decision(action, client_id=client_id, status="ERROR",
                         detail=f"deployment {dep_id} not found")
    audit("allowed", action, agent, client_id, scopes, required_scope="deployments:write")
    return jsonify({"error": f"Deployment {dep_id} not found"}), 404


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "9090"))
    mode = "SECURED (Keycloak)" if REQUIRE_AUTH else "UNSECURED (no auth)"
    print(f"Target API running on port {port} - Mode: {mode}")
    app.run(host="0.0.0.0", port=port, threaded=True)
