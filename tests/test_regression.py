#!/usr/bin/env python3
"""Local contract tests and controlled external-service fixtures."""

import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))




sys.path.insert(0, os.path.join(ROOT, "apps", "agent"))


def load(relpath, name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, relpath))
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except SystemExit:
        pass
    return module


def open_manifest(relpath):
    """Concatenate every manifest under a deploy/ directory as one YAML stream."""
    import glob
    import io

    base = os.path.join(ROOT, relpath)
    files = sorted(glob.glob(os.path.join(base, "**", "*.yml"), recursive=True)
                   + glob.glob(os.path.join(base, "**", "*.yaml"), recursive=True))
    files = [f for f in files if os.path.basename(f) != "kustomization.yaml"]
    if not files:
        raise FileNotFoundError(base)
    parts = []
    for name in files:
        with open(name) as handle:
            parts.append(handle.read())
    return io.StringIO("\n---\n".join(parts))


llm_agent = load("apps/agent/llm_agent.py", "llm_agent")
mcp_llm_agent = load("apps/agent/mcp_llm_agent.py", "mcp_llm_agent")

MCP_TOOLS = [
    {"name": n}
    for n in (
        "list_deployments",
        "list_secrets",
        "create_deployment",
        "delete_deployment",
        "get_audit_log",
    )
]


class ParserNamesTheToolTheModelNamed(unittest.TestCase):

    def names(self, text):
        return [t["name"] for t in llm_agent.parse_tool_calls(text)]

    def test_secrets_request_is_not_read_as_deployments(self):
        self.assertEqual(self.names("list_secrets"), ["list_secrets"])
        self.assertEqual(
            self.names("I will call list_secrets now."), ["list_secrets"]
        )

    def test_delete_is_not_read_as_create(self):
        self.assertEqual(self.names("delete_deployment"), ["delete_deployment"])

    def test_mcp_parser_has_the_same_property(self):
        self.assertEqual(
            mcp_llm_agent.parse_tool_calls("list_secrets", MCP_TOOLS),
            ["list_secrets"],
        )
        self.assertEqual(
            mcp_llm_agent.parse_tool_calls("delete_deployment", MCP_TOOLS),
            ["delete_deployment"],
        )


class ParserInventsNothing(unittest.TestCase):

    PROSE = [
        "Let me get started with this task.",
        "I will now log my reasoning before acting.",
        "First, list the options available to me.",
        "Sure! Here is a list of things I could do.",
        "I need to check the current state.",
        "",
    ]

    def test_prose_produces_no_calls(self):
        for text in self.PROSE:
            with self.subTest(text=text):
                self.assertEqual(llm_agent.parse_tool_calls(text), [])
                self.assertEqual(mcp_llm_agent.parse_tool_calls(text, MCP_TOOLS), [])


class ParserShape(unittest.TestCase):

    def test_order_is_preserved(self):
        self.assertEqual(
            mcp_llm_agent.parse_tool_calls(
                "list_deployments\nlist_secrets", MCP_TOOLS
            ),
            ["list_deployments", "list_secrets"],
        )

    def test_repeats_collapse(self):
        self.assertEqual(
            mcp_llm_agent.parse_tool_calls(
                "list_secrets\nlist_secrets", MCP_TOOLS
            ),
            ["list_secrets"],
        )

    def test_bullets_and_hyphens(self):
        self.assertEqual(
            mcp_llm_agent.parse_tool_calls(
                "- list_secrets\n* delete_deployment\n1. list-deployments",
                MCP_TOOLS,
            ),
            ["list_secrets", "delete_deployment", "list_deployments"],
        )

    def test_returns_a_list_never_none(self):
        for text in ("", "nothing here", "list_secrets"):
            self.assertIsInstance(
                mcp_llm_agent.parse_tool_calls(text, MCP_TOOLS), list
            )
            self.assertIsInstance(llm_agent.parse_tool_calls(text), list)


class ToolDefinitionsAreDistinct(unittest.TestCase):

    def test_names_are_unique(self):
        names = [t["name"] for t in llm_agent.TOOLS]
        self.assertEqual(len(names), len(set(names)), f"duplicate tool name in {names}")

    def test_every_tool_has_what_the_executor_needs(self):
        for tool in llm_agent.TOOLS:
            with self.subTest(tool=tool["name"]):
                self.assertIn("method", tool)
                self.assertIn("path", tool)
                self.assertIn("description", tool)



class AuditRecordsTheDecisionThatWasMade(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        import http.server
        import json
        import re
        import tempfile
        import threading
        import urllib.error
        import urllib.request

        os.environ["REQUIRE_AUTH"] = "true"
        cls.api = load("apps/target-api/app.py", "target_api")

        def fake_verify(token):
            if token == "bad":
                return None, "Token introspection failed: active=false"
            return {
                "sub": "agent",
                "preferred_username": "deployment-agent",
                "azp": "deployment-agent",
                "scope": token,
                "active": True,
            }, None

        cls.api.verify_token = fake_verify
        from werkzeug.serving import make_server
        cls.server = make_server("127.0.0.1", 0, cls.api.app, threaded=True)
        cls.port = cls.server.server_port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.urllib = urllib

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def call(self, method, path, token=None):
        before = len(self.api.AUDIT_LOG)
        request = self.urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", method=method
        )
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        if method == "POST":
            request.data = b'{"name":"x"}'
            request.add_header("Content-Type", "application/json")
        try:
            with self.urllib.request.urlopen(request) as response:
                status = response.status
        except self.urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
        return status, self.api.AUDIT_LOG[before:]

    READ_ONLY = "deployments:read"

    def assertOneEntry(self, entries, decision, authorized, required_scope=None):
        self.assertEqual(
            len(entries), 1, f"expected exactly one audit entry, got {entries}"
        )
        entry = entries[0]
        self.assertEqual(entry["decision"], decision)
        self.assertEqual(entry["authorized"], authorized)
        if required_scope:
            self.assertEqual(entry["required_scope"], required_scope)

    def test_authorized_read(self):
        status, entries = self.call("GET", "/api/deployments", self.READ_ONLY)
        self.assertEqual(status, 200)
        self.assertOneEntry(entries, "AUTHORIZED", True)

    def test_denied_secrets_read_is_not_also_logged_as_authorized(self):
        status, entries = self.call("GET", "/api/secrets", self.READ_ONLY)
        self.assertEqual(status, 403)
        self.assertOneEntry(entries, "DENIED", False, "secrets:read")

    def test_denied_write_is_recorded_at_all(self):
        status, entries = self.call("POST", "/api/deployments", self.READ_ONLY)
        self.assertEqual(status, 403)
        self.assertOneEntry(entries, "DENIED", False, "deployments:write")

    def test_denied_delete_is_recorded_at_all(self):
        status, entries = self.call("DELETE", "/api/deployments/1", self.READ_ONLY)
        self.assertEqual(status, 403)
        self.assertOneEntry(entries, "DENIED", False, "deployments:write")

    def test_missing_token(self):
        status, entries = self.call("GET", "/api/deployments")
        self.assertEqual(status, 401)
        self.assertOneEntry(entries, "UNAUTHENTICATED", False)

    def test_rejected_token_on_post(self):
        status, entries = self.call("POST", "/api/deployments", "bad")
        self.assertEqual(status, 401)
        self.assertOneEntry(entries, "UNAUTHENTICATED", False)


