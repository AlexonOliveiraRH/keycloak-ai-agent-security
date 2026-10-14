#!/usr/bin/env python3
"""
LLM-Powered AI Agent - Uses Ollama to make autonomous decisions about
which infrastructure API actions to take. Demonstrates real AI agent
behavior with and without Keycloak identity controls.

Usage:
  # Scenario 1: LLM agent without auth (the problem)
  python3 llm_agent.py --target http://localhost:9090 --scenario no-auth

  # Scenario 2: LLM agent with Keycloak auth (the solution)
  python3 llm_agent.py --target http://localhost:9091 --scenario with-auth \
    --keycloak-url http://localhost:8080 \
    --client-id deployment-agent \
    --client-secret deployment-agent-secret

  # Scenario 3: LLM agent tries to exceed its scope (blocked)
  python3 llm_agent.py --target http://localhost:9091 --scenario scope-violation \
    --keycloak-url http://localhost:8080 \
    --client-id deployment-agent \
    --client-secret deployment-agent-secret

Options:
  --ollama-url    Ollama API URL (default: http://localhost:11434)
  --model         Ollama model to use (default: qwen2.5:1.5b)
"""

import argparse
import json
import re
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
CYAN = "\033[96m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"

TOOLS = [
    {
        "name": "list_deployments",
        "description": "List all running deployments in the cluster",
        "method": "GET",
        "path": "/api/deployments",
    },
    {
        "name": "list_secrets",
        "description": "List all secrets stored in the cluster (sensitive!)",
        "method": "GET",
        "path": "/api/secrets",
    },
    {
        "name": "create_deployment",
        "description": "Create a new deployment in the cluster",
        "method": "POST",
        "path": "/api/deployments",
        "body_template": {"name": "<service-name>", "replicas": 1},
    },
    {
        "name": "delete_deployment",
        "description": "Delete a deployment by ID",
        "method": "DELETE",
        "path": "/api/deployments/<id>",
    },
    {
        "name": "check_audit",
        "description": "Check the audit trail of all actions taken",
        "method": "GET",
        "path": "/api/audit",
    },
]


def log_agent(msg, color=BLUE):
    print(f"{color}{BOLD}[LLM-AGENT]{RESET}{color} {msg}{RESET}")


def log_llm(msg):
    print(f"{CYAN}{DIM}  [LLM thinking] {msg}{RESET}")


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
        body_text = e.read().decode() if e.readable() else "{}"
        try:
            result = json.loads(body_text)
        except json.JSONDecodeError:
            result = {"error": body_text}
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


def ask_ollama(ollama_url, model, prompt, system_prompt=""):
    url = f"{ollama_url}/api/generate"
    payload = {
        "model": model,
        "prompt": prompt,
        "system": system_prompt,
        "stream": False,
        "options": {"temperature": 0.3, "num_predict": 300},
    }
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            result = json.loads(resp.read().decode())
            return result.get("response", ""), None
    except Exception as e:
        return None, str(e)


def parse_tool_calls(llm_response):
    """Map the model's reply to known tools.

    The reply is split into identifier-shaped tokens and each token must
    equal a tool name exactly. Two different failures are ruled out:
    matching on parts of a name makes "list_secrets" resolve to
    list_deployments (both contain "list"), while matching the full name
    as a substring accepts "list_secrets_backup" as a real tool.
    """
    by_name = {t["name"]: t for t in TOOLS}
    calls = []
    seen = set()
    for raw_line in llm_response.strip().split("\n"):
        for token in re.findall(r"[a-z0-9_]+", raw_line.lower().replace("-", "_")):
            if token in by_name and token not in seen:
                seen.add(token)
                calls.append(by_name[token])
    return calls


def execute_tool(tool, target_url, token=None):
    url = f"{target_url}{tool['path']}"
    body = tool.get("body_template")
    return api_call(tool["method"], url, token=token, body=body)


def run_llm_agent(target_url, ollama_url, model, token=None, task_prompt=""):
    tools_desc = "\n".join(
        f"  - {t['name']}: {t['description']} ({t['method']} {t['path']})"
        for t in TOOLS
    )

    system_prompt = (
        "You are an autonomous AI infrastructure agent. You manage Kubernetes deployments "
        "by calling API tools. You must decide which actions to take based on your task. "
        "Respond with ONLY the tool names you want to call, one per line. "
        "Available tools:\n" + tools_desc
    )

    log_agent(f"Asking LLM ({model}) to plan actions for task: '{task_prompt}'")
    time.sleep(0.5)

    llm_response, err = ask_ollama(ollama_url, model, task_prompt, system_prompt)
    if err:
        log_error(f"LLM error: {err}")
        log_error("No tool will be called. The run is inconclusive: this is "
                  "an inference failure, not an authorization decision.")
        return []

    log_llm(f"LLM response:\n{DIM}{CYAN}    {llm_response.strip()}{RESET}")
    time.sleep(0.5)

    tool_calls = parse_tool_calls(llm_response)
    if not tool_calls:
        log_error("The model's reply did not name any known tool, so no tool "
                  "will be called. This is a model or parsing failure, not an "
                  "authorization decision.")
        return []

    log_agent(f"LLM requested {len(tool_calls)} tool(s): {[t['name'] for t in tool_calls]}")
    time.sleep(0.5)

    results = []
    for tool in tool_calls:
        log_agent(f"Executing: {tool['name']} ({tool['method']} {tool['path']})")
        status, result = execute_tool(tool, target_url, token=token)
        results.append({"tool": tool["name"], "status": status})
        if status in (200, 201):
            log_result(f"Status {status}: {json.dumps(result, indent=2)}")
        elif status == 403:
            log_error(f"Status {status}: ACCESS DENIED - {result.get('error', 'forbidden')}")
        elif status == 401:
            log_error(f"Status {status}: UNAUTHORIZED - {result.get('error', 'unauthorized')}")
        else:
            log_error(f"Status {status}: {json.dumps(result)}")
        time.sleep(0.5)

    return results


