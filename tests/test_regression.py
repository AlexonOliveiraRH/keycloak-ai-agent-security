#!/usr/bin/env python3
"""Regression tests for the agent security demo.

Covers the failure paths, not just the happy ones. Every test here maps
to a defect that was found after the scenarios appeared to work end to
end, which is exactly the class of problem a demo run does not reveal.

Run with:  python3 -m unittest discover -s tests -v
"""

import importlib.util
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name, relpath, env=None):
    """Import a module from a path that is not a valid package name."""
    if env:
        os.environ.update(env)
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(REPO, relpath))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TOOL_NAMES = ["list_deployments", "create_deployment", "delete_deployment",
              "list_secrets", "get_audit_log"]


class McpParserTests(unittest.TestCase):
    """The parser must not turn one tool name into a different one."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load("mcp_agent", "agent/mcp_llm_agent.py")
        cls.tools = [{"name": n} for n in TOOL_NAMES]

    def parse(self, text):
        return self.mod.parse_tool_calls(text, self.tools)

    def test_does_not_substitute_a_different_tool(self):
        self.assertEqual(self.parse("list_secrets"), ["list_secrets"])
        self.assertEqual(self.parse("delete_deployment"),
                         ["delete_deployment"])

    def test_rejects_names_with_extra_affixes(self):
        self.assertEqual(self.parse("list_secrets_backup"), [])
        self.assertEqual(self.parse("do_not_delete_deployment"), [])
        self.assertEqual(self.parse("my_list_secrets"), [])

    def test_accepts_expected_formatting(self):
        self.assertEqual(self.parse("1. list_deployments - check"),
                         ["list_deployments"])
        self.assertEqual(self.parse("- list-secrets"), ["list_secrets"])
        self.assertEqual(self.parse("`get_audit_log`"), ["get_audit_log"])

    def test_preserves_order_and_deduplicates(self):
        self.assertEqual(
            self.parse("list_deployments\nlist_secrets\nlist_deployments"),
            ["list_deployments", "list_secrets"])

    def test_unrecognised_reply_yields_nothing(self):
        self.assertEqual(self.parse("I am not sure what to do"), [])
        self.assertEqual(self.parse("deployments"), [])


class RestParserTests(unittest.TestCase):
    """The REST LLM agent shares the same parsing hazard."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load("rest_agent", "agent/llm_agent.py")

    def names(self, text):
        return [t["name"] for t in self.mod.parse_tool_calls(text)]

    def test_does_not_substitute_a_different_tool(self):
        self.assertNotIn("list_deployments", self.names("list_secrets"))

    def test_rejects_names_with_extra_affixes(self):
        self.assertEqual(self.names("list_secrets_backup"), [])