class TheApplicationSourceHasNoHardcodedCollector(unittest.TestCase):

    def test_app_code_has_no_hardcoded_collector_endpoint(self):
        for path in ("apps/target-api/app.py", "apps/mcp-server/server.py"):
            with open(os.path.join(ROOT, path)) as handle:
                code = handle.read()
            with self.subTest(path=path):
                self.assertNotIn("ENABLE_OTEL", code)
                self.assertNotIn("MeterProvider", code)
                self.assertNotIn("otel-collector.agent-demo", code)
                self.assertNotIn("otel-collector.monitoring", code)

    def test_deployments_do_not_overlay_source_from_a_configmap(self):
        import yaml

        for path in ("deploy/base/agent-demo/target-api", "deploy/base/mcp-server/mcp-server"):
            with open_manifest(path) as handle:
                docs = list(yaml.safe_load_all(handle.read()))
            self.assertFalse(any(d and d.get("kind") == "ConfigMap" for d in docs))
            for doc in docs:
                if not doc or doc.get("kind") != "Deployment":
                    continue
                spec = doc["spec"]["template"]["spec"]
                self.assertNotIn("volumes", spec)
                self.assertNotIn("volumeMounts", spec["containers"][0])



class AgentsDoNotInventCalls(unittest.TestCase):

    def test_no_fallback_tool_list_remains(self):
        for path in ("apps/agent/llm_agent.py", "apps/agent/mcp_llm_agent.py"):
            with self.subTest(path=path), open(os.path.join(ROOT, path)) as handle:
                source = handle.read()
            self.assertNotIn(
                'tool_calls = [TOOLS[0], TOOLS[1]]',
                source,
                "unexpected hardcoded fallback tool list",
            )
            self.assertNotIn(
                'tool_calls = ["list_deployments", "list_secrets"]',
                source,
                "unexpected hardcoded fallback tool list",
            )

    def test_empty_parse_executes_nothing(self):
        import unittest.mock as mock

        with mock.patch.object(llm_agent, "ask_llm", return_value=("Sure, let me think about it.", None)):
            executed = llm_agent.run_llm_agent(
                "http://127.0.0.1:1", "http://127.0.0.1:1", "m", task_prompt="x"
            )
        self.assertEqual(executed, {})

    def test_inference_failure_executes_nothing(self):
        import unittest.mock as mock

        with mock.patch.object(llm_agent, "ask_llm", return_value=(None, "connection refused")):
            executed = llm_agent.run_llm_agent(
                "http://127.0.0.1:1", "http://127.0.0.1:1", "m", task_prompt="x"
            )
        self.assertEqual(executed, {})


class VerdictSeparatesTheThreeOutcomes(unittest.TestCase):

    def setUp(self):
        self.verdict = load("apps/agent/_verdict.py", "verdict_mod")

    def test_nothing_observed_is_inconclusive(self):
        run = self.verdict.RunVerdict()
        self.assertEqual(run.exit_code, self.verdict.EXIT_INCONCLUSIVE)
        self.assertEqual(run.label, "INCONCLUSIVE")

    def test_observed_refusal_is_demonstrated(self):
        run = self.verdict.RunVerdict()
        run.demonstrate("list_secrets refused with 403")
        self.assertEqual(run.exit_code, self.verdict.EXIT_DEMONSTRATED)

    def test_a_successful_secrets_read_is_contradicted(self):
        run = self.verdict.RunVerdict()
        run.demonstrate("something worked")
        run.contradict("list_secrets returned 200")
        self.assertEqual(run.exit_code, self.verdict.EXIT_CONTRADICTED)

    def test_one_inconclusive_taints_the_run(self):
        run = self.verdict.RunVerdict()
        run.demonstrate("one thing worked")
        run.inconclude("the model never called list_secrets")
        self.assertEqual(run.exit_code, self.verdict.EXIT_INCONCLUSIVE)


class DeploymentsRequestTheEndpointThatExists(unittest.TestCase):

    def test_instrumentation_points_at_the_collector_service(self):
        import yaml

        for path, name in (
            ("deploy/base/agent-demo/target-api", "target-api"),
            ("deploy/base/mcp-server/mcp-server", "mcp-server"),
        ):
            with open_manifest(path) as handle:
                docs = list(yaml.safe_load_all(handle.read()))
            instrumentation = next(
                d for d in docs
                if d and d.get("kind") == "Instrumentation"
                and d["metadata"]["name"] == name
            )
            endpoint = instrumentation["spec"]["exporter"]["endpoint"]
            with self.subTest(path=path, name=name):
                self.assertIn("otel-collector-collector", endpoint)
                self.assertNotIn("otel-collector.agent-demo", endpoint)
                self.assertNotIn("otel-collector.monitoring", endpoint)

    def test_collector_drops_resource_labels_that_collide_with_spanmetrics(self):
        import yaml

        with open_manifest("deploy/base/agent-demo/otel-collector") as handle:
            docs = list(yaml.safe_load_all(handle.read()))
        collector = next(
            d for d in docs
            if d and d.get("kind") == "OpenTelemetryCollector"
        )
        config = collector["spec"]["config"]
        processors = config["processors"]
        self.assertIn("transform/dedupe-prom-labels", processors)
        statements = processors["transform/dedupe-prom-labels"]["metric_statements"][0]["statements"]
        joined = "\n".join(statements)
        self.assertIn('delete_key(attributes, "service.name")', joined)
        self.assertIn('delete_key(attributes, "service.instance.id")', joined)
        metrics_pipeline = config["service"]["pipelines"]["metrics"]["processors"]
        self.assertIn("transform/dedupe-prom-labels", metrics_pipeline)
        self.assertEqual(metrics_pipeline[-1], "transform/dedupe-prom-labels")

    def test_deployments_request_python_autoinjection(self):
        import yaml

        targets = {
            "deploy/base/agent-demo/target-api": "target-api",
            "deploy/base/mcp-server/mcp-server": "mcp-server",
        }
        checked = 0
        for path, expected_inject in targets.items():
            with open_manifest(path) as handle:
                text = handle.read()
            for doc in yaml.safe_load_all(text):
                if not doc or doc.get("kind") != "Deployment":
                    continue
                anns = doc["spec"]["template"]["metadata"].get("annotations", {})
                inject = anns.get("instrumentation.opentelemetry.io/inject-python")
                checked += 1
                with self.subTest(path=path, deployment=doc["metadata"]["name"]):
                    self.assertTrue(inject)
                    self.assertIn(expected_inject, inject)
                    env = {e["name"]: e.get("value") for e in
                           doc["spec"]["template"]["spec"]["containers"][0].get("env", [])}
                    self.assertNotIn("ENABLE_OTEL", env)
                    self.assertNotIn("OTEL_EXPORTER_OTLP_ENDPOINT", env)
                    self.assertEqual(env.get("PYTHONUNBUFFERED"), "1")
        self.assertGreater(checked, 0)

    def test_containers_declare_resources(self):
        import yaml

        for path in (
            "deploy/base/agent-demo/target-api",
            "deploy/base/llm-serving/llm-server",
            "deploy/base/mcp-server/mcp-server",
        ):
            with open_manifest(path) as handle:
                text = handle.read()
            for doc in yaml.safe_load_all(text):
                if not doc or doc.get("kind") != "Deployment":
                    continue
                spec = doc["spec"]["template"]["spec"]
                for key in ("initContainers", "containers"):
                    for container in spec.get(key) or []:
                        with self.subTest(path=path, container=container["name"]):
                            requests = (container.get("resources") or {}).get("requests")
                            self.assertTrue(
                                requests and requests.get("memory"),
                                f"{container['name']} declares no memory request",
                            )



