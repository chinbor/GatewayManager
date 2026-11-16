import json
import os
import tempfile
import time
import unittest

from core import account_probe, health_check_runner


class HealthSweepTests(unittest.TestCase):
    def test_sweep_runs_only_active_gateways_and_records_counts(self):
        runner = health_check_runner.HealthSweepRunner(interval_sec=0.0)
        targets = [
            {"id": "aistudio2api", "model": "gemini-2.5-flash", "prompt": "hi"},
            {"id": "flow2api", "model": "omni-1.2-flash-4s-landscape", "prompt": "hi"},
            {"id": "muse2api", "model": "muse-spark", "prompt": "hi"},
        ]
        runtime = {
            "aistudio2api": {"running": True},
            "flow2api": {"running": False},
            "muse2api": {"running": True},
        }
        seen = []

        def fake_run(payload):
            seen.append(payload["id"])
            if payload["id"] == "muse2api":
                return {"ok": False, "elapsed_sec": 0.2, "error": "upstream 500"}
            return {"ok": True, "elapsed_sec": 0.1}

        ok, _ = runner.start(fake_run, runtime, targets=targets)
        self.assertTrue(ok)
        for _ in range(50):
            st = runner.status()
            if not st["running"]:
                break
            time.sleep(0.02)

        st = runner.status()
        self.assertFalse(st["running"])
        self.assertEqual(seen, ["aistudio2api", "muse2api"])
        self.assertEqual(st["total"], 2)
        self.assertEqual(st["passed"], 1)
        self.assertEqual(st["failed"], 1)

    def test_sweep_can_be_stopped_midway(self):
        runner = health_check_runner.HealthSweepRunner(interval_sec=0.5)
        targets = [
            {"id": "aistudio2api", "model": "m1", "prompt": "hi"},
            {"id": "aistudio2api", "model": "m2", "prompt": "hi"},
        ]
        runtime = {"aistudio2api": {"running": True}}
        ok, _ = runner.start(lambda _p: {"ok": True, "elapsed_sec": 0.01}, runtime, targets=targets)
        self.assertTrue(ok)
        time.sleep(0.05)
        stop_ok, _ = runner.stop()
        self.assertTrue(stop_ok)
        for _ in range(40):
            if not runner.status()["running"]:
                break
            time.sleep(0.02)
        st = runner.status()
        self.assertFalse(st["running"])
        self.assertLessEqual(st["done"], 2)


class AccountProbeTests(unittest.TestCase):
    def test_parse_iso_ts_handles_z_and_nanoseconds(self):
        ts = account_probe.parse_iso_ts("2026-11-16T12:00:00.123456789Z")
        self.assertIsNotNone(ts)

    def test_min_cookie_days_left_picks_key_cookie(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "storage_state.json")
            future = time.time() + 10 * 86400
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"cookies": [{"name": "__Secure-1PSID", "expires": future}]}, f)
            days = account_probe.min_cookie_days_left(p)
            assert days is not None
            self.assertGreaterEqual(days, 9.8)


if __name__ == "__main__":
    unittest.main()