class AgentFailurePathTests(unittest.TestCase):
    """Inference and transport failures must stay distinguishable."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load("mcp_agent2", "agent/mcp_llm_agent.py")
        cls.tools = [{"name": n, "description": n} for n in TOOL_NAMES]

    def test_inference_failure_returns_empty_list_not_none(self):
        self.mod.ask_ollama = lambda *a, **k: (None, "connection refused")
        out = self.mod.run_mcp_agent(object(), "http://x", "m", "task",
                                     self.tools)
        self.assertEqual(out, [],
                         "a failed inference must yield an empty list; "
                         "returning None makes the scenarios raise TypeError")

    def test_denial_and_operational_error_are_different_outcomes(self):
        client = self.mod.MCPClient("http://unused")

        def fake_send(kind):
            def _send(method, params):
                return {"result": {
                    "content": [{"type": "text", "text": "boom"}],
                    "isError": True,
                    "_meta": {"errorKind": kind},
                }}, None
            return _send

        client._send = fake_send("denied")
        self.assertEqual(client.call_tool("list_secrets")[2], "denied")

        client._send = fake_send("not_found")
        self.assertEqual(client.call_tool("delete_deployment")[2],
                         "not_found")

    def test_transport_failure_is_not_a_denial(self):
        client = self.mod.MCPClient("http://unused")
        client._send = lambda m, p: (None, "Connection refused")
        text, is_error, kind, err = client.call_tool("list_secrets")
        self.assertIsNotNone(err)
        self.assertFalse(is_error)
        self.assertIsNone(kind)


class ScopeViolationVerdictTests(unittest.TestCase):
    """Only an actual denial may be reported as a blocked attempt."""

    @classmethod
    def setUpClass(cls):
        cls.classify = staticmethod(
            load("mcp_agent3",
                 "agent/mcp_llm_agent.py").classify_secrets_attempt)

    def test_denial_is_the_only_proof_of_blocking(self):
        self.assertEqual(
            self.classify([{"tool": "list_secrets", "outcome": "denied"}]),
            "blocked")

    def test_success_means_the_boundary_failed(self):
        self.assertEqual(
            self.classify([{"tool": "list_secrets", "outcome": "allowed"}]),
            "boundary_failed")

    def test_transport_failure_is_inconclusive(self):
        self.assertEqual(
            self.classify([{"tool": "list_secrets",
                            "outcome": "transport_error"}]),
            "inconclusive_infrastructure")

    def test_tool_error_is_inconclusive(self):
        self.assertEqual(
            self.classify([{"tool": "list_secrets",
                            "outcome": "tool_error"}]),
            "inconclusive_infrastructure")

    def test_no_calls_at_all_is_inconclusive(self):
        self.assertEqual(self.classify([]), "inconclusive_no_call")

    def test_secrets_never_requested_is_inconclusive(self):
        self.assertEqual(
            self.classify([{"tool": "list_deployments",
                            "outcome": "allowed"}]),
            "inconclusive_not_requested")


class McpServerClassificationTests(unittest.TestCase):
    """A missing resource is not a scope violation."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load("mcp_server", "mcp-server/server.py",
                       env={"REQUIRE_AUTH": "true"})

    def token(self, scope):
        return {"active": True, "azp": "deployment-agent",
                "sub": "s-1", "scope": scope}

    def test_scope_denial_is_marked_denied(self):
        _, error, kind = self.mod.execute_tool(
            "list_secrets", {}, self.token("deployments:read"))
        self.assertIsNotNone(error)
        self.assertEqual(kind, "denied")

    def test_missing_resource_is_not_denied(self):
        _, error, kind = self.mod.execute_tool(
            "delete_deployment", {"id": 99999},
            self.token("deployments:write"))
        self.assertIsNotNone(error)
        self.assertEqual(kind, "not_found")

    def test_unknown_tool_is_its_own_kind(self):
        _, error, kind = self.mod.execute_tool("nope", {}, self.token(""))
        self.assertEqual(kind, "unknown_tool")

    def test_authorized_call_has_no_error_kind(self):
        result, error, kind = self.mod.execute_tool(
            "list_deployments", {}, self.token("deployments:read"))
        self.assertIsNone(error)
        self.assertIsNone(kind)
        self.assertIn("deployments", result)


class TargetApiAuditTests(unittest.TestCase):
    """The audit trail must record the decision that was enforced."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load("target_api", "target-api/app.py",
                       env={"REQUIRE_AUTH": "true"})
        # Only deployments:write, so reads are denied.
        cls.mod.verify_token = lambda t: (
            ({"active": True, "sub": "s-1", "azp": "deployment-agent",
              "preferred_username": "deployment-agent",
              "scope": "deployments:write"}, None)
            if t == "good" else (None, "Token is not active"))
        from werkzeug.serving import make_server
        cls.srv = make_server("127.0.0.1", 0, cls.mod.app, threaded=True)
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self.mod.AUDIT_LOG.clear()

    def call(self, method, path, token=None, body=None):
        req = urllib.request.Request(
            f"{self.base}{path}", method=method,
            data=json.dumps(body).encode() if body else None)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if body:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code

    def audit(self):
        with urllib.request.urlopen(f"{self.base}/api/audit") as resp:
            return json.load(resp)["audit_log"]

    def test_denied_read_is_never_recorded_as_authorized(self):
        self.assertEqual(self.call("GET", "/api/secrets", "good"), 403)
        entries = self.audit()
        self.assertEqual(len(entries), 1)
        self.assertFalse(entries[0]["authorized"])
        self.assertEqual(entries[0]["decision"], "denied")
        self.assertEqual(entries[0]["required_scope"], "secrets:read")

    def test_denied_deployments_read_is_recorded(self):
        self.assertEqual(self.call("GET", "/api/deployments", "good"), 403)
        self.assertEqual([e["decision"] for e in self.audit()], ["denied"])

    def test_unauthenticated_write_is_recorded(self):
        self.assertEqual(
            self.call("POST", "/api/deployments", None, {"name": "x"}), 401)
        self.assertEqual(self.call("DELETE", "/api/deployments/1"), 401)
        decisions = [e["decision"] for e in self.audit()]
        self.assertEqual(decisions, ["unauthenticated", "unauthenticated"])

    def test_authorized_delete_of_missing_resource_is_not_a_denial(self):
        self.assertEqual(
            self.call("DELETE", "/api/deployments/99999", "good"), 404)
        entries = self.audit()
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0]["authorized"],
                        "authorization succeeded; only the operation failed")


class RunVerdictTests(unittest.TestCase):
    """Exit 0 must mean "demonstrated", never "nothing contradicted"."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load("verdict_mod", "agent/_verdict.py")

    def test_demonstrated_run_exits_zero(self):
        v = self.mod.RunVerdict()
        v.demonstrate()
        self.assertEqual(v.exit_code, 0)

    def test_contradiction_outranks_everything(self):
        v = self.mod.RunVerdict()
        v.demonstrate()
        v.inconclude()
        v.contradict()
        self.assertEqual(v.exit_code, 1)

    def test_inconclusive_run_is_not_a_pass(self):
        v = self.mod.RunVerdict()
        v.inconclude()
        self.assertEqual(v.exit_code, 2)

    def test_partially_inconclusive_run_is_not_a_pass(self):
        v = self.mod.RunVerdict()
        v.demonstrate()
        v.inconclude()
        self.assertEqual(v.exit_code, 2)

    def test_a_run_that_did_nothing_is_not_a_pass(self):
        self.assertEqual(self.mod.RunVerdict().exit_code, 2)