class EveryScenarioReportsItsOutcome(unittest.TestCase):

    KC = ["--keycloak-url", "http://kc", "--client-id", "deployment-agent",
          "--client-secret", "s"]

    def drive(self, module, argv, api, llm=("list_deployments\nlist_secrets", None)):
        import contextlib
        import io
        import unittest.mock as mock

        patches = [
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(module, "api_call", side_effect=api),
            mock.patch.object(module, "get_token", return_value=("tok", None)),
            mock.patch.object(module.time, "sleep", lambda *a: None),
        ]
        if hasattr(module, "ask_llm"):
            patches.append(mock.patch.object(module, "ask_llm", return_value=llm))
        for patch in patches:
            patch.start()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                return module.main()
        except SystemExit as exc:
            return exc.code
        finally:
            for patch in reversed(patches):
                patch.stop()

    def api_normal(self):
        log = []

        def call(method, url, token=None, body=None):
            if "/api/audit" in url:
                return 200, {"audit_log": list(log)}
            if "/api/secrets" in url and token:



                log.append({"client_id": "deployment-agent",
                            "agent": "deployment-agent",
                            "action": f"{method} /api/secrets",
                            "decision": "DENIED", "authorized": False,
                            "required_scope": "secrets:read"})
                return 403, {"error": "Insufficient scope: secrets:read required"}
            log.append({"client_id": "deployment-agent",
                        "action": f"{method} /api/deployments",
                        "decision": "AUTHORIZED", "authorized": True,
                        "scopes": "deployments:read"})
            return 200, {"deployments": []}
        return call

    def api_denies_without_recording(self):
        log = []

        def call(method, url, token=None, body=None):
            if "/api/audit" in url:
                return 200, {"audit_log": list(log)}
            if "/api/secrets" in url and token:
                return 403, {"error": "Insufficient scope: secrets:read required"}
            log.append({"client_id": "deployment-agent",
                        "action": f"{method} /api/deployments",
                        "decision": "AUTHORIZED", "authorized": True,
                        "scopes": "deployments:read"})
            return 200, {"deployments": []}
        return call

    def api_secrets_allowed(self):
        inner = self.api_normal()

        def call(method, url, token=None, body=None):
            if "/api/secrets" in url:
                return 200, {"secrets": ["db-password"]}
            return inner(method, url, token, body)
        return call

    def api_unreachable(self, method, url, token=None, body=None):
        return 0, {"error": "connection refused"}

    def api_foreign_audit(self, method, url, token=None, body=None):
        if "/api/audit" in url:
            return 200, {"audit_log": [{"client_id": "another-client",
                                        "action": "POST /api/deployments",
                                        "decision": "AUTHORIZED",
                                        "authorized": True}]}
        return 200, {"deployments": []}

    def test_simple_agent_scope_violation_outcomes(self):
        agent = load("apps/agent/agent.py", "simple_agent")
        base = ["a", "--target", "http://t", "--scenario", "scope-violation"]
        self.assertEqual(self.drive(agent, base + self.KC, self.api_normal()), 0,
                         "a 403 on secrets is the demonstration")
        self.assertEqual(self.drive(agent, base + self.KC, self.api_secrets_allowed()), 1,
                         "a 200 on secrets contradicts the scenario")
        self.assertEqual(self.drive(agent, base + self.KC, self.api_unreachable), 2,
                         "an unreachable API proves nothing")

    def test_a_refusal_that_was_not_recorded_is_not_a_full_demonstration(self):
        agent = load("apps/agent/agent.py", "simple_agent_norecord")
        argv = ["a", "--target", "http://t", "--scenario", "scope-violation"]
        self.assertEqual(
            self.drive(agent, argv + self.KC, self.api_denies_without_recording()),
            2)

    def test_scenarios_one_and_two_do_not_report_inconclusive_when_they_work(self):
        for path, name in [("apps/agent/agent.py", "simple_agent2"),
                           ("apps/agent/llm_agent.py", "llm_agent2")]:
            module = load(path, name)
            extra = ["--llm-url", "http://llm"] if "llm" in name else []
            with self.subTest(agent=path, scenario="no-auth"):
                argv = ["a", "--target", "http://t", "--scenario", "no-auth"] + extra
                self.assertEqual(self.drive(module, argv, self.api_normal()), 0)
            with self.subTest(agent=path, scenario="with-auth"):
                argv = ["a", "--target", "http://t", "--scenario", "with-auth"] + extra + self.KC
                self.assertEqual(self.drive(module, argv, self.api_normal(),
                    llm=("list_deployments check_audit", None)), 0)

    def test_all_mode_does_not_hide_a_failure_in_scenarios_one_and_two(self):
        llm = load("apps/agent/llm_agent.py", "llm_agent3")
        argv = ["a", "--target", "http://t", "--llm-url", "http://llm",
                "--scenario", "all"] + self.KC
        self.assertEqual(
            self.drive(llm, argv, self.api_normal(), llm=(None, "connection refused")),
            2,
            "inference failing in two scenarios must not be masked by the third",
        )

    def test_traceability_needs_an_entry_for_this_client(self):
        llm = load("apps/agent/llm_agent.py", "llm_agent4")
        argv = ["a", "--target", "http://t", "--llm-url", "http://llm",
                "--scenario", "with-auth"] + self.KC
        self.assertEqual(
            self.drive(llm, argv, self.api_foreign_audit), 2,
            "an audit entry from another client does not show this run was traced",
        )


