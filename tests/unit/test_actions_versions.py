from pathlib import Path
import re
import unittest


class ActionsVersions(unittest.TestCase):
    def test_windows_and_radar_dependencies(self):
        root = Path(__file__).resolve().parents[2] / ".github/workflows"
        for name, actions in {
            "daily-radar": {"actions/checkout": "v7"},
            "ci": {"actions/checkout": "v7", "actions/setup-node": "v7", "gitleaks/gitleaks-action": "v3"},
            "release-windows": {"actions/checkout": "v7", "actions/setup-go": "v7", "actions/setup-node": "v7"},
        }.items():
            body = (root / (name + ".yml")).read_text(encoding="utf-8-sig")
            for action, expected in actions.items():
                with self.subTest(workflow=name, action=action):
                    self.assertEqual(set(re.findall(r"uses:\s*" + re.escape(action) + r"@(\S+)", body)), {expected})
            if name == "release-windows":
                self.assertIn("if: startsWith(github.ref, 'refs/tags/v')", body)
                self.assertIn('go-version: "1.27.x"', body)
                self.assertIn("tests.e2e.windows_archive $zipName --first-boot", body)
                self.assertLess(body.index("tests.e2e.windows_archive"), body.index("uses: actions/upload-artifact"))