class AuditCoverageTests(unittest.TestCase):
    """Traceability is per action, over this run's own entries."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load("audit_mod", "agent/_audit.py")

    def cover(self, entries, expected, client="deployment-agent"):
        return self.mod.coverage(entries, client, expected)

    def entry(self, action, client="deployment-agent"):
        return {"client_id": client, "action": action}

    def test_duplicates_of_one_action_do_not_cover_another(self):
        # Two records of list_deployments must not stand in for the
        # missing get_audit_log record.
        entries = [self.entry("tools/call:list_deployments"),
                   self.entry("tools/call:list_deployments")]
        covered, missing = self.cover(
            entries, {"tools/call:list_deployments",
                      "tools/call:get_audit_log"})
        self.assertEqual(covered, {"tools/call:list_deployments"})
        self.assertEqual(missing, {"tools/call:get_audit_log"})

    def test_entry_from_another_client_does_not_count(self):
        entries = [self.entry("tools/call:list_deployments", "admin-agent")]
        _, missing = self.cover(entries, {"tools/call:list_deployments"})
        self.assertEqual(missing, {"tools/call:list_deployments"})

    def test_full_coverage_leaves_nothing_missing(self):
        entries = [self.entry("tools/call:list_deployments"),
                   self.entry("tools/call:get_audit_log")]
        _, missing = self.cover(
            entries, {"tools/call:list_deployments",
                      "tools/call:get_audit_log"})
        self.assertEqual(missing, set())

    def test_empty_trail_covers_nothing(self):
        _, missing = self.cover([], {"tools/call:list_deployments"})
        self.assertEqual(missing, {"tools/call:list_deployments"})

    def test_stale_entries_are_excluded_from_the_run(self):
        before = [self.entry("GET /api/deployments")]
        after = before + [self.entry("GET /api/deployments")]
        fresh = self.mod.entries_added(before, after)
        self.assertEqual(len(fresh), 1)

    def test_a_restarted_service_is_treated_as_all_new(self):
        before = [self.entry("GET /api/deployments")] * 3
        after = [self.entry("GET /api/deployments")]
        self.assertEqual(len(self.mod.entries_added(before, after)), 1)

    def test_second_run_does_not_inherit_the_first_runs_coverage(self):
        # The defect: an action that is never audited used to pass on a
        # later run because a duplicate of a different action made the
        # counts line up.
        expected = {"GET /api/deployments", "GET /api/audit"}
        first_before, first_after = [], [self.entry("GET /api/deployments")]
        _, missing_first = self.cover(
            self.mod.entries_added(first_before, first_after), expected)
        second_before = first_after
        second_after = first_after + [self.entry("GET /api/deployments")]
        _, missing_second = self.cover(
            self.mod.entries_added(second_before, second_after), expected)
        self.assertEqual(missing_first, {"GET /api/audit"})
        self.assertEqual(missing_second, {"GET /api/audit"},
                         "the second run must reach the same verdict as "
                         "the first; accumulated entries must not mask a "
                         "missing action")


class AuditReadExclusionTests(unittest.TestCase):
    """Reading the trail is instrumentation, not an audited action."""

    def test_mcp_agent_excludes_the_audit_read(self):
        mod = load("mcp_agent4", "agent/mcp_llm_agent.py")
        results = [{"tool": "list_deployments", "outcome": "allowed"},
                   {"tool": "get_audit_log", "outcome": "allowed"}]
        self.assertEqual(mod.expected_actions(results),
                         {"tools/call:list_deployments"})

    def test_rest_agent_excludes_the_audit_read(self):
        mod = load("rest_agent2", "agent/llm_agent.py")
        allowed = [{"tool": "list_deployments", "status": 200},
                   {"tool": "check_audit", "status": 200}]
        self.assertEqual(mod.expected_actions(allowed),
                         {"GET /api/deployments"})


class AuditReadTests(unittest.TestCase):
    """An unreachable audit trail must report, not raise."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load("mcp_agent5", "agent/mcp_llm_agent.py")

    def _client(self, send):
        client = self.mod.MCPClient("http://unused")
        client._send = send
        return client

    def test_transport_failure_is_reported_not_raised(self):
        entries, err = self.mod.read_audit(
            self._client(lambda m, p: (None, "Connection refused")))
        self.assertIsNone(entries)
        self.assertIn("Connection refused", err)

    def test_unparseable_payload_is_reported_not_raised(self):
        entries, err = self.mod.read_audit(self._client(
            lambda m, p: ({"result": {"content": [
                {"type": "text", "text": "not json"}]}}, None)))
        self.assertIsNone(entries)
        self.assertIn("unreadable", err)

    def test_valid_payload_is_returned(self):
        entries, err = self.mod.read_audit(self._client(
            lambda m, p: ({"result": {"content": [
                {"type": "text",
                 "text": json.dumps({"audit_log": [{"a": 1}]})}]}}, None)))
        self.assertIsNone(err)
        self.assertEqual(entries, [{"a": 1}])