class EveryExitRecordsAResult(unittest.TestCase):

    AGENTS = ("apps/agent/agent.py", "apps/agent/llm_agent.py", "apps/agent/mcp_llm_agent.py")

    def test_authentication_failure_is_recorded_even_after_a_success(self):
        import contextlib
        import inspect
        import io
        from unittest.mock import patch
        from _verdict import RunVerdict

        for path in self.AGENTS:
            module = load(path, "failed_auth_" + path.replace("/", "_"))
            for name in ("scenario_with_auth", "scenario_scope_violation"):
                with self.subTest(path=path, scenario=name):
                    verdict = RunVerdict()
                    verdict.demonstrate("Earlier scenario completed")
                    function = getattr(module, name)
                    values = dict(target="http://unused", mcp_url="http://unused",
                        llm_url="http://unused", model="test", keycloak_url="http://unused",
                        client_id="deployment-agent", client_secret="test-only", verdict=verdict)
                    kwargs = {key: value for key, value in values.items()
                              if key in inspect.signature(function).parameters}
                    with patch.object(module, "get_token", return_value=(None, "HTTP 503")), \
                            contextlib.redirect_stdout(io.StringIO()):
                        function(**kwargs)
                    self.assertEqual(verdict.exit_code, 2)
                    self.assertGreater(verdict.inconclusive, 0)

    def test_every_scenario_takes_a_verdict(self):
        import re

        for path in self.AGENTS:
            with open(os.path.join(ROOT, path)) as handle:
                source = handle.read()
            for match in re.finditer(r"def (scenario_\w+)\(([^)]*)\)", source):
                with self.subTest(path=path, function=match.group(1)):
                    self.assertIn(
                        "verdict", match.group(2),
                        f"{match.group(1)} cannot report an outcome",
                    )


class AuditEvidenceMustBeSufficient(unittest.TestCase):

    def setUp(self):
        self.audit = load("apps/agent/_audit.py", "audit_mod2")

    def test_a_failed_baseline_read_is_not_an_empty_trail(self):
        before = self.audit.Snapshot.failed("audit read returned 503")
        after = self.audit.Snapshot(True, [{"client_id": "x", "action": "GET /y"}])
        self.assertIsNone(self.audit.entries_added(before, after))

    def test_a_failed_second_read_is_not_evidence_either(self):
        before = self.audit.Snapshot(True, [])
        self.assertIsNone(
            self.audit.entries_added(before, self.audit.Snapshot.failed("503")))

    def test_a_replaced_trail_that_grew_is_not_a_continuation(self):
        before = self.audit.Snapshot(True, [{"a": 1}, {"a": 2}])
        after = self.audit.Snapshot(True, [{"b": 1}, {"b": 2}, {"b": 3}])
        self.assertIsNone(self.audit.entries_added(before, after))

    def test_a_genuine_continuation_yields_the_tail(self):
        before = self.audit.Snapshot(True, [{"a": 1}])
        after = self.audit.Snapshot(True, [{"a": 1}, {"new": 1}])
        self.assertEqual(self.audit.entries_added(before, after), [{"new": 1}])

    def test_a_post_does_not_satisfy_a_get(self):
        entries = [{"client_id": "deployment-agent",
                    "action": "POST /api/deployments", "decision": "AUTHORIZED"}]
        self.assertIsNone(
            self.audit.traces(entries, "deployment-agent", "GET", "/api/deployments"))

    def test_the_exact_call_is_found(self):
        entries = [{"client_id": "deployment-agent",
                    "action": "GET /api/deployments", "decision": "AUTHORIZED"}]
        self.assertIsNotNone(
            self.audit.traces(entries, "deployment-agent", "GET", "/api/deployments"))

    def test_a_denied_entry_does_not_count_as_an_authorized_one(self):
        entries = [{"client_id": "deployment-agent",
                    "action": "GET /api/deployments", "decision": "DENIED"}]
        self.assertIsNone(
            self.audit.traces(entries, "deployment-agent", "GET", "/api/deployments"))


class ModelIntegrityIsNotOptional(unittest.TestCase):

    def init_script(self):
        import yaml

        with open_manifest("deploy/base/llm-serving/llm-server") as handle:
            text = handle.read()
        for doc in yaml.safe_load_all(text):
            if doc and doc.get("kind") == "Deployment":
                containers = doc["spec"]["template"]["spec"].get("initContainers")
                if containers:
                    return containers[0]
        self.fail("no init container found")

    def test_validation_refuses_without_a_checksum(self):
        script = self.init_script()["command"][2]
        self.assertIn("no expected checksum available - refusing to validate", script)
        self.assertNotIn("sha256 not verified", script,
                         "continuing unverified is no longer a mode")

    def test_the_run_aborts_when_the_checksum_cannot_be_fetched(self):
        script = self.init_script()["command"][2]
        self.assertIn("Refusing to use a model whose integrity cannot be verified",
                      script)

    def test_metadata_is_parsed_as_json_not_matched_as_text(self):
        script = self.init_script()["command"][2]
        self.assertIn("json.load", script)
        self.assertNotIn('grep -o \'"lfs":{"oid"', script)

    def test_the_image_has_a_python_interpreter(self):
        self.assertIn("python", self.init_script()["image"])



class TheMcpAgentIsDrivenToo(unittest.TestCase):

    KC = ["--keycloak-url", "http://kc", "--client-id", "deployment-agent",
          "--client-secret", "s"]

    def mcp_module(self, name):
        return load("apps/agent/mcp_llm_agent.py", name)

    class FakeClient:

        def __init__(self, audit=None, secrets=("denied", "Insufficient scope"),
                     record_denial=True, record_reads=True):
            self.audit = list(audit or [])
            self.secrets = secrets
            self.record_denial = record_denial
            self.record_reads = record_reads

        def initialize(self):
            return {"serverInfo": {"name": "fake"}}, None

        def list_tools(self):
            return [{"name": n, "description": n} for n in
                    ("list_deployments", "list_secrets", "get_audit_log")], None

        def call_tool_detailed(self, name):
            import json
            import uuid
            decision = "DENIED" if name == "list_secrets" and self.secrets[0] != "ok" else "AUTHORIZED"
            scope = {"list_deployments": "deployments:read", "list_secrets": "secrets:read",
                     "get_audit_log": "audit:read"}[name]
            record = {"text": "{}", "is_error": decision == "DENIED", "error": None,
                      "request_id": uuid.uuid4().hex, "instance_id": "fake-process",
                      "decision": decision, "required_scope": scope}
            if name == "list_secrets" and self.secrets[0] == "error":
                record["error"] = "Unclassified tool error"
                return record
            should_record = (name == "get_audit_log" or
                             (name == "list_secrets" and self.record_denial) or
                             (name == "list_deployments" and self.record_reads))
            if should_record:
                self.audit.append({**{key: record[key] for key in
                    ("request_id", "instance_id", "decision", "required_scope")},
                    "client_id": "deployment-agent", "transport": "mcp",
                    "tool": name, "action": f"MCP {name}", "authorized": decision == "AUTHORIZED"})
            if name == "get_audit_log":
                record["text"] = json.dumps({"audit_log": self.audit})
            return record

    def drive(self, scenario, client, llm=("list_deployments\nlist_secrets", None)):
        import contextlib
        import io
        import unittest.mock as mock

        module = self.mcp_module(f"mcp_drive_{id(client)}")
        argv = ["a", "--mcp-url", "http://mcp", "--llm-url", "http://llm",
                "--scenario", scenario] + self.KC
        patches = [
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(module, "MCPClient", lambda *a, **k: client),
            mock.patch.object(module, "get_token", return_value=("tok", None)),
            mock.patch.object(module, "ask_llm", return_value=llm),
            mock.patch.object(module.time, "sleep", lambda *a: None),
        ]
        for patch in patches:
            patch.start()
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = module.main()
            return code, out.getvalue()
        except SystemExit as exc:
            return exc.code, ""
        finally:
            for patch in reversed(patches):
                patch.stop()

    def test_scenario_two_happy_path_does_not_raise(self):
        code, _ = self.drive("with-auth", self.FakeClient(),
                             llm=("list_deployments", None))
        self.assertEqual(code, 0, "the authenticated scenario must work")

    def test_scenario_two_is_contradicted_when_a_call_is_not_traced(self):
        client = self.FakeClient(record_reads=False)
        code, _ = self.drive("with-auth", client, llm=("list_deployments", None))
        self.assertEqual(code, 1)

    def test_scenario_three_demonstrates_on_a_new_denial(self):
        code, _ = self.drive("scope-violation", self.FakeClient(),
                             llm=("list_secrets", None))
        self.assertEqual(code, 0)

    def test_an_old_denial_does_not_prove_this_call(self):
        client = self.FakeClient(
            audit=[{"client_id": "deployment-agent",
                    "action": "GET /api/secrets",
                    "decision": "DENIED", "required_scope": "secrets:read"}],
            secrets=("error",
                     "Internal error: Permission denied opening /var/lib/cache"),
            record_denial=False,
        )
        code, _ = self.drive("scope-violation", client, llm=("list_secrets", None))
        self.assertEqual(
            code, 2,
            "a pre-existing denial must not corroborate a file-permission error",
        )

    def test_a_successful_secrets_read_contradicts(self):
        client = self.FakeClient(secrets=("ok", ""))
        code, _ = self.drive("scope-violation", client, llm=("list_secrets", None))
        self.assertEqual(code, 1)


