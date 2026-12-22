import datetime as dt
import unittest

from scripts import daily_radar


class DailyRadarTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
