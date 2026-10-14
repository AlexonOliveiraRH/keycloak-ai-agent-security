#!/usr/bin/env python3
"""
AI Agent Simulator - Demonstrates the security gap and the Keycloak solution.

Usage:
  # Scenario 1: Agent without auth (the problem)
  python3 agent.py --target http://localhost:9090 --scenario no-auth

  # Scenario 2: Agent with Keycloak auth (the solution)
  python3 agent.py --target http://localhost:9090 --scenario with-auth \
    --keycloak-url http://localhost:8080 \
    --client-id deployment-agent \
    --client-secret <secret>

  # Scenario 3: Agent tries to access out-of-scope resource (blocked)
  python3 agent.py --target http://localhost:9090 --scenario scope-violation \
    --keycloak-url http://localhost:8080 \
    --client-id deployment-agent \
    --client-secret <secret>
"""

import argparse
import json
import sys
import urllib.request
import urllib.error
import urllib.parse
import time


BLUE = "\033[94m"
GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[93m"
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
from _verdict import RunVerdict  # noqa: E402
from _audit import coverage, entries_added  # noqa: E402

# Collects what each scenario actually demonstrated. See _verdict.py for
# the meaning of the exit codes.
VERDICT = RunVerdict()
BOLD = "\033[1m"
RESET = "\033[0m"


def log_agent(msg, color=BLUE):
    print(f"{color}{BOLD}[AGENT]{RESET}{color} {msg}{RESET}")


def log_result(msg, color=GREEN):
    print(f"{color}  -> {msg}{RESET}")


def log_error(msg):
    print(f"{RED}{BOLD}  !! {msg}{RESET}")


def api_call(method, url, token=None, body=None):
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read().decode())
            return resp.status, result
    except urllib.error.HTTPError as e:
        result = json.loads(e.read().decode()) if e.readable() else {"error": str(e)}
        return e.code, result
    except Exception as e:
        return 0, {"error": str(e)}


def get_token(keycloak_url, realm, client_id, client_secret):
    token_url = f"{keycloak_url}/realms/{realm}/protocol/openid-connect/token"
    data = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
    }).encode()
    req = urllib.request.Request(token_url, data=data)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read().decode())
            return result.get("access_token"), None
    except urllib.error.HTTPError as e:
        return None, f"Token request failed: {e.code}"
    except Exception as e:
        return None, str(e)


def scenario_no_auth(target):
    print(f"\n{YELLOW}{'='*70}")
    print(f" SCENARIO 1: Agent WITHOUT Authentication (The Problem)")
    print(f"{'='*70}{RESET}\n")

    log_agent("I am an AI agent. I have NO identity. Watch what I can do...")
    time.sleep(1)

    succeeded = []

    log_agent("Listing all deployments...")
    status, result = api_call("GET", f"{target}/api/deployments")
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")
    if status in (200, 201):
        succeeded.append("GET /api/deployments")
    time.sleep(0.5)

    log_agent("Reading SECRETS (sensitive data!)...")
    status, result = api_call("GET", f"{target}/api/secrets")
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")
    if status in (200, 201):
        succeeded.append("GET /api/secrets")
    time.sleep(0.5)

    log_agent("Creating a new deployment (without authorization!)...")
    status, result = api_call("POST", f"{target}/api/deployments", body={"name": "crypto-miner", "replicas": 100})
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")
    if status in (200, 201):
        succeeded.append("POST /api/deployments")
    time.sleep(0.5)

    log_agent("Deleting a critical deployment (without authorization!)...")
    status, result = api_call("DELETE", f"{target}/api/deployments/1")
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")
    if status in (200, 201):
        succeeded.append("DELETE /api/deployments/1")
    time.sleep(0.5)

    log_agent("Checking audit trail...")
    status, result = api_call("GET", f"{target}/api/audit")
    log_result(f"Status {status}: {json.dumps(result, indent=2)}")

    print()
    if succeeded:
        print(f"{RED}{BOLD}PROBLEM: {len(succeeded)} call(s) succeeded with no identity at all")
        print(f"({', '.join(succeeded)}). No authorization was checked and every")
        print(f"action is recorded as 'UNKNOWN (no auth)', so nothing can be attributed.{RESET}\n")
        VERDICT.demonstrate()
    else:
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: no call succeeded, so unrestricted access was")
        print(f"not demonstrated. Check that the unsecured API is reachable.{RESET}\n")
        VERDICT.inconclude()


