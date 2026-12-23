"""Helm/Docker parity for governance and personal analytics settings."""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
FIELDS = {
    "organizationSyncIntervalSeconds": (
        "organization_sync_interval_seconds",
        "ORGANIZATION_SYNC_INTERVAL_SECONDS",
        900,
    ),
    "analyticsEnabled": ("analytics_enabled", "ANALYTICS_ENABLED", True),
    "analyticsRetentionDays": (
        "analytics_retention_days",
        "ANALYTICS_RETENTION_DAYS",
        90,
    ),
    "analyticsBatchConcurrency": (
        "analytics_batch_concurrency",
        "ANALYTICS_BATCH_CONCURRENCY",
        5,
    ),
    "keyRotationSettleSeconds": (
        "key_rotation_settle_seconds",
        "KEY_ROTATION_SETTLE_SECONDS",
        12,
    ),
}
# Settings removed in favour of owners: and always-on organization behaviour.
REMOVED = {
    "organizationAccessDesignations": "organization_access_designations",
    "organizationGroupAdmins": "organization_group_admins",
    "organizationCleanupEnabled": "organization_cleanup_enabled",
    "hierarchicalBudgetsEnabled": "hierarchical_budgets_enabled",
    "hierarchicalBudgetsEnforced": "hierarchical_budgets_enforced",
}


