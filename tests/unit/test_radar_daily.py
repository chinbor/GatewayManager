from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from scripts import radar_daily as daily


class DailyTests(unittest.TestCase):
    def test_concurrent_and_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "runs.db"
            now = 1800000000
            with ThreadPoolExecutor(4) as pool:
                runs = list(pool.map(lambda _: daily.reserve(db, now), range(4)))
            self.assertEqual(sum(r["status"] == "busy" for r in runs), 3)
            first = next(r["owner"] for r in runs if "owner" in r)
            retry = daily.reserve(db, now + daily.LEASE)
            self.assertTrue(retry["recovery"])
            with self.assertRaises(ValueError):
                daily.complete(db, first, True)
            daily.complete(db, retry["owner"], True)
            self.assertEqual(daily.reserve(db, now + 3600)["status"], "done")

    def test_taipei_midnight(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "runs.db"
            midnight = daily.dt.datetime(2026, 12, 27, tzinfo=daily.TAIPEI).timestamp()
            self.assertEqual(daily.reserve(db, midnight - 1)["day"], "2026-12-26")
            self.assertEqual(daily.reserve(db, midnight)["status"], "ready")

    def test_webhook_policy(self):
        workflow = (daily.ROOT / ".github/workflows/daily-radar.yml").read_text(encoding="utf-8-sig")
        for flag in ("--retry 5", "--retry-connrefused", "--retry-max-time 180",
                     "--connect-timeout 10", "--max-time 25"):
            self.assertIn(flag, workflow)