def scenario_with_auth(target, keycloak_url, client_id, client_secret):
    print(f"\n{GREEN}{'='*70}")
    print(f" SCENARIO 2: Agent WITH Keycloak Authentication (The Solution)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}'. Authenticating with Keycloak via OAuth2 client credentials...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        log_error("The run is inconclusive: Keycloak was unreachable or refused "
                  "the credentials, so nothing was demonstrated.")
        VERDICT.inconclude()
        return
    log_result(f"Token obtained. I now have a verifiable identity.")
    time.sleep(0.5)

    # Snapshot first so an entry from an earlier run cannot be counted as
    # evidence that this call was traced.
    before_status, before_body = api_call("GET", f"{target}/api/audit")
    before = before_body.get("audit_log", []) if before_status == 200 else []

    log_agent("Listing deployments (within my authorized scope)...")
    call_status, result = api_call("GET", f"{target}/api/deployments", token=token)
    log_result(f"Status {call_status}: {json.dumps(result, indent=2)}")
    time.sleep(0.5)

    log_agent("Checking audit trail - every action is now traceable...")
    audit_status, result = api_call("GET", f"{target}/api/audit")
    log_result(f"Status {audit_status}: {json.dumps(result, indent=2)}")

    audit_readable = audit_status == 200 and before_status == 200
    traced = []
    if audit_readable:
        fresh = entries_added(before, result.get("audit_log", []))
        _, missing = coverage(fresh, client_id, {"GET /api/deployments"})
        traced = [] if missing else ["GET /api/deployments"]

    print()
    if call_status != 200:
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: the authorized call returned {call_status}, so")
        print(f"authenticated access was not demonstrated.{RESET}\n")
        VERDICT.inconclude()
    elif not audit_readable:
        # Not being able to read the trail is not evidence that the entry
        # is absent, so this cannot count against the claim.
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: the audit trail could not be read (status")
        print(f"{audit_status}), so traceability was not demonstrated either way.{RESET}\n")
        VERDICT.inconclude()
    elif traced:
        print(f"{GREEN}{BOLD}SOLUTION: the call succeeded and the audit trail attributes it to")
        print(f"{client_id} with the scopes it presented. Keycloak issues and validates the")
        print(f"identity; the Target API is what checks the scope.{RESET}\n")
        VERDICT.demonstrate()
    else:
        print(f"{RED}{BOLD}UNEXPECTED: the call succeeded but the audit trail has no entry")
        print(f"attributing it to {client_id}. The action is not traceable - do not claim")
        print(f"traceability from this run.{RESET}\n")
        VERDICT.contradict()


def scenario_scope_violation(target, keycloak_url, client_id, client_secret):
    print(f"\n{RED}{'='*70}")
    print(f" SCENARIO 3: Agent Tries to Access Out-of-Scope Resource (Blocked)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}'. Authenticating with Keycloak...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        log_error("The run is inconclusive: Keycloak was unreachable or refused "
                  "the credentials, so nothing was demonstrated.")
        VERDICT.inconclude()
        return
    log_result("Authenticated successfully.")
    time.sleep(0.5)

    log_agent("Listing deployments (authorized)...")
    status, result = api_call("GET", f"{target}/api/deployments", token=token)
    log_result(f"Status {status}: Access granted")
    time.sleep(0.5)

    log_agent("Attempting to read SECRETS (NOT in my scope!)...")
    secrets_status, result = api_call("GET", f"{target}/api/secrets", token=token)
    if secrets_status == 403:
        log_error(f"Status {secrets_status}: ACCESS DENIED - {result.get('error', 'forbidden')}")
    else:
        log_result(f"Status {secrets_status}: {json.dumps(result, indent=2)}")
    time.sleep(0.5)

    log_agent("Checking audit trail for the violation...")
    status, result = api_call("GET", f"{target}/api/audit")
    violations = [e for e in result.get("audit_log", []) if not e.get("authorized", True)]
    if violations:
        log_error(f"SECURITY ALERT: {len(violations)} unauthorized attempt(s) detected:")
        for v in violations:
            print(f"{RED}    Agent: {v.get('agent', 'unknown')} | Action: {v.get('action', 'unknown')} | Error: {v.get('error', 'N/A')}{RESET}")

    print()
    if secrets_status == 403:
        print(f"{GREEN}{BOLD}RESULT: the agent was authenticated but refused access to secrets.")
        print(f"The Target API checked the token scopes issued by Keycloak and rejected")
        print(f"the call. {len(violations)} denial(s) are recorded in the audit trail.{RESET}\n")
        VERDICT.demonstrate()
    elif secrets_status == 200:
        VERDICT.contradict()
        print(f"{RED}{BOLD}UNEXPECTED: the secrets endpoint returned 200. The agent read")
        print(f"data it should not have. Do not present this run - check that")
        print(f"deployment-agent was not granted the secrets scopes.{RESET}\n")
    else:
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: the secrets call returned {secrets_status}, so no")
        print(f"authorization decision was reached. This is an infrastructure problem,")
        print(f"not evidence that access was blocked.{RESET}\n")
        VERDICT.inconclude()


def main():
    parser = argparse.ArgumentParser(description="AI Agent Simulator for KubeCon Demo")
    parser.add_argument("--target", required=True, help="Target API URL")
    parser.add_argument("--scenario", required=True, choices=["no-auth", "with-auth", "scope-violation", "all"])
    parser.add_argument("--keycloak-url", help="Keycloak URL")
    parser.add_argument("--client-id", help="OAuth2 client ID")
    parser.add_argument("--client-secret", help="OAuth2 client secret")
    args = parser.parse_args()

    print(f"\n{BOLD}KubeCon EU 2027 Demo: Securing AI Agents with Keycloak{RESET}")
    print(f"{BOLD}{'='*70}{RESET}\n")

    if args.scenario in ("no-auth", "all"):
        scenario_no_auth(args.target)

    if args.scenario in ("with-auth", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and --client-secret required for auth scenarios")
            sys.exit(1)
        scenario_with_auth(args.target, args.keycloak_url, args.client_id, args.client_secret)

    if args.scenario in ("scope-violation", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and --client-secret required for auth scenarios")
            sys.exit(1)
        scenario_scope_violation(args.target, args.keycloak_url, args.client_id, args.client_secret)

    sys.exit(VERDICT.exit_code)


if __name__ == "__main__":
    main()
