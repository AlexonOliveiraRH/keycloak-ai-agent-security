"""Local contract tests and controlled external-service fixtures."""
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]


class DeploymentArtifactTests(unittest.TestCase):
    def test_manifests_run_image_source_without_configmap_overlay(self):
        for path in ('manifests/03-target-api.yaml', 'manifests/05-mcp-server.yaml'):
            documents = list(yaml.safe_load_all((ROOT / path).read_text()))
            self.assertNotIn('ConfigMap', [d['kind'] for d in documents if d])
            for doc in documents:
                if not doc or doc.get('kind') != 'Deployment':
                    continue
                spec = doc['spec']['template']['spec']
                self.assertNotIn('volumes', spec)
                container = spec['containers'][0]
                self.assertNotIn('volumeMounts', container)
                anns = doc['spec']['template']['metadata'].get('annotations', {})
                self.assertNotIn('checksum/app-code', anns)
                self.assertIn('instrumentation.opentelemetry.io/inject-python', anns)

    def test_mcp_manifests_propagate_configuration(self):
        documents = list(yaml.safe_load_all((ROOT / 'manifests/05-mcp-server.yaml').read_text()))
        checked = 0
        for doc in documents:
            if not doc or doc.get('kind') != 'Deployment':
                continue
            checked += 1
            env = {v['name']: v.get('value') for v in doc['spec']['template']['spec']['containers'][0]['env']}
            self.assertEqual(env['MCP_AUDIENCE'], 'target-api-mcp')
            self.assertIn('MCP_RESOURCE_URL', env)
            self.assertIn('MCP_AUTHORIZATION_SERVER', env)
            self.assertIn('MCP_ALLOWED_ORIGINS', env)
            self.assertEqual(env.get('PYTHONUNBUFFERED'), '1')
            self.assertIn('mcp-server-secured-mcp-server', env['MCP_RESOURCE_URL'])
            self.assertIn('/mcp', env['MCP_RESOURCE_URL'])
            self.assertTrue(doc['metadata']['namespace'] == 'mcp-server')
        self.assertEqual(checked, 2)

    def test_target_api_manifests_are_rest_only(self):
        documents = list(yaml.safe_load_all((ROOT / 'manifests/03-target-api.yaml').read_text()))
        for doc in documents:
            if not doc or doc.get('kind') != 'Deployment':
                continue
            env = {v['name']: v.get('value') for v in doc['spec']['template']['spec']['containers'][0]['env']}
            self.assertNotIn('MCP_AUDIENCE', env)
            self.assertNotIn('MCP_RESOURCE_URL', env)

    def test_mcp_routes_target_mcp_services(self):
        documents = list(yaml.safe_load_all((ROOT / 'manifests/05-mcp-server.yaml').read_text()))
        routes = [d for d in documents if d and d.get('kind') == 'Route']
        self.assertEqual({r['metadata']['name'] for r in routes},
                         {'mcp-server-unsecured', 'mcp-server-secured'})
        for route in routes:
            self.assertEqual(route['metadata']['namespace'], 'mcp-server')
            self.assertEqual(route['spec']['to']['name'], route['metadata']['name'])
            self.assertEqual(route['spec']['port']['targetPort'], 8000)

    def test_apply_workloads_is_the_cluster_entry_point(self):
        setup = (ROOT / 'scripts/setup-all.sh').read_text()
        self.assertIn('apply-workloads.sh', setup)
        self.assertNotIn('ansible/deploy.yml', setup)
        apply = (ROOT / 'scripts/apply-workloads.sh').read_text()
        self.assertIn('02-keycloak.yaml', apply)
        self.assertIn('keycloak/setup-realm.sh', apply)
        self.assertNotIn('02-keycloak-realm.yaml', apply)
        self.assertIn('03-target-api.yaml', apply)
        self.assertIn('05-mcp-server.yaml', apply)
        self.assertIn('MCP_SERVER_IMAGE', apply)
        self.assertIn('09-demo-ui.yaml', apply)
        self.assertIn('07-tempo.yaml', apply)
        self.assertIn('08-prometheus.yaml', apply)
        self.assertIn('DEMO_UI_IMAGE', apply)
        self.assertIn('04-llm-server.yaml', apply)
        self.assertIn('06-monitoring.yaml', apply)
        self.assertIn('Namespace ${ns} already exists', apply)
        self.assertIn('lab-objects.yml', apply)
        self.assertNotIn('render-target-api.py', apply)