def render(*args, chart=ROOT / "deploy/helm/litegate"):
    result = subprocess.run(
        ["helm", "template", "litegate", str(chart), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise AssertionError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


class FeatureConfiguration(unittest.TestCase):
    def test_unlisted_settings_are_left_to_the_backend_defaults(self):
        docs = render()
        env = next(doc["data"] for doc in docs if doc["kind"] == "ConfigMap")
        docker = yaml.safe_load(
            (ROOT / "deploy/docker-compose/config.yaml").read_text()
        )
        backend = (ROOT / "backend/app/config.py").read_text(encoding="utf-8")
        for name, variable, default in FIELDS.values():
            self.assertNotIn(name, docker)
            self.assertNotIn(variable, env)
            self.assertRegex(
                backend, rf"(?m)^    {name}: \w+ = (Field\(default=)?{default}\b"
            )

    def test_budget_windows_match_and_are_sent_only_when_set(self):
        docker = yaml.safe_load(
            (ROOT / "deploy/docker-compose/config.yaml").read_text()
        )
        self.assertEqual(docker["budgetWindows"], {})
        windows = {
            "timezone": "Europe/Berlin",
            "windows": {"weekend": {"days": "sat-sun", "budget": 10}},
        }
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.json"
            values.write_text(json.dumps({"budgetWindows": windows}))
            rendered = [render(), render("-f", str(values))]
        default, configured = (
            next(doc["data"] for doc in docs if doc["kind"] == "ConfigMap")
            for docs in rendered
        )
        self.assertNotIn("BUDGET_WINDOWS", default)
        self.assertEqual(json.loads(configured["BUDGET_WINDOWS"]), windows)

    def test_null_settings_are_left_out_instead_of_sent_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.json"
            values.write_text(json.dumps({"config": {"rootUrl": None}}))
            docs = render("-f", str(values))
        env = next(doc["data"] for doc in docs if doc["kind"] == "ConfigMap")
        self.assertNotIn("ROOT_URL", env)

    def test_explicit_mappings_and_limits_survive_helm_rendering(self):
        config = {
            "organizationSyncIntervalSeconds": 60,
            "analyticsEnabled": False,
            "analyticsRetentionDays": 366,
            "analyticsBatchConcurrency": 20,
            "keyRotationSettleSeconds": 30,
        }
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.json"
            values.write_text(json.dumps({"config": config}))
            docs = render("-f", str(values))
        env = next(doc["data"] for doc in docs if doc["kind"] == "ConfigMap")
        for name, (_, variable, _) in FIELDS.items():
            with self.subTest(field=name):
                self.assertEqual(json.loads(env[variable]), config[name])

    def test_minimum_analytics_limits_are_accepted(self):
        docs = render(
            "--set",
            "config.analyticsRetentionDays=1",
            "--set",
            "config.analyticsBatchConcurrency=1",
        )
        env = next(doc["data"] for doc in docs if doc["kind"] == "ConfigMap")
        self.assertEqual(json.loads(env["ANALYTICS_RETENTION_DAYS"]), 1)
        self.assertEqual(json.loads(env["ANALYTICS_BATCH_CONCURRENCY"]), 1)

    def test_invalid_types_and_bounds_are_rejected(self):
        invalid = [
            ("analyticsRetentionDays", 0),
            ("analyticsRetentionDays", 367),
            ("analyticsBatchConcurrency", 0),
            ("analyticsBatchConcurrency", 21),
            ("analyticsEnabled", "true"),
            ("organizationSyncIntervalSeconds", 59),
            ("organizationSyncIntervalSeconds", 86401),
            ("keyRotationSettleSeconds", -1),
            ("keyRotationSettleSeconds", 121),
        ]
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.json"
            for name, value in invalid:
                with self.subTest(field=name, value=value):
                    values.write_text(json.dumps({"config": {name: value}}))
                    result = subprocess.run(
                        [
                            "helm",
                            "template",
                            "litegate",
                            str(ROOT / "deploy/helm/litegate"),
                            "-f",
                            str(values),
                        ],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("schema", result.stderr.lower())

    def test_sso_and_admin_settings_can_be_deleted_from_the_chart_values(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = Path(directory) / "chart"
            shutil.copytree(ROOT / "deploy/helm/litegate", chart)
            values = yaml.safe_load((chart / "values.yaml").read_text())
            values["config"] = {
                name: value
                for name, value in values["config"].items()
                if not re.match(r"(oidc|generic|sso|admin[EG]|inherit|localUsers)", name)
            }
            for extra in (
                {},
                {"oidcIssuerUrl": "https://sso.example.com", "oidcClientId": "x"},
            ):
                values["config"].update(extra)
                (chart / "values.yaml").write_text(yaml.safe_dump(values))
                env = next(
                    doc["data"]
                    for doc in render(chart=chart)
                    if doc["kind"] == "ConfigMap"
                )
                self.assertNotIn(None, env.values())
                self.assertEqual(env["OIDC_REQUIRE_TEAM_MAPPING"], "false")
                self.assertEqual(env["SSO_ADMIN_GROUPS"], "")
                # Absent settings use the backend's defaults.
                self.assertNotIn("OIDC_SCOPES", env)
                self.assertNotIn("LOCAL_USERS_ENABLED", env)
                self.assertEqual(
                    env["LOCAL_USERS_DB_PATH"], "/app/backend/data/litegate.db"
                )

    def test_both_admin_group_names_reach_the_backend_which_compares_them(self):
        for arguments, current, earlier in (
            ("config.adminGroups=Admins", "", "Admins"),
            ("config.ssoAdminGroups=Admins", "Admins", None),
            ("config.adminGroups=A,config.ssoAdminGroups=B", "B", "A"),
        ):
            env = next(
                doc["data"]
                for doc in render("--set", arguments)
                if doc["kind"] == "ConfigMap"
            )
            self.assertEqual(env["SSO_ADMIN_GROUPS"], current)
            self.assertEqual(env.get("ADMIN_GROUPS"), earlier)

    def test_removed_settings_refuse_to_render(self):
        docker = yaml.safe_load(
            (ROOT / "deploy/docker-compose/config.yaml").read_text()
        )
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.json"
            for name, docker_name in REMOVED.items():
                with self.subTest(field=name):
                    self.assertNotIn(docker_name, docker)
                    values.write_text(json.dumps({"config": {name: False}}))
                    result = subprocess.run(
                        [
                            "helm",
                            "template",
                            "litegate",
                            str(ROOT / "deploy/helm/litegate"),
                            "-f",
                            str(values),
                        ],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"config.{name} was removed", result.stderr)

    def test_configuration_change_rolls_pod(self):
        def checksum(docs):
            deployment = next(doc for doc in docs if doc["kind"] == "Deployment")
            return deployment["spec"]["template"]["metadata"]["annotations"][
                "checksum/config"
            ]

        self.assertNotEqual(
            checksum(render()),
            checksum(render("--set", "config.analyticsEnabled=false")),
        )


if __name__ == "__main__":
    unittest.main()
