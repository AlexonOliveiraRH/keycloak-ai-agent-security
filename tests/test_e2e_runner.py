"""Local contract tests and controlled external-service fixtures."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class RunnerTests(unittest.TestCase):
    def invoke(self, script, *args, fail='', fail_code='2'):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            log = temp / 'calls'
            stub = '#!/bin/bash\nprintf "%s\\n" "$*" >> "$CALLS"\n' \
                   'if [[ -n "$FAIL_MATCH" && "$*" == *"$FAIL_MATCH"* ]]; then exit "$FAIL_CODE"; fi\n'
            for name in ('python3', 'ansible-playbook', 'oc', 'bash'):
                path = temp / name
                path.write_text(stub)
                path.chmod(0o755)
            env = dict(os.environ, PATH=f'{temp}:/usr/bin:/bin', CALLS=str(log),
                       FAIL_MATCH=fail, FAIL_CODE=fail_code,
                       CLUSTER_DOMAIN='apps.example.com',
                       TARGET_API_IMAGE='registry.example.com/demo:1')
            result = subprocess.run(['/bin/bash', str(ROOT / 'scripts' / script), *args],
                env=env, capture_output=True, text=True, input='', timeout=10)
            return result, log.read_text() if log.exists() else ''

    def test_e2e_runs_resource_checks_all_agents_and_both_transports(self):
        result, calls = self.invoke('test-e2e.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('verify.sh', calls)
        for kind in ('simple', 'llm', 'mcp'):
            self.assertIn('--' + kind + ' all --non-interactive', calls)
        self.assertIn('verify_metrics.py --transport all', calls)

    def test_e2e_stops_on_first_failed_stage(self):
        result, calls = self.invoke('test-e2e.sh', fail='--llm')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('--mcp', calls)
        self.assertNotIn('verify_metrics.py', calls)

    def test_mcp_runner_executes_all_three_endpoints(self):
        result, calls = self.invoke('demo.sh', '--mcp', 'all', '--non-interactive')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls.count('mcp_llm_agent.py'), 3)
        for scenario in ('no-auth', 'with-auth', 'scope-violation'):
            self.assertIn('--scenario ' + scenario, calls)
        self.assertIn('https://mcp-server-unsecured-mcp-server.apps.example.com/mcp', calls)
        self.assertIn('https://mcp-server-secured-mcp-server.apps.example.com/mcp', calls)

    def test_runner_propagates_mcp_failure(self):
        result, _ = self.invoke('demo.sh', '--mcp', '1', fail='mcp_llm_agent.py')
        self.assertEqual(result.returncode, 2)
        self.assertNotIn('Demo complete', result.stdout)

    def test_interactive_eof_does_not_erase_a_contradiction(self):
        result, _ = self.invoke('demo.sh', '--mcp', 'all', fail='--scenario no-auth', fail_code='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('CONTRADICTED', result.stderr)

    def test_setup_wrapper_runs_apply_workloads(self):
        result, calls = self.invoke('setup-all.sh')
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn('apply-workloads.sh', calls)
        self.assertNotIn('deploy.yml', calls)

    def test_setup_wrapper_propagates_apply_failure(self):
        result, calls = self.invoke('setup-all.sh', fail='apply-workloads')
        self.assertEqual(result.returncode, 2)
        self.assertIn('apply-workloads.sh', calls)

    def test_realm_wrapper_delegates_to_admin_api_script(self):
        result, calls = self.invoke('setup-realm.sh')
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn('keycloak/setup-realm.sh', calls)
        self.assertNotIn('02-keycloak-realm.yaml', calls)
        self.assertNotIn('deploy.yml', calls)