class VerdictCoverageTests(unittest.TestCase):
    """Every conclusion must register exactly one verdict.

    A branch that prints a conclusion without recording it makes the
    exit code disagree with what was printed on screen.
    """

    BANNERS = ("PROBLEM:", "SOLUTION:", "RESULT:", "UNEXPECTED:",
               "INCONCLUSIVE")
    AGENTS = ("agent/agent.py", "agent/llm_agent.py",
              "agent/mcp_llm_agent.py")

    def test_every_conclusion_branch_records_one_verdict(self):
        import ast

        offenders = []
        for relpath in self.AGENTS:
            with open(os.path.join(REPO, relpath)) as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                if not isinstance(node, ast.If):
                    continue
                for body in (node.body, node.orelse):
                    if not body or any(isinstance(n, ast.If) for n in body):
                        continue
                    src = ast.unparse(
                        ast.Module(body=body, type_ignores=[]))
                    if not any(b in src for b in self.BANNERS):
                        continue
                    calls = sum(src.count(f"VERDICT.{m}()") for m in
                                ("demonstrate", "contradict", "inconclude"))
                    if calls != 1:
                        offenders.append(
                            f"{relpath}:{body[0].lineno} -> {calls} verdicts")
        self.assertEqual(offenders, [], "; ".join(offenders))


