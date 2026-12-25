import datetime as dt
import json
import unittest
from unittest.mock import patch

from scripts import daily_radar as radar
from scripts import radar_triage as triage


class RadarTriageTests(unittest.TestCase):
    def test_pulls_independent_and_comments_joined(self):
        def fetch(path, token):
            endpoint = path.split("?")[0].split("o/r/")[1]
            return {
                "issues": [{"number": 1, "labels": [{"name": "radar/daily"}]},
                           {"number": 2, "pull_request": {}, "comments": 1}],
                "pulls": [{"number": 2}, {"number": 3}],
                "issues/comments": [{"issue_url": "r/1"}, {"issue_url": "r/3", "body": "反馈"}],
                "pulls/comments": [{"pull_request_url": "r/3", "body": "审查"}],
            }[endpoint]

        with patch.object(radar, "_gh_api_get", fetch):
            result = radar.collect_self_issues("o/r", "radar/daily", radar._utc_now())
        self.assertFalse(result["issues"] or result["errors"])
        self.assertEqual([p["number"] for p in result["prs"]], [2, 3])
        self.assertEqual([c["body_preview"] for c in result["prs"][1]["latest_comments"]], ["反馈", "审查"])

    def test_permissions_and_limits(self):
        with patch.object(radar, "_gh_api_get", side_effect=[
                [{"number": 9}] * 100, PermissionError(), [], TimeoutError()]):
            result = radar.collect_self_issues("o/r", "radar/daily", radar._utc_now(), max_pages=1)
        self.assertEqual(set(result["errors"]), {"issues", "pulls", "pulls/comments"})
        self.assertTrue(result["issues"])
        self.assertTrue(radar.collect_social_feed({"enabled": True}, radar._utc_now())["error"])

    def test_invalid_baseline_release_error(self):
        with patch.object(radar, "_gh_api_get", side_effect=[
                {"status": "diverged", "commits": []}, [], TimeoutError()]):
            up = radar.collect_upstream_repo({"repo": "a/b", "synced_sha": "123"}, radar._utc_now())
        self.assertEqual(up["mode"], "since_fallback")
        self.assertIn("releases", up["error"])
        self.assertIn("compare", up["error"])

    def test_version_evidence_avoids_repeat_release(self):
        up = {"id": "demo", "mode": "compare", "synced_sha": "abcdef0", "ahead_by": 0,
              "commits": [], "changed_files": [], "releases": [{"tag": "v0.2.4"}]}
        snapshot = {"upstreams": [up], "self": {"issues": [], "prs": []}, "social": []}
        services = [{"id": "demo", "folder": "test"}]
        with patch.object(triage, "evidence", return_value={"folder": True, "binary_version": "v0.2.4"}):
            self.assertFalse(triage.triage(snapshot, services, {})["items"])
            up["releases"].append({"tag": "v0.2.5"})
            self.assertEqual(triage.triage(snapshot, services, {})["items"][0]["details"]["releases"], ["v0.2.5"])

    def test_safe_filter(self):
        item = {"changed_files": ["README_EN.md", "frontend/public/sponner/a.png"]}
        self.assertTrue(triage.docs_only(item))
        for changes in ({"changed_files": []}, {"changed_files": ["README.md", "x.py"]},
                        {"commits": [{"high_signal": True}]}, {"truncated_commits": 2}):
            self.assertFalse(triage.docs_only({**item, **changes}))

    def test_stale_and_mismatch(self):
        now = radar._utc_now()
        board = {"generated_at": (now - dt.timedelta(hours=37)).isoformat(), "self_repo": "a/b"}
        live = {"self_repo": "a/b", "self": {"prs": [{"number": 3}]}, "upstreams": [{"id": "x", "repo": "o/x"}]}
        self.assertEqual(len(triage.board_checks(board, live, now)), 3)

    def test_large_report_remains_parseable(self):
        snap = {"generated_at": "now", "lookback_hours": 48, "social": [
            {"enabled": True, "name": "x", "items": [{"title": "字" * 80000, "url": ""}]}]}
        body = radar.render_markdown_report(snap)
        self.assertLessEqual(len(body), radar.MAX_ISSUE_BODY_CHARS)
        self.assertTrue(json.loads(body.rsplit("```json", 1)[1].split("```")[0])["json_truncated"])
