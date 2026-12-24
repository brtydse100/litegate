"""Check public login appearance values reach the Helm ConfigMap."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class LoginCustomizationHelmTests(unittest.TestCase):
    def test_login_values_are_rendered_as_environment_strings(self):
        for config, expected in (
            # Left out: the backend's blank defaults apply.
            ({}, {"LOGIN_TEXT": None, "MY_KEY_TEXT": None, "LOGO_URL": None}),
            (
                {
                    "loginText": 'Welcome "Example"\nUse <b>work</b> account',
                    "myKeyText": 'Keep "Example" keys safe\n<b>Contact support</b>',
                    "logoUrl": "https://images.example.com/logo.svg",
                },
                {
                    "LOGIN_TEXT": 'Welcome "Example"\nUse <b>work</b> account',
                    "MY_KEY_TEXT": 'Keep "Example" keys safe\n<b>Contact support</b>',
                    "LOGO_URL": "https://images.example.com/logo.svg",
                },
            ),
        ):
            with (
                self.subTest(config=config),
                tempfile.TemporaryDirectory() as directory,
            ):
                values = Path(directory) / "values.json"
                values.write_text(json.dumps({"config": config}), encoding="utf-8")
                result = subprocess.run(
                    [
                        "helm",
                        "template",
                        "login-customization",
                        str(ROOT / "deploy/helm/litegate"),
                        "-f",
                        str(values),
                    ],
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                for key, value in expected.items():
                    if value is None:
                        self.assertNotIn(f"  {key}:", result.stdout)
                        continue
                    self.assertIn(
                        f"  {key}: {json.dumps(value)}", result.stdout.splitlines()
                    )


if __name__ == "__main__":
    unittest.main()
