import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import daily_radar as radar
from scripts.radar_triage import ROOT, read


class RadarEndToEnd(unittest.TestCase):
    def test_collect_report_decide_and_reopen(self):
        def fetch(path, token):
            if "/compare/" in path:
                return {"commits": [{"sha": "1234567", "commit": {"message": "docs"}}],
                        "files": [{"filename": "README.md"}]}
            if "/pulls?" in path:
                return [{"number": 5, "title": "依赖更新", "updated_at": "2026-12-20T00:00:00Z"}]
            if "/pulls/comments?" in path:
                return [{"pull_request_url": "o/r/5", "body": "审查"}]
            if "/issues/comments?" in path:
                raise TimeoutError()
            return []

        with patch.object(radar, "_gh_api_get", fetch):
            snapshot, board = radar.run_radar(ROOT / "config/radar-sources.json")
        self.assertIn("审查", board)
        self.assertIn("issues/comments", board)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            data = Path(tmp) / "snapshot.json"

            def run(*args):
                data.write_text(json.dumps(snapshot), encoding="utf-8")
                output = subprocess.check_output(
                    [sys.executable, "-m", "scripts.radar_triage", "--snapshot", str(data),
                     "--state", str(state), *args], cwd=ROOT, encoding="utf-8",
                    env={**os.environ, "PYTHONIOENCODING": "cp1252"})
                return json.loads(output) if output else None

            preview = run()
            self.assertFalse(state.exists())
            self.assertEqual(len(preview["filtered"]), len(snapshot["upstreams"]))
            self.assertTrue(any("issues/comments" in x for x in preview["warnings"]))
            self.assertEqual(run("--record")["items"][0]["details"]["title"], "依赖更新")
            self.assertFalse(run()["items"])
            self.assertEqual(run("--all")["items"][0]["id"], "prs/5")
            for choice in ("urgent", "verify", "deferred", "ignored", "done"):
                run("--set", "prs/5", choice)
                self.assertEqual(run("--record")["items"][0]["state"], choice)
                self.assertEqual(bool(run()["items"]), choice in ("urgent", "verify"))
            snapshot["self"]["prs"][0]["updated_at"] = "2026-12-21T00:00:00Z"
            self.assertEqual(run("--record")["items"][0]["state"], "pending")
            self.assertEqual(len(read(state)["records"]["prs/5"]["decisions"]), 5)
            self.assertNotIn("审查", state.read_text(encoding="utf-8"))
