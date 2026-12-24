import base64
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import mcp_server
from core import asset_store, v1_gateway


class ClosedLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db_dir = self.tmp / "databases"
        self.db_dir.mkdir(parents=True)
        self.db_path = self.db_dir / "v1-tasks.db"
        self.assets_dir = self.tmp / "assets"
        v1_gateway.reset_stats()

    def tearDown(self):
        v1_gateway.reset_stats()

    def test_large_data_url_auto_offloads_to_assets_dir(self):
        raw_bytes = b"A" * 200_000  # base64 编码后 > 266,000 字符
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        task = {
            "id": "task-offload-1",
            "kind": "image",
            "service": "aistudio2api",
            "model": "gemini-3.1-flash-image",
            "media": {"images": [f"data:image/png;base64,{b64}"]},
        }
        with patch.object(v1_gateway, "_TASK_DB_PATH", str(self.db_path)):
            v1_gateway._offload_large_media(task)
        url = task["media"]["images"][0]
        self.assertTrue(url.startswith("/api/v1-gateway/assets/"))
        asset_id = url.rsplit("/", 1)[-1]
        resolved = asset_store.resolve_asset_path(self.assets_dir, self.db_path, asset_id)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved[0].read_bytes(), raw_bytes)

    def test_warm_route_metrics_from_db_does_not_override_memory(self):
        now = time.time()
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                """
                CREATE TABLE v1_tasks (
                    id TEXT PRIMARY KEY, service TEXT, model TEXT, status TEXT,
                    created_at REAL, updated_at REAL
                )
                """
            )
            conn.executemany(
                "INSERT INTO v1_tasks VALUES (?,?,?,?,?,?)",
                [
                    ("t1", "aistudio2api", "m1", "succeeded", now - 100, now - 90),
                    ("t2", "aistudio2api", "m1", "failed", now - 80, now - 75),
                    ("t3", "muse2api", "m2", "succeeded", now - 50, now - 48),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        v1_gateway.record_metric("POST /v1/images", "muse2api", "m2", False, 502, 500.0)
        loaded = v1_gateway.warm_route_metrics_from_db(str(self.db_path), days=7)
        self.assertEqual(loaded, 1)
        metrics = v1_gateway.get_route_metrics()
        self.assertEqual(metrics["aistudio2api/m1"]["total"], 2)
        self.assertEqual(metrics["aistudio2api/m1"]["success_rate"], 50.0)
        self.assertEqual(metrics["muse2api/m2"]["total"], 1)
        self.assertEqual(metrics["muse2api/m2"]["fail"], 1)

    def test_mcp_server_exposes_batch6_tools(self):
        names = {t["name"] for t in mcp_server.TOOLS}
        for required in ("get_capabilities", "route_preview", "get_analytics", "get_task", "cancel_task"):
            self.assertIn(required, names)
