import json
from pathlib import Path
import tempfile
import unittest

from scripts.radar_triage import read, save, triage


class RadarHistoryTests(unittest.TestCase):
    def test_review_watermark_and_decisions_across_runs(self):
        row = {"number": 7, "author": "dev", "title": "change", "labels": [],
               "updated_at": "2026-12-20", "latest_comments": [{"updated_at": "2026-12-21"}]}
        snapshot = {"upstreams": [], "self": {"issues": [], "prs": [row]}, "social": []}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.json"
            history = {}
            triage(snapshot, [], history)
            history["records"]["prs/7"]["state"] = "ignored"
            save(path, history)
            row["latest_comments"] = []
            self.assertFalse(triage(snapshot, [], read(path))["items"])
            self.assertEqual(triage(snapshot, [], read(path), show_all=True)["items"][0]["state"], "ignored")
            row["latest_comments"] = [{"updated_at": "2026-12-23"}]
            self.assertEqual(triage(snapshot, [], read(path))["items"][0]["state"], "pending")
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                read(path)
            self.assertEqual(path.read_text(), "{")