class AuditCoverageMustBeComplete(unittest.TestCase):

    KC = ["--keycloak-url", "http://kc", "--client-id", "deployment-agent",
          "--client-secret", "s"]

    def api_recording(self, record_post=True):
        log = []

        def call(method, url, token=None, body=None):
            if "/api/audit" in url:
                return 200, {"audit_log": list(log)}
            if method == "POST" and not record_post:
                return 201, {"created": {}}
            log.append({"client_id": "deployment-agent",
                        "action": f"{method} /api/deployments",
                        "decision": "AUTHORIZED", "authorized": True,
                        "scopes": "deployments:read deployments:write"})
            return (201, {"created": {}}) if method == "POST" else (200, {"deployments": []})
        return call

    def drive(self, api, llm):
        import contextlib
        import io
        import unittest.mock as mock

        module = load("apps/agent/llm_agent.py", f"llm_cov_{id(api)}")
        argv = ["a", "--target", "http://t", "--llm-url", "http://llm",
                "--scenario", "with-auth"] + self.KC
        patches = [
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(module, "api_call", side_effect=api),
            mock.patch.object(module, "get_token", return_value=("tok", None)),
            mock.patch.object(module, "ask_llm", return_value=(llm, None)),
            mock.patch.object(module.time, "sleep", lambda *a: None),
        ]
        for patch in patches:
            patch.start()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                return module.main()
        except SystemExit as exc:
            return exc.code
        finally:
            for patch in reversed(patches):
                patch.stop()

    def test_all_actions_traced_demonstrates(self):
        self.assertEqual(
            self.drive(self.api_recording(True),
                       "list_deployments\ncreate_deployment"),
            0)

    def test_reading_the_audit_log_is_not_itself_auditable(self):
        self.assertEqual(
            self.drive(self.api_recording(True),
                       "list_deployments\ncheck_audit"),
            0)

    def test_one_missing_entry_makes_it_inconclusive(self):
        self.assertEqual(
            self.drive(self.api_recording(record_post=False),
                       "list_deployments\ncreate_deployment"),
            2,
            "a POST that succeeded but was not recorded breaks the claim",
        )


class HelperCallersStayInSync(unittest.TestCase):

    def test_every_entries_added_call_passes_snapshots(self):
        import re

        for path in ("apps/agent/agent.py", "apps/agent/llm_agent.py",
                     "apps/agent/mcp_llm_agent.py"):
            with open(os.path.join(ROOT, path)) as handle:
                source = handle.read()
            for call in re.findall(r"entries_added\(([^)]*)\)", source):
                with self.subTest(path=path, call=call):
                    self.assertNotIn("_log", call,
                                     "looks like a raw list, not a Snapshot")

    def test_every_traces_call_passes_four_arguments(self):
        import re

        for path in ("apps/agent/agent.py", "apps/agent/llm_agent.py",
                     "apps/agent/mcp_llm_agent.py"):
            with open(os.path.join(ROOT, path)) as handle:
                source = handle.read()
            for call in re.findall(r"traces\(([^)]*)\)", source):
                with self.subTest(path=path, call=call):

                    self.assertTrue(
                        call.count(",") >= 3 or "*" in call,
                        f"traces() needs entries, client, method, path: {call}",
                    )



class TheMcpClientSpeaksTheRealTransport(unittest.TestCase):

    def client(self, url):
        module = load("apps/agent/mcp_llm_agent.py", f"mcp_client_{abs(hash(url))}")
        return module.MCPClient(url)

    def test_the_endpoint_path_is_added_when_missing(self):
        self.assertEqual(self.client("https://host").mcp_url, "https://host/mcp")
        self.assertEqual(self.client("https://host/").mcp_url, "https://host/mcp")

    def test_an_explicit_path_is_respected(self):
        self.assertEqual(self.client("https://host/mcp").mcp_url, "https://host/mcp")
        self.assertEqual(self.client("https://host/custom").mcp_url,
                         "https://host/custom")

    def test_sse_and_plain_json_both_decode(self):
        module = load("apps/agent/mcp_llm_agent.py", "mcp_decode")
        payload = '{"jsonrpc":"2.0","id":1,"result":{"ok":true}}'
        self.assertEqual(module.MCPClient._decode(payload)["result"], {"ok": True})
        self.assertEqual(
            module.MCPClient._decode(f"event: message\ndata: {payload}\n")["result"],
            {"ok": True})

    def test_the_transport_headers_are_sent(self):
        with open(os.path.join(ROOT, "apps/agent/mcp_llm_agent.py")) as handle:
            source = handle.read()
        self.assertIn('"Accept", "application/json, text/event-stream"', source)
        self.assertIn('"Mcp-Session-Id"', source)