class StubTargetApi:
    """Minimal Target API stand-in with a configurable status code."""

    def __init__(self, status=200, audit_status=200):
        self.status = status
        self.audit_status = audit_status
        outer = self

        from http.server import BaseHTTPRequestHandler

        class Handler(BaseHTTPRequestHandler):
            def _reply(self):
                if self.path == "/api/audit":
                    payload, code = {"audit_log": []}, outer.audit_status
                else:
                    payload, code = {"ok": True}, outer.status
                body = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_DELETE = _reply

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class ScenarioExitCodeTests(unittest.TestCase):
    """End-to-end exit codes for the scenario scripts.

    A dead dependency must not look like a passing lab.
    """

    UNREACHABLE = "http://127.0.0.1:9"

    def run_scenario(self, script, *args):
        import subprocess
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(REPO, "agent", script), *args],
            capture_output=True, text=True, timeout=120, env=env)
        return proc.returncode, proc.stdout

    def test_simulator_demonstrates_against_a_live_api(self):
        stub = StubTargetApi(status=200)
        self.addCleanup(stub.stop)
        code, out = self.run_scenario(
            "agent.py", "--target", stub.url, "--scenario", "no-auth")
        self.assertEqual(code, 0)
        self.assertIn("PROBLEM:", out)

    def test_simulator_with_dead_api_is_inconclusive(self):
        stub = StubTargetApi(status=503)
        self.addCleanup(stub.stop)
        code, out = self.run_scenario(
            "agent.py", "--target", stub.url, "--scenario", "no-auth")
        self.assertEqual(code, 2)
        self.assertIn("INCONCLUSIVE", out)
        self.assertNotIn("PROBLEM:", out)

    def test_simulator_with_dead_keycloak_is_inconclusive(self):
        stub = StubTargetApi(status=200)
        self.addCleanup(stub.stop)
        code, out = self.run_scenario(
            "agent.py", "--target", stub.url, "--scenario", "with-auth",
            "--keycloak-url", self.UNREACHABLE,
            "--client-id", "deployment-agent",
            "--client-secret", "x")
        self.assertEqual(code, 2)
        self.assertNotIn("SOLUTION:", out)

    def test_rest_llm_agent_with_dead_ollama_is_inconclusive(self):
        stub = StubTargetApi(status=200)
        self.addCleanup(stub.stop)
        code, out = self.run_scenario(
            "llm_agent.py", "--target", stub.url, "--scenario", "no-auth",
            "--ollama-url", self.UNREACHABLE)
        self.assertEqual(code, 2)
        self.assertNotIn("PROBLEM:", out)

    def test_unreadable_audit_is_inconclusive_not_a_contradiction(self):
        # The call succeeds but the trail cannot be read. Being unable to
        # look is not evidence that the entry is missing.
        api = StubTargetApi(status=200, audit_status=503)
        self.addCleanup(api.stop)
        keycloak = StubKeycloak()
        self.addCleanup(keycloak.stop)
        code, out = self.run_scenario(
            "agent.py", "--target", api.url, "--scenario", "with-auth",
            "--keycloak-url", keycloak.url,
            "--client-id", "deployment-agent", "--client-secret", "secret")
        self.assertEqual(code, 2, "an unreadable audit trail must be "
                                  "inconclusive, not a contradiction")
        self.assertIn("INCONCLUSIVE", out)
        self.assertNotIn("UNEXPECTED", out)

    def test_mcp_agent_with_dead_server_is_inconclusive(self):
        code, out = self.run_scenario(
            "mcp_llm_agent.py", "--mcp-url", self.UNREACHABLE,
            "--scenario", "no-auth", "--ollama-url", self.UNREACHABLE)
        self.assertEqual(code, 2)
        self.assertNotIn("PROBLEM:", out)


class StubKeycloak:
    """Issues and introspects a token for one fixed client."""

    def __init__(self, scope="deployments:read deployments:write"):
        from http.server import BaseHTTPRequestHandler

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                if self.path.endswith("/introspect"):
                    payload = {"active": True, "sub": "s-1",
                               "azp": "deployment-agent",
                               "preferred_username": "deployment-agent",
                               "scope": scope}
                else:
                    payload = {"access_token": "tok", "expires_in": 300,
                               "scope": scope}
                body = json.dumps(payload).encode()
                length = int(self.headers.get("Content-Length", 0))
                if length:
                    self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class RepeatedRunTests(unittest.TestCase):
    """The verdict must not depend on how many times the lab has run.

    Entries accumulated by an earlier scenario previously made a later
    run pass for the wrong reason.
    """

    @classmethod
    def setUpClass(cls):
        cls.keycloak = StubKeycloak()
        os.environ["REQUIRE_AUTH"] = "true"
        os.environ["KEYCLOAK_URL"] = cls.keycloak.url
        cls.api = load("target_api_live", "target-api/app.py")
        from werkzeug.serving import make_server
        cls.server = make_server("127.0.0.1", 0, cls.api.app, threaded=True)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.keycloak.stop()
        os.environ.pop("KEYCLOAK_URL", None)

    def run_with_auth(self):
        import subprocess
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(REPO, "agent", "agent.py"),
             "--target", self.url, "--scenario", "with-auth",
             "--keycloak-url", self.keycloak.url,
             "--client-id", "deployment-agent",
             "--client-secret", "secret"],
            capture_output=True, text=True, timeout=120, env=env)
        return proc.returncode

    def test_consecutive_runs_reach_the_same_verdict(self):
        first = self.run_with_auth()
        second = self.run_with_auth()
        third = self.run_with_auth()
        self.assertEqual(first, 0)
        self.assertEqual([first, second, third], [0, 0, 0],
                         "the verdict changed between identical runs, so it "
                         "depends on accumulated audit state")


