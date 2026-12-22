# -*- coding: utf-8 -*-
"""core/account_probe.py 单元测试：时间解析、Cookie 寿命、订阅等级同步与多网关探针。"""
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core import account_probe


class AccountProbeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ws = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_parse_iso_ts_variants(self):
        self.assertIsNone(account_probe.parse_iso_ts(""))
        self.assertIsNone(account_probe.parse_iso_ts("not-a-date"))
        ts1 = account_probe.parse_iso_ts("2026-12-18T10:00:00Z")
        ts2 = account_probe.parse_iso_ts("2026-12-18 10:00:00.123456789 +0000 UTC")
        self.assertIsNotNone(ts1)
        self.assertIsNotNone(ts2)
        self.assertAlmostEqual(ts1, ts2, delta=1.0)

    def test_min_cookie_days_left(self):
        p = self.ws / "storage.json"
        now = time.time()
        p.write_text(
            json.dumps({
                "cookies": [
                    {"name": "SID", "expires": now + 10 * 86400},
                    {"name": "__Secure-1PSID", "expires": now + 5 * 86400},
                    {"name": "OTHER", "expires": now + 1 * 86400},
                ]
            }),
            encoding="utf-8",
        )
        days = account_probe.min_cookie_days_left(str(p))
        self.assertIsNotNone(days)
        # 只计算核心登录 Cookie（SID / __Secure-1PSID），忽略 OTHER
        self.assertAlmostEqual(days, 5.0, delta=0.2)

    def test_tier_mapping_and_sync_flow2api_paygate_tiers(self):
        self.assertEqual(account_probe._tier_to_flow_paygate("Ultra"), "PAYGATE_TIER_TWO")
        self.assertEqual(account_probe._tier_to_flow_paygate("Pro"), "PAYGATE_TIER_ONE")
        self.assertEqual(account_probe._tier_to_flow_paygate("Free"), "PAYGATE_TIER_NOT_PAID")

        db = self.ws / "Gateway" / "Flow2API" / "data" / "flow.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db)
        try:
            conn.execute("CREATE TABLE tokens (id INTEGER PRIMARY KEY, email TEXT, user_paygate_tier TEXT)")
            conn.execute("INSERT INTO tokens VALUES (1, 'pro@gmail.com', 'PAYGATE_TIER_NOT_PAID')")
            conn.execute("INSERT INTO tokens VALUES (2, 'free@gmail.com', 'PAYGATE_TIER_ONE')")
            conn.commit()
        finally:
            conn.close()

        changed = account_probe.sync_flow2api_paygate_tiers(
            str(self.ws),
            google_tiers={"pro@gmail.com": "Pro", "free@gmail.com": "Free"},
        )
        self.assertEqual(changed, 2)
        conn = sqlite3.connect(db)
        try:
            rows = dict(conn.execute("SELECT email, user_paygate_tier FROM tokens").fetchall())
        finally:
            conn.close()
        self.assertEqual(rows["pro@gmail.com"], "PAYGATE_TIER_ONE")
        self.assertEqual(rows["free@gmail.com"], "PAYGATE_TIER_NOT_PAID")

    def test_google_tier_map_prefers_aistudio_and_upgrades_from_flowmusic(self):
        fm_db = self.ws / "Gateway" / "FlowMusic2API" / "data" / "flowmusic2api.db"
        fm_db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(fm_db)
        try:
            conn.execute("CREATE TABLE accounts (email TEXT, subscription_tier TEXT, is_active INTEGER)")
            conn.execute("INSERT INTO accounts VALUES ('a@gmail.com', 'pro', 1)")
            conn.execute("INSERT INTO accounts VALUES ('b@gmail.com', 'free', 1)")
            conn.commit()
        finally:
            conn.close()

        def fake_get(port, path, timeout=1.8):
            if port == 2048:
                return {"accounts": [
                    {"label": "a@gmail.com", "benefit_tier": "free"},
                    {"label": "b@gmail.com", "benefit_tier": "free"},
                ]}
            if port == 8007:
                return {"accounts": [
                    {"email": "b@gmail.com", "tier": "pro"},  # 8007 兜底不应覆盖已有权威值
                    {"email": "c@gmail.com", "tier": "plus"},
                ]}
            return {}

        with patch.object(account_probe, "_http_get_json", side_effect=fake_get):
            tmap = account_probe._get_google_tier_map(str(self.ws))

        self.assertEqual(tmap["a@gmail.com"], "Pro")
        self.assertEqual(tmap["b@gmail.com"], "Free")
        self.assertEqual(tmap["c@gmail.com"], "Plus")

    def test_sync_flow2api_paygate_tiers_preserves_confirmed_high_tiers(self):
        flow_db = self.ws / "gateways" / "Flow2API" / "data" / "flow.db"
        flow_db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(flow_db)
        try:
            conn.execute("CREATE TABLE tokens (id INTEGER PRIMARY KEY, email TEXT, user_paygate_tier TEXT)")
            conn.execute("INSERT INTO tokens VALUES (1, 'ultra@gmail.com', 'PAYGATE_TIER_TWO')")
            conn.execute("INSERT INTO tokens VALUES (2, 't15@gmail.com', 'PAYGATE_TIER_TIER1P5')")
            conn.execute("INSERT INTO tokens VALUES (3, 'free@gmail.com', 'PAYGATE_TIER_ONE')")
            conn.commit()
        finally:
            conn.close()

        changed = account_probe.sync_flow2api_paygate_tiers(
            str(self.ws),
            {
                "ultra@gmail.com": "Pro",   # 不得降级已确认 Ultra
                "t15@gmail.com": "Pro",     # 不得降级已确认 TIER1P5
                "free@gmail.com": "Free",   # 允许把误标的 ONE 修正为 NOT_PAID
            },
        )
        self.assertEqual(changed, 1)
        conn = sqlite3.connect(flow_db)
        try:
            rows = dict(conn.execute("SELECT email, user_paygate_tier FROM tokens").fetchall())
        finally:
            conn.close()
        self.assertEqual(rows["ultra@gmail.com"], "PAYGATE_TIER_TWO")
        self.assertEqual(rows["t15@gmail.com"], "PAYGATE_TIER_TIER1P5")
        self.assertEqual(rows["free@gmail.com"], "PAYGATE_TIER_NOT_PAID")


if __name__ == "__main__":
    unittest.main()
