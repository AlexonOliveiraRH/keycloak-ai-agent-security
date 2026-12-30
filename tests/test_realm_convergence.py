"""Contracts for Admin API realm setup (not KeycloakRealmImport)."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class RealmSetupScriptTests(unittest.TestCase):
    def script(self):
        return (ROOT / 'keycloak/setup-realm.sh').read_text()

    def test_uses_admin_api_not_realm_import_cr(self):
        source = self.script()
        self.assertIn('admin/realms', source)
        self.assertIn('keycloak-initial-admin', source)
        self.assertIn('deployment-agent', source)
        self.assertIn('admin-agent', source)
        self.assertIn('target-api', source)
        self.assertIn('deployments:read', source)
        self.assertIn('secrets:write', source)
        self.assertIn('target-api-mcp', source)
        self.assertIn('mcp-audience', source)
        self.assertNotIn('02-keycloak-realm.yaml', source)
        self.assertNotIn('oc apply -f', source)

    def test_wrapper_delegates_to_keycloak_script(self):
        wrapper = (ROOT / 'scripts/setup-realm.sh').read_text()
        self.assertIn('keycloak/setup-realm.sh', wrapper)
        self.assertNotIn('02-keycloak-realm.yaml', wrapper)

    def test_apply_workloads_calls_setup_realm_not_import_cr(self):
        apply = (ROOT / 'scripts/apply-workloads.sh').read_text()
        self.assertIn('keycloak/setup-realm.sh', apply)
        self.assertNotIn('02-keycloak-realm.yaml', apply)
        self.assertNotIn('02-keycloak-client-secrets.yaml', apply)


if __name__ == '__main__':
    unittest.main()