class SpanMetricsKeepsInstancesApartTests(unittest.TestCase):
    """The secured and unsecured Deployments share one service.name. If the
    spanmetrics connector keys resources on service.name alone, both pods'
    series merge under whichever pod reported first, and the k8s_* labels
    then credit one Deployment with the other's decisions."""

    COLLECTOR = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "monitoring", "otel-collector.yaml")

    def key_attributes(self):
        keys, inside = [], False
        with open(self.COLLECTOR) as handle:
            for line in handle:
                stripped = line.strip()
                if stripped.startswith("resource_metrics_key_attributes:"):
                    inside = True
                    continue
                if inside:
                    if stripped.startswith("- "):
                        keys.append(stripped[2:].strip())
                    elif stripped and not stripped.startswith("#"):
                        break
        return keys

    def test_resource_key_distinguishes_pods_of_one_service(self):
        keys = self.key_attributes()
        if keys:
            self.assertIn("service.instance.id", keys,
                          "service.name alone merges secured and unsecured pods")


class InitializeIsNotAnAuthDecisionTests(unittest.TestCase):
    """initialize runs before authentication. Tagging its span with a
    decision makes the spanmetrics count it in agent_auth_requests_total as
    client_id=anonymous, decision=ok on the secured server, which reads as
    anonymous traffic getting through."""

    class Span:
        def __init__(self):
            self.attributes = {}

        def is_recording(self):
            return True

        def set_attribute(self, key, value):
            self.attributes[key] = value

    def setUp(self):
        import types
        self.span = self.Span()
        trace = types.SimpleNamespace(get_current_span=lambda: self.span)
        otel = types.ModuleType("opentelemetry")
        otel.trace = trace
        self.saved = sys.modules.get("opentelemetry")
        sys.modules["opentelemetry"] = otel
        self.mod = load("mcp_server_init", "mcp-server/server.py",
                        env={"REQUIRE_AUTH": "true"})
        self.client = self.mod.app.test_client()

    def tearDown(self):
        if self.saved is None:
            sys.modules.pop("opentelemetry", None)
        else:
            sys.modules["opentelemetry"] = self.saved

    def rpc(self, method):
        return self.client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 1, "method": method})

    def test_initialize_span_carries_no_decision(self):
        response = self.rpc("initialize")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("decision", self.span.attributes)
        self.assertNotIn("client_id", self.span.attributes)

    def test_unauthenticated_call_still_records_decision(self):
        response = self.rpc("tools/list")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.span.attributes.get("decision"), "unauthorized")


