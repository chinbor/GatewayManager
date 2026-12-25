import datetime as dt
import json
import os
import tempfile
import unittest
from unittest import mock

from scripts import daily_radar


class DailyRadarTests(unittest.TestCase):
    def test_gateway_coverage_and_pinned_grok_revision(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        def read(relative):
            with open(os.path.join(root, relative), encoding="utf-8") as handle:
                return handle.read()

        services = json.loads(read("config/services.json"))
        sources = json.loads(read("config/radar-sources.json"))["upstream_repos"]
        self.assertCountEqual([s["id"] for s in sources], [s["id"] for s in services])
        grok = next(s for s in sources if s["id"] == "grok2api")
        self.assertEqual(grok["repo"], "chenyme/grok2api")
        self.assertIn(f"$revision = '{grok['synced_sha']}'", read("gateways/Grok2API/build.ps1"))
        self.assertTrue({"backend/", "frontend/", "config.example.yaml"} <= set(grok["watch_paths"]))

    def test_high_signal_commit_detection(self):
        self.assertTrue(daily_radar._is_high_signal_commit("fix(image): resolve ogiZ0b lh3 via as29s"))
        self.assertTrue(daily_radar._is_high_signal_commit("feat: deprecate old model key"))
        self.assertFalse(daily_radar._is_high_signal_commit("chore: update README typo"))

    def test_parse_rss_and_atom_with_keywords_and_since(self):
        now = dt.datetime.now(dt.timezone.utc)
        recent = (now - dt.timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S GMT")
        old = (now - dt.timedelta(days=10)).strftime("%a, %d %b %Y %H:%M:%S GMT")
        rss = f"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>GatewayManager 非常好用</title>
            <link>https://x.com/user/status/1</link>
            <pubDate>{recent}</pubDate>
            <description>希望能支持自定义外部渠道</description>
          </item>
          <item>
            <title>不相关的推文</title>
            <link>https://x.com/user/status/2</link>
            <pubDate>{recent}</pubDate>
            <description>今天天气不错</description>
          </item>
          <item>
            <title>GatewayManager 旧消息</title>
            <link>https://x.com/user/status/3</link>
            <pubDate>{old}</pubDate>
            <description>十天前的讨论</description>
          </item>
        </channel></rss>""".encode("utf-8")

        items = daily_radar.parse_rss_items(rss, since=now - dt.timedelta(hours=24), keywords=["GatewayManager"])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "https://x.com/user/status/1")
        self.assertIn("自定义外部渠道", items[0]["summary"])

    def test_render_markdown_contains_all_sections_and_json_snapshot(self):
        snap = {
            "generated_at": "2026-12-22T08:00:00Z",
            "lookback_hours": 48,
            "self_repo": "chinbor/GatewayManager",
            "upstreams": [
                {
                    "id": "flow2api",
                    "name": "Flow2API",
                    "repo": "TheSmallHanCat/flow2api",
                    "branch": "main",
                    "synced_sha": "b9133d5",
                    "changed_files": ["src/services/flow_frontend.py", "README.md"],
                    "watched_files": ["src/services/flow_frontend.py"],
                    "commits": [
                        {
                            "sha": "a276555",
                            "title": "fix(image): resolve ogiZ0b lh3 via as29s",
                            "author": "dev",
                            "date": "2026-12-22T06:00:00Z",
                            "url": "https://github.com/TheSmallHanCat/flow2api/commit/a276555",
                            "high_signal": True,
                        }
                    ],
                    "releases": [],
                    "error": "",
                }
            ],
            "self": {"repo": "chinbor/GatewayManager", "issues": [], "prs": [], "error": ""},
            "social": [{"id": "x", "name": "X 反馈", "enabled": False, "items": [], "error": ""}],
        }
        md = daily_radar.render_markdown_report(snap)
        self.assertIn("Flow2API", md)
        self.assertIn("高信号 1", md)
        self.assertIn("b9133d5...main", md)
        self.assertIn("src/services/flow_frontend.py", md)
        self.assertIn("机器可读 JSON 快照", md)
        self.assertIn('"a276555"', md)

    def test_collect_upstream_keeps_all_compare_commits_and_base_release(self):
        now = dt.datetime(2026, 12, 22, 8, 0, tzinfo=dt.timezone.utc)
        since = now - dt.timedelta(hours=48)
        raw_commits = [
            {
                "sha": f"{i:07x}" + "0" * 33,
                "commit": {
                    "message": f"fix(core): commit #{i}" if i % 5 == 0 else f"chore: commit #{i}",
                    "author": {"name": "dev", "date": "2026-12-21T00:00:00Z"},
                },
                "html_url": f"https://github.com/o/r/commit/{i:07x}",
            }
            for i in range(45)
        ]

        def fake_gh_get(path, token=""):
            if "/compare/" in path:
                return {
                    "ahead_by": 45,
                    "commits": raw_commits,
                    "files": [{"filename": f"src/core/file_{i}.py"} for i in range(50)],
                    "base_commit": {
                        "commit": {"committer": {"date": "2026-12-10T00:00:00Z"}}
                    },
                }
            if "/releases" in path:
                # 5 天前发布的 Release（超出 48h，但晚于 base_commit 12-10）应被保留
                return [
                    {
                        "tag_name": "v2.1.0",
                        "name": "Release v2.1.0",
                        "html_url": "https://github.com/o/r/releases/tag/v2.1.0",
                        "published_at": "2026-12-17T00:00:00Z",
                    }
                ]
            return []

        with mock.patch.object(daily_radar, "_gh_api_get", side_effect=fake_gh_get):
            res = daily_radar.collect_upstream_repo(
                {"id": "demo", "name": "Demo", "repo": "o/r", "branch": "main", "synced_sha": "abc1234", "watch_paths": ["src/core/"]},
                since=since,
            )
        self.assertEqual(res["ahead_by"], 45)
        self.assertEqual(len(res["commits"]), 45)
        self.assertEqual(len(res["watched_files"]), 50)
        self.assertEqual(len(res["releases"]), 1)
        self.assertEqual(res["releases"][0]["tag"], "v2.1.0")

    def test_collect_self_issues_paginates_and_fetches_recent_comments(self):
        now = dt.datetime(2026, 12, 22, 8, 0, tzinfo=dt.timezone.utc)
        since = now - dt.timedelta(hours=48)
        page1 = [
            {
                "number": i,
                "title": f"Issue {i}",
                "html_url": f"https://github.com/o/r/issues/{i}",
                "user": {"login": "alice"},
                "labels": [],
                "comments": 2 if i == 1 else 0,
                "created_at": "2026-12-20T00:00:00Z",
                "updated_at": "2026-12-22T06:00:00Z" if i == 1 else "2026-12-01T00:00:00Z",
                "body": "desc",
            }
            for i in range(1, 101)
        ]
        page2 = [
            {
                "number": 101,
                "title": "Issue 101",
                "html_url": "https://github.com/o/r/issues/101",
                "user": {"login": "bob"},
                "labels": [],
                "comments": 0,
                "created_at": "2026-12-01T00:00:00Z",
                "updated_at": "2026-12-01T00:00:00Z",
                "body": "older",
            }
        ]

        def fake_gh_get(path, token=""):
            if "/issues?" in path and path.endswith("&page=1"):
                return page1
            if "/issues?" in path and path.endswith("&page=2"):
                return page2
            if "/issues/comments" in path:
                return [
                    {"issue_url": "o/r/issues/1", "user": {"login": "charlie"}, "created_at": "2026-12-22T07:00:00Z", "body": "复现日志：HTTP 502"}
                ]
            return []

        with mock.patch.object(daily_radar, "_gh_api_get", side_effect=fake_gh_get):
            res = daily_radar.collect_self_issues("o/r", "radar/daily", since=since)
        self.assertEqual(len(res["issues"]), 101)
        self.assertEqual(len(res["issues"][0]["latest_comments"]), 1)
        self.assertIn("HTTP 502", res["issues"][0]["latest_comments"][0]["body_preview"])

    def test_failed_fetch_is_not_reported_as_no_issues(self):
        now = dt.datetime.now(dt.timezone.utc)
        snapshot = {"generated_at": now.isoformat(), "lookback_hours": 48, "upstreams": []}
        with mock.patch.object(daily_radar, "_gh_api_get", side_effect=TimeoutError()):
            snapshot["self"] = daily_radar.collect_self_issues("o/r", "radar/daily", since=now)
        report = daily_radar.render_markdown_report(snapshot)
        self.assertIn("抓取异常", report)
        self.assertNotIn("暂无开放中的用户 Issue", report)
        entries = [{"number": 1, "labels": [{"name": "radar/daily"}]},
                   {"number": 2, "comments": 1, "updated_at": now.isoformat()}]
        with mock.patch.object(daily_radar, "_gh_api_get", side_effect=[entries, [], TimeoutError(), []]):
            snapshot["self"] = daily_radar.collect_self_issues(
                "o/r", "radar/daily", since=now - dt.timedelta(hours=1))
        self.assertEqual([i["number"] for i in snapshot["self"]["issues"]], [2])
        self.assertIn("issues/comments: TimeoutError", daily_radar.render_markdown_report(snapshot))

    def test_render_markdown_respects_github_issue_size_limit(self):
        big_commits = [
            {
                "sha": f"{i:07x}",
                "title": "fix(auth): " + ("x" * 200),
                "author": "dev",
                "date": "2026-12-22T00:00:00Z",
                "url": f"https://github.com/o/r/commit/{i:07x}",
                "high_signal": i < 10,
            }
            for i in range(250)
        ]
        snap = {
            "generated_at": "2026-12-22T08:00:00Z",
            "lookback_hours": 48,
            "self_repo": "chinbor/GatewayManager",
            "upstreams": [
                {
                    "id": f"up{k}",
                    "name": f"Up{k}",
                    "repo": f"o/r{k}",
                    "branch": "main",
                    "synced_sha": "abc1234",
                    "ahead_by": 250,
                    "commits": big_commits,
                    "changed_files": [f"src/f{i}.py" for i in range(100)],
                    "watched_files": [f"src/f{i}.py" for i in range(30)],
                    "releases": [],
                    "error": "",
                }
                for k in range(3)
            ],
            "self": {"repo": "chinbor/GatewayManager", "issues": [], "prs": [], "error": ""},
            "social": [],
        }
        md = daily_radar.render_markdown_report(snap)
        self.assertLessEqual(len(md), daily_radar.MAX_ISSUE_BODY_CHARS)
        self.assertIn("json_truncated", md)

    def test_mark_repo_synced(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = os.path.join(td, "radar-sources.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"upstream_repos": [{"id": "flow2api", "synced_sha": "a276555"}]}, f)
            old_sha, new_sha = daily_radar.mark_repo_synced(cfg_path, "flow2api", "deadbeef123456")
            self.assertEqual(old_sha, "a276555")
            self.assertEqual(new_sha, "deadbee")
            with open(cfg_path, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["upstream_repos"][0]["synced_sha"], "deadbee")
            with self.assertRaises(ValueError):
                daily_radar.mark_repo_synced(cfg_path, "flow2api", "not-a-sha")
            with self.assertRaises(KeyError):
                daily_radar.mark_repo_synced(cfg_path, "unknown", "deadbee")

    def test_daily_radar_workflow_uses_offpeak_cron(self):
        wf_path = os.path.join(os.path.dirname(__file__), "..", "..", ".github", "workflows", "daily-radar.yml")
        with open(wf_path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn('cron: "17 23 * * *"', content)


if __name__ == "__main__":
    unittest.main()
