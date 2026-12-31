"""Unit checks of deployed auth source, without clinical fixtures or database writes."""
import ast
import enum
import pathlib
import secrets
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "services" / "core" / "main.py").read_text()
PARSED = ast.parse(SOURCE)

def extract(name, namespace):
    definition = next(node for node in PARSED.body if getattr(node, "name", None) == name)
    exec(compile(ast.Module(body=[definition], type_ignores=[]), "<core-auth>", "exec"), namespace)
    return namespace[name]

class EngineeringRoleTests(unittest.TestCase):
    def test_no_api_token_and_no_grants(self):
        namespace = {"Enum": enum.Enum, "secrets": secrets, "Any": object}
        roles = extract("UserRole", namespace)
        self.assertEqual(roles.ENGINEERING.value, "engineering")
        effective = extract("_effective_permissions", namespace)
        self.assertEqual(effective("engineering", {"grant": ["admin", "view_patients"]}), [])
        token = extract("create_token", namespace)("ignored", "engineering", "ignored", ["admin"])
        self.assertTrue(token.startswith("engineering-session:"))
        self.assertEqual(token.count("."), 0, "must not be a JWT")
        self.assertNotEqual(token, namespace["create_token"]("ignored", "engineering", "ignored"))

    def test_all_user_mutation_paths_restrict_engineering(self):
        for name in ("create_user", "v1_admin_create_user", "v1_admin_update_user"):
            function = next(n for n in PARSED.body if getattr(n, "name", None) == name)
            body = ast.unparse(function)
            self.assertIn("UserRole.ENGINEERING", body)
            self.assertIn("Engineering does not accept permission overrides or territory assignments", body)

    def test_migration_keeps_production_role_policy(self):
        sql = (ROOT / "services/core/migrations/017_engineering_role.sql").read_text()
        self.assertIn("pg_get_expr(conbin, conrelid)", sql)
        self.assertIn("convalidated", sql)
        self.assertIn("IF NOT FOUND THEN", sql)
        self.assertIn("RETURN;", sql)
        self.assertIn("CHECK ((%s) OR role = %L)%s", sql)
        self.assertIn("ELSE ' NOT VALID' END", sql)
        self.assertNotIn("CHECK (role IN", sql)

if __name__ == "__main__":
    unittest.main()