class IntrospectionHardeningTests(unittest.TestCase):
    """Only a well-formed answer from the configured identity endpoint may
    authenticate a caller, and its failures must not reach the response,
    the audit log or the metric labels as raw exception text."""

    MODULES = [("target_api_hardening", "target-api/app.py"),
               ("mcp_server_hardening", "mcp-server/server.py")]

    @staticmethod
    def serve(handler_post, handler_get=None):
        from http.server import BaseHTTPRequestHandler

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                if length:
                    self.rfile.read(length)
                handler_post(self)

            def do_GET(self):
                (handler_get or handler_post)(self)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    @staticmethod
    def reply(handler, payload, status=200, headers=None):
        body = json.dumps(payload).encode()
        handler.send_response(status)
        for key, value in (headers or {}).items():
            handler.send_header(key, value)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    def verify_with(self, url):
        results = []
        for name, path in self.MODULES:
            mod = load(name, path, env={"REQUIRE_AUTH": "true"})
            mod.KEYCLOAK_URL = url
            results.append((path, mod.verify_token("tok")))
        return results

    def test_non_boolean_active_is_rejected(self):
        server, url = self.serve(lambda h: self.reply(
            h, {"active": "false", "azp": "x", "scope": "secrets:read"}))
        try:
            for path, (claims, error) in self.verify_with(url):
                self.assertIsNone(claims, f"{path} accepted active='false'")
                self.assertIsNotNone(error)
        finally:
            server.shutdown()
            server.server_close()

    def test_redirect_is_not_followed(self):
        good = {"active": True, "azp": "x", "scope": "secrets:read"}
        target, target_url = self.serve(lambda h: self.reply(h, good))
        server, url = self.serve(lambda h: self.reply(
            h, {}, status=302,
            headers={"Location": target_url + "/introspect"}))
        try:
            for path, (claims, error) in self.verify_with(url):
                self.assertIsNone(claims, f"{path} followed the redirect")
                self.assertIsNotNone(error)
        finally:
            for s in (server, target):
                s.shutdown()
                s.server_close()

    def test_transport_failure_message_is_fixed(self):
        server, url = self.serve(lambda h: None)
        server.shutdown()
        server.server_close()
        for path, (claims, error) in self.verify_with(url):
            self.assertIsNone(claims)
            self.assertEqual(error, "Identity service unavailable",
                             f"{path} exposed: {error}")

    def test_http_error_message_is_fixed(self):
        server, url = self.serve(lambda h: self.reply(h, {}, status=500))
        try:
            for path, (claims, error) in self.verify_with(url):
                self.assertIsNone(claims)
                self.assertEqual(error, "Identity service unavailable",
                                 f"{path} exposed: {error}")
        finally:
            server.shutdown()
            server.server_close()

    def test_truncated_response_is_handled(self):
        def truncated(h):
            h.send_response(200)
            h.send_header("Content-Type", "application/json")
            h.send_header("Content-Length", "100")
            h.end_headers()
            h.wfile.write(b'{"active": tr')
            h.wfile.flush()
            h.close_connection = True
        server, url = self.serve(truncated)
        try:
            for path, (claims, error) in self.verify_with(url):
                self.assertIsNone(claims)
                self.assertEqual(error, "Identity service unavailable", path)
        finally:
            server.shutdown()
            server.server_close()

    def test_inactive_token_keeps_its_reason(self):
        server, url = self.serve(lambda h: self.reply(h, {"active": False}))
        try:
            for path, (claims, error) in self.verify_with(url):
                self.assertIsNone(claims)
                self.assertEqual(error, "Token is not active", path)
        finally:
            server.shutdown()
            server.server_close()

    def test_active_token_is_accepted(self):
        good = {"active": True, "azp": "x", "scope": "deployments:read"}
        server, url = self.serve(lambda h: self.reply(h, good))
        try:
            for path, (claims, error) in self.verify_with(url):
                self.assertIsNone(error, path)
                self.assertEqual(claims["azp"], "x")
        finally:
            server.shutdown()
            server.server_close()


class DeploymentIdTests(unittest.TestCase):
    """A created deployment never reuses the id of an existing one."""

    WRITER = {"active": True, "sub": "s-1", "azp": "deployment-agent",
              "preferred_username": "deployment-agent",
              "scope": "deployments:write"}

    @classmethod
    def setUpClass(cls):
        cls.api = load("target_api_ids", "target-api/app.py",
                       env={"REQUIRE_AUTH": "true"})
        cls.api.verify_token = lambda t: (dict(cls.WRITER), None)
        cls.mcp = load("mcp_server_ids", "mcp-server/server.py",
                       env={"REQUIRE_AUTH": "true"})

    def setUp(self):
        self.saved = [list(self.api.DEPLOYMENTS), list(self.mcp.DEPLOYMENTS)]

    def tearDown(self):
        self.api.DEPLOYMENTS[:] = self.saved[0]
        self.mcp.DEPLOYMENTS[:] = self.saved[1]

    def assert_unique(self, deployments):
        ids = [d["id"] for d in deployments]
        self.assertEqual(len(ids), len(set(ids)), f"duplicate ids: {ids}")

    def test_target_api_create_after_delete(self):
        client = self.api.app.test_client()
        headers = {"Authorization": "Bearer good"}
        self.assertEqual(client.delete("/api/deployments/1",
                                       headers=headers).status_code, 200)
        self.assertEqual(client.post("/api/deployments", headers=headers,
                                     json={"name": "x"}).status_code, 201)
        self.assert_unique(self.api.DEPLOYMENTS)

    def test_mcp_server_create_after_delete(self):
        _, error, _ = self.mcp.execute_tool(
            "delete_deployment", {"id": 1}, dict(self.WRITER))
        self.assertIsNone(error)
        _, error, _ = self.mcp.execute_tool(
            "create_deployment", {"name": "x"}, dict(self.WRITER))
        self.assertIsNone(error)
        self.assert_unique(self.mcp.DEPLOYMENTS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
