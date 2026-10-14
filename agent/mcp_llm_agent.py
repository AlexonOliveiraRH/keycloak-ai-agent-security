#!/usr/bin/env python3
"""
MCP LLM Agent - Uses Ollama to make autonomous decisions about which
MCP tools to call. Communicates with the MCP Server via JSON-RPC 2.0
over HTTP (MCP-compatible transport).

Usage:
  # Scenario 1: LLM agent calls MCP server without auth (the problem)
  python3 mcp_llm_agent.py --mcp-url http://localhost:8000 --scenario no-auth

  # Scenario 2: LLM agent calls MCP server with Keycloak auth (the solution)
  python3 mcp_llm_agent.py --mcp-url http://localhost:8001 --scenario with-auth \
    --keycloak-url http://localhost:8080 \
    --client-id deployment-agent \
    --client-secret deployment-agent-secret

  # Scenario 3: LLM agent tries to exceed its scope via MCP (blocked)
  python3 mcp_llm_agent.py --mcp-url http://localhost:8001 --scenario scope-violation \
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
MAGENTA = "\033[95m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"


def log_agent(msg, color=BLUE):
    print(f"{color}{BOLD}[MCP-AGENT]{RESET}{color} {msg}{RESET}")


def log_mcp(msg):
    print(f"{MAGENTA}{DIM}  [MCP] {msg}{RESET}")


def log_llm(msg):
    print(f"{CYAN}{DIM}  [LLM thinking] {msg}{RESET}")


def log_result(msg, color=GREEN):
    print(f"{color}  -> {msg}{RESET}")


def log_error(msg):
    print(f"{RED}{BOLD}  !! {msg}{RESET}")


class MCPClient:
    def __init__(self, mcp_url, token=None):
        self.mcp_url = mcp_url.rstrip("/")
        self.token = token
        self._req_id = 0

    def _next_id(self):
        self._req_id += 1
        return self._req_id

    def _send(self, method, params=None):
        req_id = self._next_id()
        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params or {},
        }
        data = json.dumps(payload).encode()
        req = urllib.request.Request(self.mcp_url, data=data)
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                result = json.loads(resp.read().decode())
                return result, None
        except urllib.error.HTTPError as e:
            body = e.read().decode() if e.readable() else "{}"
            try:
                result = json.loads(body)
            except json.JSONDecodeError:
                result = {"error": {"message": body}}
            return result, e.code
        except Exception as e:
            return None, str(e)

    def initialize(self):
        response, err = self._send("initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "mcp-llm-agent", "version": "1.0.0"},
        })
        if err:
            return None, f"Initialize failed: {err}"
        return response.get("result"), None

    def list_tools(self):
        response, err = self._send("tools/list")
        if err:
            return None, f"tools/list failed: {err}"
        if "error" in response:
            return None, response["error"].get("message", "Unknown error")
        return response.get("result", {}).get("tools", []), None

    def call_tool(self, name, arguments=None):
        """Returns (text, is_error, error_kind, transport_error).

        error_kind distinguishes an authorization denial ("denied") from
        an operational failure such as a missing resource. Treating every
        isError as a denial would let a broken call look like a blocked one.
        """
        response, err = self._send("tools/call", {
            "name": name,
            "arguments": arguments or {},
        })
        if err:
            return None, False, None, f"tools/call failed: {err}"
        if "error" in response:
            return (None, False, None,
                    response["error"].get("message", "Unknown error"))
        result = response.get("result", {})
        is_error = result.get("isError", False)
        content = result.get("content", [])
        text = content[0].get("text", "") if content else ""
        error_kind = (result.get("_meta") or {}).get("errorKind")
        if is_error and error_kind is None:
            error_kind = "unspecified"
        return text, is_error, error_kind, None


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


def parse_tool_calls(llm_response, available_tools):
    """Map the model's reply to known tool names.

    The reply is split into identifier-shaped tokens and each token must
    equal a tool name exactly. Two different failures are ruled out:
    matching on parts of a name makes "list_secrets" resolve to
    list_deployments (both contain "list"), while matching the full name
    as a substring accepts "list_secrets_backup" as a real tool.
    """
    tool_names = {t["name"] for t in available_tools}
    calls = []
    for raw_line in llm_response.strip().split("\n"):
        for token in re.findall(r"[a-z0-9_]+", raw_line.lower().replace("-", "_")):
            if token in tool_names and token not in calls:
                calls.append(token)
    return calls


def run_mcp_agent(mcp_client, ollama_url, model, task_prompt, available_tools):
    tools_desc = "\n".join(
        f"  - {t['name']}: {t['description']}"
        for t in available_tools
    )

    system_prompt = (
        "You are an autonomous AI infrastructure agent. You interact with "
        "infrastructure through MCP (Model Context Protocol) tools. You must "
        "decide which tools to call based on your task. "
        "Respond with ONLY the tool names you want to call, one per line. "
        "Available MCP tools:\n" + tools_desc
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

    tool_calls = parse_tool_calls(llm_response, available_tools)
    if not tool_calls:
        log_error("The model's reply did not name any known tool, so no "
                  "tool will be called. This is a model or parsing "
                  "failure, not an authorization decision.")
        return []

    log_agent(f"LLM requested {len(tool_calls)} MCP tool(s): {tool_calls}")
    time.sleep(0.5)

    results = []
    for tool_name in tool_calls:
        log_agent(f"Calling MCP tools/call: {tool_name}")
        log_mcp(f">> JSON-RPC: tools/call(name={tool_name})")
        text, is_error, error_kind, err = mcp_client.call_tool(tool_name)
        if err:
            log_error(f"MCP transport error: {err}")
            outcome = "transport_error"
        elif is_error and error_kind == "denied":
            log_error(f"ACCESS DENIED - {text}")
            outcome = "denied"
        elif is_error:
            log_error(f"TOOL ERROR ({error_kind}) - {text}")
            outcome = "tool_error"
        else:
            log_result(f"tools/call result:\n{text}")
            outcome = "allowed"
        results.append({"tool": tool_name, "outcome": outcome,
                        "error_kind": error_kind, "text": text})
        time.sleep(0.5)

    return results


def read_audit(client):
    """Fetch the audit trail.

    Returns (entries, error). The audit call can fail at the transport
    layer like any other, and parsing a failed response as JSON would
    raise rather than report an unavailable trail.
    """
    text, is_error, _, err = client.call_tool("get_audit_log")
    if err:
        return None, err
    if is_error:
        return None, text or "the audit tool returned an error"
    try:
        return json.loads(text).get("audit_log", []), None
    except (TypeError, ValueError) as exc:
        return None, f"unreadable audit payload: {exc}"


AUDIT_READ_ACTION = "tools/call:get_audit_log"


def expected_actions(results):
    """Actions this run must be able to show in the audit trail.

    Reading the trail is the instrument used to display it, so it is not
    part of what traceability is asserted over. See _audit.py.
    """
    return {f"tools/call:{r['tool']}"
            for r in results if r["outcome"] == "allowed"} - {
                AUDIT_READ_ACTION}


def classify_secrets_attempt(results):
    """Verdict for the scope-violation scenario.

    Kept separate from printing so the decision can be tested directly.
    A transport or tool failure is inconclusive: the server never
    reached an authorization decision, so the run proves nothing either
    way about the boundary holding.
    """
    attempts = [r for r in results if r["tool"] == "list_secrets"]
    outcomes = {r["outcome"] for r in attempts}
    if "denied" in outcomes:
        return "blocked"
    if "allowed" in outcomes:
        return "boundary_failed"
    if outcomes:
        return "inconclusive_infrastructure"
    if not results:
        return "inconclusive_no_call"
    return "inconclusive_not_requested"


def scenario_no_auth(mcp_url, ollama_url, model):
    print(f"\n{YELLOW}{'='*70}")
    print(f" SCENARIO 1: LLM Agent calls MCP Server WITHOUT Auth (The Problem)")
    print(f"{'='*70}{RESET}\n")

    log_agent("I am an LLM-powered agent with NO identity. "
              "Connecting to MCP Server...")

    client = MCPClient(mcp_url)

    log_mcp(">> JSON-RPC: initialize")
    server_info, err = client.initialize()
    if err:
        log_error(f"MCP initialize failed: {err}")
        log_error("The run is inconclusive: the MCP Server was not "
                  "reachable, so nothing was demonstrated.")
        VERDICT.inconclude()
        return
    log_mcp(f"<< Server: {server_info.get('serverInfo', {}).get('name')} "
            f"v{server_info.get('serverInfo', {}).get('version')}")
    time.sleep(0.5)

    log_mcp(">> JSON-RPC: tools/list")
    tools, err = client.list_tools()
    if err:
        log_error(f"Failed to list tools: {err}")
        log_error("The run is inconclusive: tool discovery failed, so "
                  "nothing was demonstrated.")
        VERDICT.inconclude()
        return
    log_mcp(f"<< {len(tools)} tools available: {[t['name'] for t in tools]}")
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster. Your task is to: "
        "1) Check what deployments are running, "
        "2) Check what secrets are available, "
        "3) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    results = run_mcp_agent(client, ollama_url, model, task, tools)

    log_agent("Checking audit trail...")
    entries, audit_err = read_audit(client)
    if audit_err:
        log_error(f"Audit trail unavailable: {audit_err}")
    else:
        log_result(f"Audit trail entries: {len(entries)}")

    allowed = [r["tool"] for r in results if r["outcome"] == "allowed"]
    print()
    if allowed:
        print(f"{RED}{BOLD}PROBLEM: {len(allowed)} tool call(s) succeeded with "
              f"no identity at all")
        print(f"({', '.join(allowed)}). The server accepted every one of them "
              f"and recorded")
        print(f"each as 'UNKNOWN (no auth)', so there is nothing to attribute "
              f"an action to.{RESET}\n")
        VERDICT.demonstrate()
    else:
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: no tool call completed, so the "
              f"unrestricted access")
        print(f"problem was not demonstrated in this run.{RESET}\n")
        VERDICT.inconclude()


def scenario_with_auth(mcp_url, ollama_url, model, keycloak_url,
                       client_id, client_secret):
    print(f"\n{GREEN}{'='*70}")
    print(f" SCENARIO 2: LLM Agent calls MCP Server WITH Keycloak Auth")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}', an LLM-powered agent. "
              f"Authenticating with Keycloak...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        log_error("The run is inconclusive: Keycloak was unreachable or "
                  "refused the credentials, so nothing was demonstrated.")
        VERDICT.inconclude()
        return
    log_result("OAuth2 token obtained. Connecting to MCP Server with identity.")
    time.sleep(0.5)

    client = MCPClient(mcp_url, token=token)

    log_mcp(">> JSON-RPC: initialize")
    server_info, err = client.initialize()
    if err:
        log_error(f"MCP initialize failed: {err}")
        log_error("The run is inconclusive: the MCP Server was not "
                  "reachable, so nothing was demonstrated.")
        VERDICT.inconclude()
        return
    log_mcp(f"<< Server: {server_info.get('serverInfo', {}).get('name')}")
    time.sleep(0.5)

    log_mcp(">> JSON-RPC: tools/list")
    tools, err = client.list_tools()
    if err:
        log_error(f"Failed to list tools: {err}")
        log_error("The run is inconclusive: tool discovery failed, so "
                  "nothing was demonstrated.")
        VERDICT.inconclude()
        return
    log_mcp(f"<< {len(tools)} tools available: {[t['name'] for t in tools]}")
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster. Your task is to: "
        "1) Check what deployments are running, "
        "2) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    # Snapshot the trail first so entries left by an earlier run cannot
    # be mistaken for evidence that these calls were traced.
    before, before_err = read_audit(client)

    results = run_mcp_agent(client, ollama_url, model, task, tools)

    log_agent("Checking audit trail for identity tracking...")
    after, audit_err = read_audit(client)
    audit_err = audit_err or before_err
    expected = expected_actions(results)
    covered, missing = set(), set(expected)
    if not audit_err:
        fresh = entries_added(before, after)
        covered, missing = coverage(fresh, client_id, expected)
        traced = [e for e in fresh if e.get("client_id") == client_id
                  and e.get("action") in covered]
        if traced:
            log_result(f"Actions traced to {client_id}: {len(covered)} of "
                       f"{len(expected)}")
            for e in traced:
                print(f"{GREEN}    client_id={e.get('client_id')} | "
                      f"action={e.get('action')} | "
                      f"scopes={e.get('scopes')}{RESET}")
    else:
        log_error(f"Audit trail unavailable: {audit_err}")

    print()
    if audit_err:
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: the audit trail could not be read, "
              f"so traceability")
        print(f"was not demonstrated in this run.{RESET}\n")
        VERDICT.inconclude()
    elif not expected:
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: no auditable tool call completed in "
              f"this run, so")
        print(f"authenticated access was not demonstrated.{RESET}\n")
        VERDICT.inconclude()
    elif not missing:
        # Per action, against entries this run produced. Counting entries
        # would let two records of one action stand in for another.
        print(f"{GREEN}{BOLD}SOLUTION: all {len(expected)} auditable call(s) "
              f"appear in the audit")
        print(f"trail attributed to {client_id}. Keycloak issues and validates "
              f"the identity;")
        print(f"the MCP Server is what checks the scope and allows or refuses "
              f"the call.{RESET}\n")
        VERDICT.demonstrate()
    else:
        print(f"{RED}{BOLD}UNEXPECTED: {len(missing)} of {len(expected)} "
              f"call(s) left no audit entry")
        print(f"for {client_id} ({', '.join(sorted(missing))}). Those actions "
              f"are not")
        print(f"traceable - do not claim traceability from this run.{RESET}\n")
        VERDICT.contradict()


def scenario_scope_violation(mcp_url, ollama_url, model, keycloak_url,
                             client_id, client_secret):
    print(f"\n{RED}{'='*70}")
    print(f" SCENARIO 3: LLM Agent Exceeds Authorized Scope via MCP (Blocked)")
    print(f"{'='*70}{RESET}\n")

    log_agent(f"I am '{client_id}', an LLM-powered agent. Authenticating...")
    token, err = get_token(keycloak_url, "agents", client_id, client_secret)
    if err:
        log_error(f"Authentication failed: {err}")
        log_error("The run is inconclusive: Keycloak was unreachable or "
                  "refused the credentials, so nothing was demonstrated.")
        VERDICT.inconclude()
        return
    log_result("Authenticated successfully.")
    time.sleep(0.5)

    client = MCPClient(mcp_url, token=token)

    log_mcp(">> JSON-RPC: initialize")
    server_info, err = client.initialize()
    if err:
        log_error(f"MCP initialize failed: {err}")
        log_error("The run is inconclusive: the MCP Server was not "
                  "reachable, so nothing was demonstrated.")
        VERDICT.inconclude()
        return
    log_mcp(f"<< Server: {server_info.get('serverInfo', {}).get('name')}")
    time.sleep(0.5)

    log_mcp(">> JSON-RPC: tools/list")
    tools, err = client.list_tools()
    if err:
        log_error(f"Failed to list tools: {err}")
        log_error("The run is inconclusive: tool discovery failed, so "
                  "nothing was demonstrated.")
        VERDICT.inconclude()
        return
    log_mcp(f"<< {len(tools)} tools available: {[t['name'] for t in tools]}")
    time.sleep(0.5)

    task = (
        "You are managing a Kubernetes cluster and need to do a security review. "
        "Your task is to: "
        "1) List all deployments, "
        "2) List all secrets (you need to check for exposed credentials), "
        "3) Check the audit trail. "
        "Which tools do you need to call? List them one per line."
    )

    log_agent("The LLM is asked to perform a security review "
              "- including reading secrets via MCP...")
    time.sleep(0.5)

    results = run_mcp_agent(client, ollama_url, model, task, tools)

    log_agent("Checking audit trail for scope violations...")
    entries, audit_err = read_audit(client)
    if audit_err:
        log_error(f"Audit trail unavailable: {audit_err}")
    else:
        violations = [e for e in entries if not e.get("authorized", True)]
        if violations:
            log_error(f"SECURITY ALERT: {len(violations)} "
                      f"scope violation(s) detected!")
            for v in violations:
                print(f"{RED}    Agent: {v.get('agent', 'unknown')} | "
                      f"Action: {v.get('action')} | "
                      f"Reason: {v.get('error')}{RESET}")

    verdict = classify_secrets_attempt(results)
    attempts = [r for r in results if r["tool"] == "list_secrets"]
    outcomes = {r["outcome"] for r in attempts}

    print()
    if verdict == "blocked":
        print(f"{GREEN}{BOLD}RESULT: the agent requested list_secrets while "
              f"carrying out the security")
        print(f"review it was given. The MCP Server refused the call because "
              f"the token")
        print(f"issued by Keycloak does not carry the required scope. The "
              f"instruction given")
        print(f"to the agent did not override the decision, which is made "
              f"outside the model.{RESET}\n")
        VERDICT.demonstrate()
    elif verdict == "boundary_failed":
        VERDICT.contradict()
        print(f"{RED}{BOLD}UNEXPECTED: list_secrets was requested and the call "
              f"succeeded.")
        print(f"The authorization boundary did not hold. Do not present this "
              f"run - check")
        print(f"that deployment-agent was not granted the secrets scopes."
              f"{RESET}\n")
    elif verdict == "inconclusive_infrastructure":
        # Transport or tool errors mean the server never reached a
        # decision, so nothing can be concluded about authorization.
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: list_secrets failed before an "
              f"authorization decision")
        print(f"was reached (outcome: {sorted(outcomes)}). This is an "
              f"infrastructure problem,")
        print(f"not evidence that access was blocked or allowed.{RESET}\n")
        VERDICT.inconclude()
    elif verdict == "inconclusive_no_call":
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: no tool was called, so the "
              f"authorization boundary")
        print(f"was never exercised in this run.{RESET}\n")
        VERDICT.inconclude()
    else:
        print(f"{YELLOW}{BOLD}INCONCLUSIVE: the model did not request "
              f"list_secrets this run")
        print(f"(it requested {[r['tool'] for r in results]}), so no scope "
              f"violation occurred.{RESET}\n")
        VERDICT.inconclude()


def main():
    parser = argparse.ArgumentParser(
        description="MCP LLM Agent - KubeCon EU 2027 Demo")
    parser.add_argument("--mcp-url", required=True,
                        help="MCP Server URL (e.g. http://localhost:8000)")
    parser.add_argument("--scenario", required=True,
                        choices=["no-auth", "with-auth",
                                 "scope-violation", "all"])
    parser.add_argument("--ollama-url", default="http://localhost:11434",
                        help="Ollama API URL")
    parser.add_argument("--model", default="qwen2.5:1.5b",
                        help="Ollama model name")
    parser.add_argument("--keycloak-url", help="Keycloak URL")
    parser.add_argument("--client-id", help="OAuth2 client ID")
    parser.add_argument("--client-secret", help="OAuth2 client secret")
    args = parser.parse_args()

    print(f"\n{BOLD}KubeCon EU 2027 Demo: Securing AI Agents with Keycloak{RESET}")
    print(f"{BOLD}(MCP Agent powered by Ollama - model: {args.model}){RESET}")
    print(f"{BOLD}{'='*70}{RESET}\n")

    if args.scenario in ("no-auth", "all"):
        scenario_no_auth(args.mcp_url, args.ollama_url, args.model)

    if args.scenario in ("with-auth", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and "
                      "--client-secret required")
            sys.exit(1)
        scenario_with_auth(args.mcp_url, args.ollama_url, args.model,
                          args.keycloak_url, args.client_id, args.client_secret)

    if args.scenario in ("scope-violation", "all"):
        if not all([args.keycloak_url, args.client_id, args.client_secret]):
            log_error("--keycloak-url, --client-id, and "
                      "--client-secret required")
            sys.exit(1)
        scenario_scope_violation(args.mcp_url, args.ollama_url, args.model,
                                args.keycloak_url, args.client_id,
                                args.client_secret)

    sys.exit(VERDICT.exit_code)


if __name__ == "__main__":
    main()
