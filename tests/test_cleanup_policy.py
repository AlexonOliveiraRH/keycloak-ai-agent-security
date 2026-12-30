"""Local contract tests and controlled external-service fixtures."""
from pathlib import Path
import unittest
import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
OWNER = 'agent-security-demo'


class CleanupPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tasks = yaml.safe_load((ROOT / 'ansible/cleanup.yml').read_text())[0]['tasks']
        self.env = Environment(undefined=StrictUndefined)
        self.env.filters['from_yaml'] = yaml.safe_load

    def permits(self, name, **values):
        task = next(t for t in self.tasks if t['name'] == name)
        clauses = task.get('when', [])
        if isinstance(clauses, str):
            clauses = [clauses]
        return all(self.env.compile_expression(c)(lab_owner_label=OWNER, **values) for c in clauses)

    def test_helm_release_requires_every_revision_owned(self):
        name = 'Uninstall the MCP Server Helm release, if this lab installed it'
        for owned, total, allowed in [(0, 0, False), (0, 1, False), (1, 2, False), (2, 2, True)]:
            with self.subTest(owned=owned, total=total):
                self.assertEqual(self.permits(name, mcp_release_ours={'resources': [{}] * owned},
                    mcp_release_any={'resources': [{}] * total}), allowed)

    def test_shared_config_with_additional_settings_is_preserved(self):
        name = 'Remove only the shared objects this lab created'
        for owner, config, allowed in [('', {'enableUserWorkload': True}, False),
                (OWNER, {'enableUserWorkload': True}, True),
                (OWNER, {'enableUserWorkload': True, 'prometheusK8s': {'retention': '7d'}}, False)]:
            item = {'item': {'kind': 'ConfigMap'}, 'resources': [{'metadata': {'labels':
                {'app.kubernetes.io/created-by': owner}}, 'data': {'config.yaml': yaml.safe_dump(config)}}]}
            self.assertEqual(self.permits(name, item=item), allowed)

    def test_namespace_requires_ownership_complete_inspection_and_no_foreign_objects(self):
        name = 'Remove only the namespaces the lab created'
        for owner, foreign, unreadable, allowed in [('', [], [], False),
                (OWNER, ['agent-demo'], [], False), (OWNER, [], ['agent-demo'], False),
                (OWNER, [], [], True)]:
            item = {'item': 'agent-demo', 'resources': [{'metadata': {'labels':
                {'app.kubernetes.io/created-by': owner}}}]}
            self.assertEqual(self.permits(name, item=item, ns_with_foreign=foreign,
                                          ns_uninspectable=unreadable), allowed)


class ProvisioningPolicyTests(unittest.TestCase):
    def apply_script(self):
        return (ROOT / 'scripts/apply-workloads.sh').read_text()

    def test_namespaces_are_created_only_when_absent(self):
        source = self.apply_script()
        self.assertIn('already exists; leaving it unmodified', source)
        self.assertIn('kind: Namespace', source)

    def test_apply_refuses_foreign_objects(self):
        source = self.apply_script()
        self.assertIn('lab-objects.yml', source)
        self.assertIn('app.kubernetes.io/created-by', source)
        self.assertIn('were not created by this lab', source)

    def test_monitoring_merge_preserves_existing_settings(self):
        import importlib.util
        path = ROOT / 'scripts/merge_user_workload_monitoring.py'
        spec = importlib.util.spec_from_file_location('merge_cmo', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for config in ['', '{}', '{prometheusK8s: {retention: 15d}}',
                       'enableUserWorkload: false\nalertmanagerMain:\n  nodeSelector:\n    role: monitoring']:
            with self.subTest(config=config):
                expected = yaml.safe_load(config) or {}
                expected['enableUserWorkload'] = True
                self.assertEqual(yaml.safe_load(module.merge_enable_user_workload(config)), expected)

    def test_monitoring_merge_rejects_non_mapping(self):
        import importlib.util
        path = ROOT / 'scripts/merge_user_workload_monitoring.py'
        spec = importlib.util.spec_from_file_location('merge_cmo', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with self.assertRaises(ValueError):
            module.merge_enable_user_workload('- a\n- b')