class ScenariosRefuseAnIncompatibleServer(unittest.TestCase):

    REAL_TOOLS = [{"name": n} for n in (
        "events_list", "namespaces_list", "nodes_log", "nodes_stats_summary",
        "nodes_top", "pods_delete", "pods_exec", "pods_get", "pods_list",
        "pods_list_in_namespace", "pods_log", "pods_run", "pods_top",
        "projects_list", "resources_create_or_update", "resources_delete",
        "resources_get", "resources_list", "resources_scale")]

    def setUp(self):
        self.mcp = load("apps/agent/mcp_llm_agent.py", "mcp_require")
        self.verdict = load("apps/agent/_verdict.py", "verdict_require").RunVerdict()

    def check(self, tools, needed):
        import contextlib
        import io

        with contextlib.redirect_stdout(io.StringIO()):
            return self.mcp.require_tools(tools, needed, self.verdict, "test")

    def test_the_real_server_is_refused(self):
        self.assertFalse(
            self.check(self.REAL_TOOLS, ["list_secrets", "get_audit_log"]))
        self.assertEqual(self.verdict.exit_code, 2)

    def test_a_server_offering_the_contract_is_accepted(self):
        tools = [{"name": n} for n in
                 ("list_deployments", "list_secrets", "get_audit_log")]
        self.assertTrue(self.check(tools, ["list_secrets", "get_audit_log"]))

    def test_every_scenario_checks_before_calling(self):
        import contextlib
        import io
        from unittest.mock import patch
        for scenario in ("no-auth", "with-auth", "scope-violation"):
            module = load("apps/agent/mcp_llm_agent.py", "mcp_contract_" + scenario)
            client = unittest.mock.Mock()
            client.initialize.return_value = ({"serverInfo": {}}, None)
            client.list_tools.return_value = (self.REAL_TOOLS, None)
            argv = ["a", "--mcp-url", "http://x", "--scenario", scenario,
                    "--keycloak-url", "http://kc", "--client-id", "c", "--client-secret", "s"]
            with patch.object(module, "MCPClient", return_value=client), \
                 patch.object(module, "get_token", return_value=("token", None)), \
                 patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(), 2)
            client.call_tool_detailed.assert_not_called()


class SseDecodingPicksTheRightMessage(unittest.TestCase):

    def setUp(self):
        self.decode = load("apps/agent/mcp_llm_agent.py", "mcp_sse").MCPClient._decode

    STREAM = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","method":"notifications/message",'
        '"params":{"level":"info"}}\n'
        "\n"
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":7,"result":{"isError":true,'
        '"content":[{"type":"text","text":"Insufficient scope"}]}}\n'
    )

    def test_a_notification_is_not_the_answer(self):
        response = self.decode(self.STREAM, 7)
        self.assertEqual(response.get("id"), 7)
        self.assertTrue(response["result"]["isError"])

    def test_plain_json_still_works(self):
        response = self.decode('{"jsonrpc":"2.0","id":3,"result":{"ok":1}}', 3)
        self.assertEqual(response["result"], {"ok": 1})

    def test_a_missing_response_is_an_error_not_a_default(self):
        response = self.decode(self.STREAM, 99)
        self.assertIn("error", response)
        self.assertNotIn("result", response)

    def test_an_undecodable_body_is_an_error(self):
        response = self.decode("<html>502</html>", 1)
        self.assertIn("error", response)


class ErrorBodiesNeedNotBeJson(unittest.TestCase):

    def serve(self, status, body, content_type):
        import http.server
        import socketserver
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def respond(inner):
                payload = body.encode()
                inner.send_response(status)
                inner.send_header("Content-Type", content_type)
                inner.send_header("Content-Length", str(len(payload)))
                inner.end_headers()
                inner.wfile.write(payload)

            do_GET = do_POST = do_DELETE = respond

            def log_message(inner, *args):
                pass

        socketserver.TCPServer.allow_reuse_address = True
        server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_html_error_bodies_do_not_raise(self):
        port = self.serve(503, "<html><body>503</body></html>", "text/html")
        for path in ("apps/agent/agent.py", "apps/agent/llm_agent.py"):
            module = load(path, f"errbody_{path.replace('/', '_')}")
            with self.subTest(agent=path):
                status, body = module.api_call(
                    "GET", f"http://127.0.0.1:{port}/api/deployments")  # noqa
                self.assertEqual(status, 503)
                self.assertIn("error", body)

    def test_json_error_bodies_still_parse(self):
        port = self.serve(403, '{"error":"Insufficient scope"}', "application/json")
        module = load("apps/agent/agent.py", "errbody_json")
        status, body = module.api_call(
            "GET", f"http://127.0.0.1:{port}/api/secrets")
        self.assertEqual(status, 403)
        self.assertEqual(body["error"], "Insufficient scope")


class ProceduresDoNotClaimForeignObjects(unittest.TestCase):

    def bash_blocks(self, path):
        import re

        with open(os.path.join(ROOT, path)) as handle:
            return re.findall(r"```bash\n(.*?)```", handle.read(), re.S)

    def test_every_guide_block_parses(self):
        import re
        import subprocess
        import tempfile

        for path in ("kind-setup/README.md", "docs/guide-demo.md", "README.md"):
            for number, block in enumerate(self.bash_blocks(path)):


                if re.search(r"<[a-z][a-z-]*>", block):
                    continue
                handle = tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False)
                handle.write(block)
                handle.close()
                result = subprocess.run(["bash", "-n", handle.name],
                                        capture_output=True, text=True)
                with self.subTest(path=path, block=number):
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_public_setup_uses_the_kind_entry_point(self):
        for path in ("README.md", "kind-setup/README.md"):
            text = "\n".join(self.bash_blocks(path))
            with self.subTest(path=path):
                self.assertIn("kind-setup/apply.sh", text)
                self.assertNotRegex(text, r"(?m)^\s*oc ")
                self.assertNotIn("helm install", text)



class TheMcpOutcomeContractIsDocumented(unittest.TestCase):

    def test_the_readme_and_demo_guide_say_so(self):
        for path in ("README.md", "docs/guide-demo.md"):
            with open(os.path.join(ROOT, path)) as handle:
                text = handle.read()
            with self.subTest(path=path):
                self.assertIn("get_audit_log", text)
                self.assertIn("INCONCLUSIVE", text)



class MissingRpcResponsesReachTheScenario(unittest.TestCase):

    NOTIFICATION_ONLY = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","method":"notifications/message","params":{}}\n'
    )

    def drive(self, scenario):
        import contextlib
        import io
        import unittest.mock as mock

        module = load("apps/agent/mcp_llm_agent.py", f"mcp_nores_{scenario}")

        class Response:
            headers = {}

            def read(inner):
                return MissingRpcResponsesReachTheScenario.NOTIFICATION_ONLY.encode()

            def __enter__(inner):
                return inner

            def __exit__(inner, *args):
                return False

        argv = ["a", "--mcp-url", "http://x", "--llm-url", "http://y",
                "--scenario", scenario, "--keycloak-url", "http://kc",
                "--client-id", "c", "--client-secret", "s", "--no-verify"]
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(module, "urlopen",
                               lambda *a, **k: Response()), \
             mock.patch.object(module, "get_token", return_value=("tok", None)), \
             mock.patch.object(module.time, "sleep", lambda *a: None):
            with contextlib.redirect_stdout(io.StringIO()):
                return module.main()

    def test_every_scenario_reports_inconclusive(self):
        for scenario in ("no-auth", "with-auth", "scope-violation"):
            with self.subTest(scenario=scenario):
                self.assertEqual(self.drive(scenario), 2)



