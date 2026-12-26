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

    def test_daily_fallback_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "input.json"
            cli = [sys.executable, "-m", "scripts.radar_daily", "--test-dir", tmp]
            run = cli + ["--snapshot", str(snap)]
            self.assertNotEqual(subprocess.run(run, cwd=ROOT, capture_output=True).returncode, 0)
            snap.write_text(json.dumps({"self_repo": "a/b", "upstreams": [], "social": [],
                                        "self": {"issues": [], "prs": []}}), encoding="utf-8")
            def invoke():
                return json.loads(subprocess.check_output(run, cwd=ROOT, encoding="utf-8"))
            result = invoke()
            self.assertTrue(result["recovery"])
            self.assertIn("report", result)
            self.assertEqual(invoke()["status"], "busy")
            subprocess.check_output(cli + ["--finish", result["owner"]], cwd=ROOT)
            self.assertEqual(invoke()["status"], "done")

    def test_webhook_retries_503_locally(self):
        import http.server
        import shlex
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            calls = []

            def do_POST(self):
                self.calls.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(503 if len(self.calls) == 1 else 200)
                self.end_headers()

            def log_message(self, *args):
                pass

        workflow = (ROOT / ".github/workflows/daily-radar.yml").read_text(encoding="utf-8-sig")
        flags = shlex.split(workflow.split("curl ", 1)[1].split("--output", 1)[0])
        with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                subprocess.run(["curl", "--noproxy", "*", *flags, "-d", "ping",
                                f"http://127.0.0.1:{server.server_port}"], timeout=12,
                               capture_output=True, check=True)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(Handler.calls, [b"ping", b"ping"])