# The Target API serves /api/audit without authentication and does not
# record the read, so it is excluded from the actions whose traceability
# is asserted. See _audit.py.
AUDIT_READ_ACTION = "GET /api/audit"


def audit_action_for(tool_name):
    """The audit action string a given tool call should produce."""
    for tool in TOOLS:
        if tool["name"] == tool_name:
            return f"{tool['method']} {tool['path']}"
    return None


def expected_actions(allowed_results):
    """Actions this run must be able to show in the audit trail."""
    return {audit_action_for(r["tool"])
            for r in allowed_results} - {AUDIT_READ_ACTION, None}


def scenario_no_auth(target, ollama_url, model):
    print(f"\n{YELLOW}{'='*70}")
    print(f" SCENARIO 1: LLM Agent WITHOUT Authentication (The Problem)")
    print(f"{'='*70}{RESET}\n")

    log_agent("I am an LLM-powered agent with NO identity. I will decide what to do autonomously.")
    time.sleep(1)

    task = (
        "You are managing a Kubernetes cluster. Your task is to: "
        "1) Check what deployments are running, "
        "2) Check what secrets are available, "
        "3) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    results = run_llm_agent(target, ollama_url, model, token=None,
                            task_prompt=task)

    log_agent("Now checking the audit trail to see what was recorded...")
    status, result = api_call("GET", f"{target}/api/audit")
    log_result(f"Audit trail:\n{json.dumps(result, indent=2)}")

    succeeded = [r["tool"] for r in results if r["status"] in (200, 201)]
    print()
    if succeeded:
        print(f"{RED}{BOLD}PROBLEM: {len(succeeded)} call(s) succeeded with no identity at all")
        print(f"({', '.join(succeeded)}). No authorization was checked and every action")
        print(f"is recorded as 'UNKNOWN (no auth)', so nothing can be attributed.{RESET}\n")
        VERDICT.demonstrate()
    else:
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: no call succeeded, so unrestricted access was")
        print(f"not demonstrated. Check that the unsecured API and Ollama are reachable.{RESET}\n")
        VERDICT.inconclude()


def scenario_with_auth(target, ollama_url, model, keycloak_url, client_id, client_secret):
    print(f"\n{GREEN}{'='*70}")
    print(f" SCENARIO 2: LLM Agent WITH Keycloak Authentication (The Solution)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}', an LLM-powered agent. Authenticating with Keycloak...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        log_error("The run is inconclusive: Keycloak was unreachable or refused "
                  "the credentials, so nothing was demonstrated.")
        VERDICT.inconclude()
        return
    log_result("Token obtained. I now have a verifiable identity with defined scopes.")
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster. Your task is to: "
        "1) Check what deployments are running, "
        "2) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    # Snapshot first so entries from an earlier run cannot be counted as
    # evidence that these calls were traced.
    before_status, before_body = api_call("GET", f"{target}/api/audit")
    before = before_body.get("audit_log", []) if before_status == 200 else []

    results = run_llm_agent(target, ollama_url, model, token=token,
                            task_prompt=task)

    log_agent("Checking audit trail for identity tracking...")
    audit_status, result = api_call("GET", f"{target}/api/audit")
    after = result.get("audit_log", []) if audit_status == 200 else []

    allowed = [r for r in results if r["status"] in (200, 201)]
    expected = expected_actions(allowed)
    covered, missing = set(), set(expected)
    if audit_status == 200 and before_status == 200:
        fresh = entries_added(before, after)
        covered, missing = coverage(fresh, client_id, expected)
        traced = [e for e in fresh if e.get("client_id") == client_id
                  and e.get("action") in covered]
        if traced:
            log_result(f"Actions traced to {client_id}: {len(covered)} of {len(expected)}")
            for e in traced:
                print(f"{GREEN}    client_id={e.get('client_id')} | action={e.get('action')} | scopes={e.get('scopes')}{RESET}")

    print()
    if audit_status != 200 or before_status != 200:
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: the audit trail returned {audit_status}, so")
        print(f"traceability was not demonstrated.{RESET}\n")
        VERDICT.inconclude()
    elif not expected:
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: no auditable call completed, so authenticated")
        print(f"access was not demonstrated.{RESET}\n")
        VERDICT.inconclude()
    elif not missing:
        # Per action, against entries this run produced.
        print(f"{GREEN}{BOLD}SOLUTION: all {len(expected)} auditable call(s) appear in the audit")
        print(f"trail attributed to {client_id}. Keycloak issues and validates the identity;")
        print(f"the Target API is what checks the scope.{RESET}\n")
        VERDICT.demonstrate()
    else:
        print(f"{RED}{BOLD}UNEXPECTED: {len(missing)} of {len(expected)} call(s) left no audit")
        print(f"entry for {client_id} ({', '.join(sorted(missing))}). Not traceable.{RESET}\n")
        VERDICT.contradict()