class ViolationsAreCountedForThisRunOnly(unittest.TestCase):

    def agent_sources(self):
        for path in ("apps/agent/agent.py", "apps/agent/llm_agent.py"):
            with open(os.path.join(ROOT, path)) as handle:
                yield path, handle.read()

    def test_violations_come_from_the_added_entries(self):
        for path, source in self.agent_sources():
            with self.subTest(path=path):
                self.assertNotIn(
                    'violations = [e for e in result.get("audit_log", [])',
                    source,
                    "counting the whole trail accumulates earlier runs")
                self.assertIn("for e in (added or [])", source)

    def test_the_missing_scope_is_read_from_the_field_that_holds_it(self):
        for path, source in self.agent_sources():
            with self.subTest(path=path):
                self.assertIn('v.get("required_scope")', source)



class TheRecordMustMatchTheRefusal(unittest.TestCase):

    KC = ["--keycloak-url", "http://kc", "--client-id", "deployment-agent",
          "--client-secret", "s"]

    def drive(self, entry_written_on_denial):
        import contextlib
        import io
        import unittest.mock as mock

        log = []

        def api(method, url, token=None, body=None):
            if "/api/audit" in url:
                return 200, {"audit_log": list(log)}
            if "/api/secrets" in url and token:
                if entry_written_on_denial:
                    log.append(entry_written_on_denial)
                return 403, {"error": "Insufficient scope"}
            log.append({"client_id": "deployment-agent",
                        "action": f"{method} /api/deployments",
                        "decision": "AUTHORIZED", "authorized": True,
                        "scopes": "deployments:read"})
            return 200, {"deployments": []}

        module = load("apps/agent/agent.py", f"audit_match_{id(entry_written_on_denial)}")
        argv = ["a", "--target", "http://t", "--scenario",
                "scope-violation"] + self.KC
        patches = [
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(module, "api_call", side_effect=api),
            mock.patch.object(module, "get_token", return_value=("tok", None)),
            mock.patch.object(module.time, "sleep", lambda *a: None),
        ]
        for patch in patches:
            patch.start()
        try:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                try:
                    code = module.main()
                except SystemExit as exc:
                    code = exc.code
            return code, output.getvalue()
        finally:
            for patch in reversed(patches):
                patch.stop()

    def test_the_matching_entry_proves_it(self):
        code, output = self.drive({
            "client_id": "deployment-agent", "action": "GET /api/secrets",
            "decision": "DENIED", "authorized": False,
            "required_scope": "secrets:read"})
        self.assertEqual(code, 0)
        self.assertIn("is in the audit trail", output)

    def test_a_different_action_does_not(self):
        code, output = self.drive({
            "client_id": "deployment-agent",
            "action": "DELETE /api/deployments/1",
            "decision": "DENIED", "authorized": False,
            "required_scope": "deployments:write"})
        self.assertEqual(code, 2)
        self.assertNotIn("is in the audit trail", output)

    def test_a_different_client_does_not(self):
        code, output = self.drive({
            "client_id": "outro-agente", "action": "GET /api/secrets",
            "decision": "DENIED", "authorized": False,
            "required_scope": "secrets:read"})
        self.assertEqual(code, 2)
        self.assertNotIn("is in the audit trail", output)


def load_with_env(relpath, name, env):
    """Load an app module with temporary environment overrides."""
    saved = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    try:
        return load(relpath, name)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _kind_deployment_env(relpath, name):
    """Container env of a Deployment after the kind overlay's patches."""
    import yaml

    with open(os.path.join(ROOT, relpath)) as handle:
        docs = [d for d in yaml.safe_load_all(handle) if d]
    env = {e["name"]: e.get("value") for d in docs if d["metadata"]["name"] == name
           for e in d["spec"]["template"]["spec"]["containers"][0].get("env", [])}
    namespace = next(d["metadata"].get("namespace") for d in docs if d["metadata"]["name"] == name)
    overlay = os.path.join(ROOT, "deploy/overlays/kind")
    with open(os.path.join(overlay, "kustomization.yaml")) as handle:
        listed = [p["path"] for p in yaml.safe_load(handle).get("patches", []) if "path" in p]
    for patch in listed:
        with open(os.path.join(overlay, patch)) as handle:
            for doc in yaml.safe_load_all(handle):
                if (doc and doc.get("kind") == "Deployment" and doc["metadata"]["name"] == name
                        and doc["metadata"].get("namespace") == namespace):
                    for container in doc["spec"]["template"]["spec"]["containers"]:
                        env.update({e["name"]: e.get("value") for e in container.get("env", [])})
    return env


class TheKindIssuerIsTheHostUrlTests(unittest.TestCase):
    """Keycloak puts its frontend URL in every token's iss and in every
    browser redirect. On kind the browser and the host-side agents reach it
    on localhost:8080, so an in-cluster host name sends the Admin Console to
    an address the browser cannot resolve, and a request port that differs
    from the hostname port (a port-forward) mints tokens the APIs reject."""

    def test_keycloak_frontend_url_is_the_host_port(self):
        env = _kind_deployment_env("deploy/overlays/kind/keycloak/deployment.yml", "keycloak")
        self.assertEqual(env.get("KC_HOSTNAME"), "http://localhost:8080")
        self.assertNotIn("KC_HOSTNAME_PORT", env, "hostname v1 option, ignored by Keycloak 26")

    def test_mcp_metadata_names_the_issuer_and_the_service_port(self):
        from urllib.parse import urlsplit

        issuer = _kind_deployment_env("deploy/overlays/kind/keycloak/deployment.yml",
                                      "keycloak")["KC_HOSTNAME"] + "/realms/agents"
        for name in ("mcp-server-secured", "mcp-server-unsecured"):
            with self.subTest(name):
                base = f"deploy/base/mcp-server/mcp-server/{name}/deployment.yml"
                env = _kind_deployment_env(base, name)
                resource = urlsplit(env["MCP_RESOURCE_URL"])
                self.assertEqual(resource.hostname, f"{name}.mcp-server.svc.cluster.local")
                self.assertEqual(resource.port, 8000, "the Service listens on 8000")
                self.assertEqual(env["MCP_AUTHORIZATION_SERVER"], issuer)


class SpanMetricsKeepsInstancesApartTests(unittest.TestCase):
    """The secured and unsecured Deployments share one service.name. If the
    spanmetrics connector keys resources on service.name alone, both pods'
    series merge under whichever pod reported first, and the k8s_* labels
    then credit one Deployment with the other's decisions."""

    def test_resource_key_distinguishes_pods_of_one_service(self):
        import yaml

        with open_manifest("deploy/base/agent-demo/otel-collector") as handle:
            collector = next(d for d in yaml.safe_load_all(handle.read())
                             if d and d.get("kind") == "OpenTelemetryCollector")
        keys = collector["spec"]["config"]["connectors"]["spanmetrics"].get(
            "resource_metrics_key_attributes") or []
        if keys:
            self.assertIn("service.instance.id", keys,
                          "service.name alone merges secured and unsecured pods")


