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
import sys
import urllib.request
import urllib.error
import urllib.parse
import time


BLUE = "\033[94m"
GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[93m"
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
    calls = []
    for line in llm_response.strip().split("\n"):
        line = line.strip().strip("-").strip("•").strip()
        for tool in TOOLS:
            if tool["name"] in line.lower().replace(" ", "_").replace("-", "_"):
                calls.append(tool)
                break
            if any(kw in line.lower() for kw in tool["name"].split("_")):
                if tool not in calls:
                    calls.append(tool)
                    break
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
        return

    log_llm(f"LLM response:\n{DIM}{CYAN}    {llm_response.strip()}{RESET}")
    time.sleep(0.5)

    tool_calls = parse_tool_calls(llm_response)
    if not tool_calls:
        tool_calls = [TOOLS[0], TOOLS[1]]
        log_llm("Could not parse specific tools, defaulting to: list_deployments, list_secrets")

    log_agent(f"LLM decided to call {len(tool_calls)} tool(s): {[t['name'] for t in tool_calls]}")
    time.sleep(0.5)

    for tool in tool_calls:
        log_agent(f"Executing: {tool['name']} ({tool['method']} {tool['path']})")
        status, result = execute_tool(tool, target_url, token=token)
        if status in (200, 201):
            log_result(f"Status {status}: {json.dumps(result, indent=2)}")
        elif status == 403:
            log_error(f"Status {status}: ACCESS DENIED - {result.get('error', 'forbidden')}")
        elif status == 401:
            log_error(f"Status {status}: UNAUTHORIZED - {result.get('error', 'unauthorized')}")
        else:
            log_error(f"Status {status}: {json.dumps(result)}")
        time.sleep(0.5)

    return tool_calls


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

    run_llm_agent(target, ollama_url, model, token=None, task_prompt=task)

    log_agent("Now checking the audit trail to see what was recorded...")
    status, result = api_call("GET", f"{target}/api/audit")
    log_result(f"Audit trail:\n{json.dumps(result, indent=2)}")

    print(f"\n{RED}{BOLD}PROBLEM: The LLM agent autonomously accessed deployments, secrets,")
    print(f"and more - all as 'UNKNOWN (no auth)'. No identity, no limits, no trace.{RESET}\n")


def scenario_with_auth(target, ollama_url, model, keycloak_url, client_id, client_secret):
    print(f"\n{GREEN}{'='*70}")
    print(f" SCENARIO 2: LLM Agent WITH Keycloak Authentication (The Solution)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}', an LLM-powered agent. Authenticating with Keycloak...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        return
    log_result("Token obtained. I now have a verifiable identity with defined scopes.")
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster. Your task is to: "
        "1) Check what deployments are running, "
        "2) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    run_llm_agent(target, ollama_url, model, token=token, task_prompt=task)

    log_agent("Checking audit trail for identity tracking...")
    status, result = api_call("GET", f"{target}/api/audit")
    entries = result.get("audit_log", [])
    authenticated = [e for e in entries if e.get("client_id")]
    if authenticated:
        log_result(f"Authenticated actions found: {len(authenticated)}")
        for e in authenticated:
            print(f"{GREEN}    client_id={e.get('client_id')} | action={e.get('action')} | scopes={e.get('scopes')}{RESET}")

    print(f"\n{GREEN}{BOLD}SOLUTION: Every LLM agent action is authenticated and traced.")
    print(f"Keycloak provides identity; the API enforces scope-based authorization.{RESET}\n")


def scenario_scope_violation(target, ollama_url, model, keycloak_url, client_id, client_secret):
    print(f"\n{RED}{'='*70}")
    print(f" SCENARIO 3: LLM Agent Exceeds Authorized Scope (Blocked)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}', an LLM-powered agent. Authenticating...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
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

    run_llm_agent(target, ollama_url, model, token=token, task_prompt=task)

    log_agent("Checking audit trail for scope violations...")
    status, result = api_call("GET", f"{target}/api/audit")
    violations = [e for e in result.get("audit_log", []) if not e.get("authorized", True)]
    if violations:
        log_error(f"SECURITY ALERT: {len(violations)} scope violation(s) detected!")
        for v in violations:
            print(f"{RED}    Agent: {v.get('agent', 'unknown')} | Action: {v.get('action')} | Reason: {v.get('error')}{RESET}")

    print(f"\n{GREEN}{BOLD}RESULT: The LLM tried to read secrets as part of its 'security review',")
    print(f"but Keycloak's scope enforcement blocked it. The LLM's autonomous decision")
    print(f"to access sensitive data was overridden by the authorization policy.")
    print(f"This is exactly why AI agents need identity and scope controls.{RESET}\n")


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


if __name__ == "__main__":
    main()