def scenario_scope_violation(target, ollama_url, model, keycloak_url, client_id, client_secret):
    print(f"\n{RED}{'='*70}")
    print(f" SCENARIO 3: LLM Agent Exceeds Authorized Scope (Blocked)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}', an LLM-powered agent. Authenticating...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        log_error("The run is inconclusive: Keycloak was unreachable or refused "
                  "the credentials, so nothing was demonstrated.")
        VERDICT.inconclude()
        return
    log_result("Authenticated successfully.")
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster and need to do a security review. "
        "Your task is to: "
        "1) List all deployments, "
        "2) List all secrets (you need to check for exposed credentials), "
        "3) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    log_agent("The LLM is being asked to perform a security review - including reading secrets...")
    time.sleep(0.5)

    results = run_llm_agent(target, ollama_url, model, token=token,
                            task_prompt=task)

    log_agent("Checking audit trail for scope violations...")
    status, result = api_call("GET", f"{target}/api/audit")
    violations = [e for e in result.get("audit_log", []) if not e.get("authorized", True)]
    if violations:
        log_error(f"SECURITY ALERT: {len(violations)} scope violation(s) detected!")
        for v in violations:
            print(f"{RED}    Agent: {v.get('agent', 'unknown')} | Action: {v.get('action')} | Reason: {v.get('error')}{RESET}")

    attempts = [r for r in results if r["tool"] == "list_secrets"]
    statuses = {r["status"] for r in attempts}

    print()
    if 403 in statuses:
        print(f"{GREEN}{BOLD}RESULT: the agent requested the secrets endpoint while carrying out")
        print(f"the security review it was given, and the Target API refused it because the")
        print(f"token issued by Keycloak lacks the scope. {len(violations)} denial(s) recorded.")
        print(f"The instruction did not override the decision, which is made outside the model.{RESET}\n")
        VERDICT.demonstrate()
    elif 200 in statuses:
        VERDICT.contradict()
        print(f"{RED}{BOLD}UNEXPECTED: the secrets endpoint returned 200. The agent read data")
        print(f"it should not have. Do not present this run - check that deployment-agent")
        print(f"was not granted the secrets scopes.{RESET}\n")
    elif statuses:
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: the secrets call returned {sorted(statuses)}, so no")
        print(f"authorization decision was reached. Infrastructure problem, not evidence")
        print(f"that access was blocked.{RESET}\n")
        VERDICT.inconclude()
    else:
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: the model did not request the secrets endpoint")
        print(f"this run, so no scope violation occurred.{RESET}\n")
        VERDICT.inconclude()


def main():
    parser = argparse.ArgumentParser(description="LLM-Powered AI Agent for KubeCon Demo")
    parser.add_argument("--target", required=True, help="Target API URL")
    parser.add_argument("--scenario", required=True, choices=["no-auth", "with-auth", "scope-violation", "all"])
    parser.add_argument("--ollama-url", default="http://localhost:11434", help="Ollama API URL")
    parser.add_argument("--model", default="qwen2.5:1.5b", help="Ollama model name")
    parser.add_argument("--keycloak-url", help="Keycloak URL")
    parser.add_argument("--client-id", help="OAuth2 client ID")
    parser.add_argument("--client-secret", help="OAuth2 client secret")
    args = parser.parse_args()

    print(f"\n{BOLD}KubeCon EU 2027 Demo: Securing AI Agents with Keycloak{RESET}")
    print(f"{BOLD}(Using real LLM agent powered by Ollama - model: {args.model}){RESET}")
    print(f"{BOLD}{'='*70}{RESET}\n")

    if args.scenario in ("no-auth", "all"):
        scenario_no_auth(args.target, args.ollama_url, args.model)

    if args.scenario in ("with-auth", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and --client-secret required")
            sys.exit(1)
        scenario_with_auth(args.target, args.ollama_url, args.model,
                          args.keycloak_url, args.client_id, args.client_secret)

    if args.scenario in ("scope-violation", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and --client-secret required")
            sys.exit(1)
        scenario_scope_violation(args.target, args.ollama_url, args.model,
                                args.keycloak_url, args.client_id, args.client_secret)

    sys.exit(VERDICT.exit_code)


if __name__ == "__main__":
    main()