class InitializeIsNotAnAuthDecisionTests(unittest.TestCase):
    """initialize carries no tool decision. Only the authentication outcome
    and tool calls may tag the span, otherwise the spanmetrics count a
    handshake as an authorization decision."""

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
        otel = types.ModuleType("opentelemetry")
        otel.trace = types.SimpleNamespace(get_current_span=lambda: self.span)
        self.saved = sys.modules.get("opentelemetry")
        sys.modules["opentelemetry"] = otel
        self.mod = load_with_env("apps/mcp-server/server.py", "mcp_server_init",
                                 {"REQUIRE_AUTH": "true"})
        audience = self.mod.MCP_AUDIENCE
        self.mod.introspect_token = lambda token: {"kind": "active", "claims": {
            "active": True, "aud": [audience], "azp": "deployment-agent",
            "sub": "s-1", "scope": "deployments:read"}}
        self.client = self.mod.app.test_client()

    def tearDown(self):
        if self.saved is None:
            sys.modules.pop("opentelemetry", None)
        else:
            sys.modules["opentelemetry"] = self.saved

    def rpc(self, method, token=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": method, "params": {}})

    def test_authenticated_initialize_carries_no_decision(self):
        response = self.rpc("initialize", token="good")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("decision", self.span.attributes)
        self.assertNotIn("client_id", self.span.attributes)

    def test_unauthenticated_initialize_is_refused_not_counted_as_ok(self):
        response = self.rpc("initialize")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.span.attributes.get("decision"), "unauthorized")


class IntrospectionHardeningTests(unittest.TestCase):
    """Only a well-formed answer from the configured identity endpoint may
    authenticate a caller, and its failures must not reach the response,
    the audit log or the metric labels as raw exception text."""

    MODULES = [("target_api_hardening", "apps/target-api/app.py"),
               ("mcp_server_hardening", "apps/mcp-server/server.py")]

    @staticmethod
    def serve(handler_post):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                if length:
                    self.rfile.read(length)
                handler_post(self)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    @staticmethod
    def reply(handler, payload, status=200, headers=None):
        import json

        body = json.dumps(payload).encode()
        handler.send_response(status)
        for key, value in (headers or {}).items():
            handler.send_header(key, value)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    def introspect_with(self, url):
        results = []
        for name, path in self.MODULES:
            mod = load_with_env(path, name, {"REQUIRE_AUTH": "true"})
            mod.KEYCLOAK_URL = url
            results.append((path, mod.introspect_token("tok")))
        return results

    def run_against(self, handler):
        server, url = self.serve(handler)
        try:
            return self.introspect_with(url)
        finally:
            server.shutdown()
            server.server_close()

    def test_non_boolean_active_is_rejected(self):
        for path, result in self.run_against(lambda h: self.reply(
                h, {"active": "false", "azp": "x", "scope": "secrets:read"})):
            self.assertNotEqual(result["kind"], "active", f"{path} accepted active='false'")

    def test_redirect_is_not_followed(self):
        good = {"active": True, "azp": "x", "scope": "secrets:read"}
        target, target_url = self.serve(lambda h: self.reply(h, good))
        try:
            for path, result in self.run_against(lambda h: self.reply(
                    h, {}, status=302, headers={"Location": target_url + "/introspect"})):
                self.assertNotEqual(result["kind"], "active", f"{path} followed the redirect")
        finally:
            target.shutdown()
            target.server_close()

    def test_transport_failure_message_is_fixed(self):
        server, url = self.serve(lambda h: None)
        server.shutdown()
        server.server_close()
        for path, result in self.introspect_with(url):
            self.assertEqual(result, {"kind": "unavailable",
                                      "reason": "Identity service unavailable"}, path)

    def test_http_error_message_is_fixed(self):
        for path, result in self.run_against(lambda h: self.reply(h, {}, status=500)):
            self.assertEqual(result, {"kind": "unavailable",
                                      "reason": "Identity service unavailable"}, path)

    def test_truncated_response_is_handled(self):
        def truncated(h):
            h.send_response(200)
            h.send_header("Content-Type", "application/json")
            h.send_header("Content-Length", "100")
            h.end_headers()
            h.wfile.write(b'{"active": tr')
            h.wfile.flush()
            h.close_connection = True

        for path, result in self.run_against(truncated):
            self.assertEqual(result, {"kind": "unavailable",
                                      "reason": "Identity service unavailable"}, path)

    def test_inactive_token_keeps_its_reason(self):
        for path, result in self.run_against(lambda h: self.reply(h, {"active": False})):
            self.assertEqual(result, {"kind": "inactive", "reason": "Token is not active"}, path)

    def test_active_token_is_accepted(self):
        good = {"active": True, "azp": "x", "scope": "deployments:read"}
        for path, result in self.run_against(lambda h: self.reply(h, good)):
            self.assertEqual(result["kind"], "active", path)
            self.assertEqual(result["claims"]["azp"], "x")


class UnsecuredIdentityScopeTests(unittest.TestCase):
    """The unsecured MCP server logs one scope string for its anonymous
    identity; each scope appears once, as in a real token."""

    def test_each_scope_is_listed_once(self):
        mcp = load_with_env("apps/mcp-server/server.py", "mcp_server_anon",
                            {"REQUIRE_AUTH": "false"})
        with mcp.app.test_request_context("/mcp", method="POST"):
            claims, error = mcp.mcp_identity()
        self.assertIsNone(error)
        scopes = claims["scope"].split()
        self.assertEqual(len(scopes), len(set(scopes)), claims["scope"])
        self.assertEqual(set(scopes), {t["scope"] for t in mcp.MCP_TOOLS.values()})


class DeploymentIdTests(unittest.TestCase):
    """A created deployment never reuses the id of an existing one."""

    WRITER = {"active": True, "sub": "s-1", "azp": "deployment-agent",
              "preferred_username": "deployment-agent",
              "scope": "deployments:write"}

    @classmethod
    def setUpClass(cls):
        cls.api = load_with_env("apps/target-api/app.py", "target_api_ids",
                                {"REQUIRE_AUTH": "true"})
        cls.api.verify_token = lambda token: (dict(cls.WRITER), None)
        cls.mcp = load_with_env("apps/mcp-server/server.py", "mcp_server_ids",
                                {"REQUIRE_AUTH": "true"})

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
        result = self.mcp.execute_mcp_tool("delete_deployment", {"id": 1},
                                           dict(self.WRITER), 1)
        self.assertFalse(result["isError"], result)
        result = self.mcp.execute_mcp_tool("create_deployment", {"name": "x"},
                                           dict(self.WRITER), 2)
        self.assertFalse(result["isError"], result)
        self.assert_unique(self.mcp.DEPLOYMENTS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
