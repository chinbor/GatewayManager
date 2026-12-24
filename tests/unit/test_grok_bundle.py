import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from gateways.Grok2API import smoke


class GrokBundleTests(unittest.TestCase):
    def test_archive_requires_ui_and_excludes_local_secrets(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp, patch.object(smoke, "smoke") as launch:
            archive = Path(tmp) / "test.zip"
            with zipfile.ZipFile(archive, "w") as out:
                out.write(root / "config/services.json", "config/services.json")
                out.writestr("PrismGate.exe", b"stub")
                for name in ("grok2api.exe", "启动网关.ps1", "停止网关.ps1", "LICENSE",
                             "frontend/dist/index.html"):
                    out.writestr("gateways/Grok2API/" + name, b"stub")
            with self.assertRaisesRegex(ValueError, "runtime-config"):
                smoke.verify_archive(archive)
            with zipfile.ZipFile(archive, "a") as out:
                out.writestr("gateways/Grok2API/frontend/dist/runtime-config.js", b"stub")
            smoke.verify_archive(archive)
            launch.assert_called_once()
            with zipfile.ZipFile(archive, "a") as out:
                out.writestr("gateways/Grok2API/data/config.yaml", b"stub")
            with self.assertRaisesRegex(ValueError, "unexpected"):
                smoke.verify_archive(archive)

    def test_release_checks_zip_before_upload(self):
        workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/release-windows.yml").read_text(
            encoding="utf-8")
        stages = ["Grok2API/build.ps1", "Grok2API/package.ps1", "Compress-Archive",
                  "tests.integration.grok_package_check", "actions/upload-artifact"]
        positions = [workflow.index(stage) for stage in stages]
        self.assertEqual(positions, sorted(positions))
