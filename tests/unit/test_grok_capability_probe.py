# -*- coding: utf-8 -*-
"""Grok 账号只读汇总、无前缀模型映射与测试后台可调用判定。"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from core import account_probe, grok_adapter, model_catalog, model_tester


def _write_db(path: Path, accounts: list[tuple], caps: list[tuple], routes: list[tuple], keys: list[tuple] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE provider_accounts (
                id INTEGER PRIMARY KEY,
                provider TEXT,
                enabled INTEGER,
                auth_status TEXT,
                cooldown_until TEXT,
                build_super_entitled INTEGER DEFAULT 0
            );
            CREATE TABLE account_quota_recovery (
                account_id INTEGER PRIMARY KEY,
                status TEXT
            );
            CREATE TABLE account_billing_snapshots (
                account_id INTEGER PRIMARY KEY,
                plan_code TEXT,
                plan_name TEXT,
                monthly_limit REAL DEFAULT 0,
                on_demand_cap REAL DEFAULT 0,
                on_demand_used REAL DEFAULT 0,
                prepaid_balance REAL DEFAULT 0
            );
            CREATE TABLE account_model_capabilities (
                account_id INTEGER,
                upstream_model TEXT
            );
            CREATE TABLE model_routes (
                id INTEGER PRIMARY KEY,
                public_id TEXT,
                provider TEXT,
                upstream_model TEXT,
                capability TEXT,
                origin TEXT,
                enabled INTEGER
            );
            CREATE TABLE model_route_accounts (
                model_route_id INTEGER,
                account_id INTEGER
            );
            CREATE TABLE client_keys (
                id INTEGER PRIMARY KEY,
                enabled INTEGER,
                provider_scope_mask INTEGER
            );
            """
        )
        conn.executemany(
            "INSERT INTO provider_accounts(id, provider, enabled, auth_status, cooldown_until, build_super_entitled) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            accounts,
        )
        conn.executemany(
            "INSERT INTO account_model_capabilities(account_id, upstream_model) VALUES (?, ?)",
            caps,
        )
        conn.executemany(
            "INSERT INTO model_routes(id, public_id, provider, upstream_model, capability, origin, enabled) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            routes,
        )
        for row in keys or [(1, 1, 2)]:
            conn.execute(
                "INSERT INTO client_keys(id, enabled, provider_scope_mask) VALUES (?, ?, ?)",
                row,
            )
        conn.commit()
    finally:
        conn.close()


class _ModelsHandler(BaseHTTPRequestHandler):
    models = [{"id": "grok-4.7"}, {"id": "grok-imagine-video-1.5"}, {"id": "grok-composer-2.5-fast"}]
    models_status = 200
    ready = True

    def log_message(self, format, *args):
        return

    def do_GET(self):
        if self.path == "/healthz":
            self._json(200, {"ok": True})
            return
        if self.path == "/readyz":
            if type(self).ready:
                self._json(200, {"ready": True})
            else:
                self._json(503, {"ready": False})
            return
        if self.path == "/v1/models":
            if self.headers.get("Authorization") != "Bearer test-grok-key":
                self._json(401, {"error": {"message": "unauthorized"}})
                return
            self._json(type(self).models_status, {"object": "list", "data": type(self).models})
            return
        self._json(404, {"error": "missing"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if self.headers.get("Authorization") != "Bearer test-grok-key":
            self._json(401, {"error": {"message": "unauthorized"}})
            return
        if self.path == "/v1/chat/completions":
            self._json(200, {"choices": [{"message": {"content": "pong"}}]})
            return
        self._json(404, {"error": "missing"})

    def _json(self, status, payload):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class GrokCapabilityProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _ModelsHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _ModelsHandler.models_status = 200
        _ModelsHandler.ready = True
        _ModelsHandler.models = [
            {"id": "grok-4.7"},
            {"id": "grok-imagine-video-1.5"},
            {"id": "grok-composer-2.5-fast"},
        ]
        self.temp = tempfile.TemporaryDirectory()
        self.ws = Path(self.temp.name)
        self.db = self.ws / "gateways" / "Grok2API" / "data" / "backend.db"
        self.env = patch.dict(
            os.environ,
            {"PRISMGATE_GROK_API_KEY": "test-grok-key", "PRISMGATE_GROK_CHANNELS": ""},
            clear=False,
        )
        self.env.start()
        os.environ.pop("PRISMGATE_GROK_CHANNELS", None)
        self.gw = patch("core.config.GATEWAYS_DIR", str(self.ws / "gateways"))
        self.gw.start()
        self.app = patch("core.config.APP_DIR", str(self.ws))
        self.app.start()

    def tearDown(self):
        self.app.stop()
        self.gw.stop()
        self.env.stop()
        self.temp.cleanup()

    def _seed_four_build(self, key_mask: int = 2) -> None:
        accounts = [
            (1, "grok_build", 1, "active", None, 0),
            (2, "grok_build", 1, "active", None, 0),
            (3, "grok_build", 1, "active", None, 0),
            (4, "grok_build", 1, "active", None, 0),
        ]
        caps = [
            (1, "grok-4.5"),
            (1, "grok-4.7"),
            (2, "grok-4.7"),
            (3, "grok-4.7"),
            (4, "grok-4.7"),
            (1, "grok-composer-2.5-fast"),
            (2, "grok-composer-2.5-fast"),
            (3, "grok-composer-2.5-fast"),
            (4, "grok-composer-2.5-fast"),
            (1, "grok-imagine-video-1.5"),
        ]
        routes = [
            (1, "Build/grok-4.5", "grok_build", "grok-4.5", "responses", "discovered", 1),
            (2, "Build/grok-4.7", "grok_build", "grok-4.7", "responses", "discovered", 1),
            (3, "Build/grok-composer-2.5-fast", "grok_build", "grok-composer-2.5-fast", "responses", "discovered", 1),
            (4, "Build/grok-imagine-video-1.5", "grok_build", "grok-imagine-video-1.5", "video", "discovered", 1),
            (5, "Console/grok-4.7", "grok_console", "grok-4.7", "responses", "catalog", 1),
            (6, "Console/grok-imagine-video-1.5", "grok_console", "grok-imagine-video-1.5", "video", "catalog", 1),
            (7, "Web/grok-chat-fast", "grok_web", "grok-chat-fast", "chat", "catalog", 1),
        ]
        _write_db(self.db, accounts, caps, routes, keys=[(1, 1, key_mask)])

    def test_readonly_summary_counts_total_enabled_healthy_and_models(self):
        self._seed_four_build()
        before = self.db.read_bytes()
        summary = grok_adapter.account_summary(str(self.ws))
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["enabled"], 4)
        self.assertEqual(summary["healthy"], 4)
        self.assertEqual(summary["by_channel"]["build"]["healthy"], 4)
        self.assertEqual(summary["by_channel"]["web"]["healthy"], 0)
        self.assertEqual(summary["model_account_counts"]["build/grok-4.7"], 4)
        self.assertEqual(summary["model_account_counts"]["build/grok-4.5"], 1)
        self.assertEqual(summary["model_account_counts"]["build/grok-imagine-video-1.5"], 1)
        self.assertEqual(summary["model_account_counts"].get("console/grok-4.7", 0), 0)
        dumped = json.dumps(summary, ensure_ascii=False)
        self.assertNotIn("@", dumped)
        self.assertEqual(self.db.read_bytes(), before)

    def test_web_only_with_build_accounts_is_not_callable(self):
        self._seed_four_build(key_mask=2)
        with patch.object(grok_adapter, "_managed_build_enabled", return_value=False):
            self.assertEqual(grok_adapter.enabled_channels(), ("web",))
            probe = grok_adapter.probe_account(self.port, str(self.ws))
        self.assertEqual(probe["state"], "warn")
        self.assertEqual(probe["total"], 4)
        self.assertEqual(probe["healthy"], 4)
        self.assertNotEqual(probe["total"], 1)
        self.assertIn("开启 Build", probe["detail"])
        self.assertEqual(grok_adapter.list_models(self.port, "test-grok-key", str(self.ws)), [])

    def test_managed_build_enables_web_and_build_without_env(self):
        self._seed_four_build(key_mask=3)
        _ModelsHandler.models = [{"id": "grok-4.7"}, {"id": "grok-imagine-video-1.5"}]
        with patch.object(grok_adapter, "_managed_build_enabled", return_value=True):
            self.assertEqual(grok_adapter.enabled_channels(), ("web", "build"))
            ids = [m["id"] for m in grok_adapter.list_models(self.port, "test-grok-key", str(self.ws))]
            probe = grok_adapter.probe_account(self.port, str(self.ws))
        self.assertEqual(ids, ["Build/grok-4.7", "Build/grok-imagine-video-1.5"])
        self.assertNotIn("Console/grok-4.7", ids)
        self.assertEqual(probe["state"], "ok")
        self.assertEqual(probe["healthy_enabled"], 4)
        self.assertIn("4/4", probe["summary"])

    def test_explicit_env_channels_are_preserved(self):
        with patch.dict(os.environ, {"PRISMGATE_GROK_CHANNELS": "console"}, clear=False), \
             patch.object(grok_adapter, "_managed_build_enabled", return_value=True):
            self.assertEqual(grok_adapter.enabled_channels(), ("console",))

    def test_unprefixed_live_models_do_not_mismatch_console(self):
        self._seed_four_build(key_mask=3)
        with patch.dict(os.environ, {"PRISMGATE_GROK_CHANNELS": "web,build,console"}, clear=False):
            ids = [m["id"] for m in grok_adapter.list_models(self.port, "test-grok-key", str(self.ws))]
            self.assertIn("Build/grok-4.7", ids)
            self.assertNotIn("Console/grok-4.7", ids)
            self.assertEqual(grok_adapter.qualify_model("grok-4.7"), "Build/grok-4.7")

    def test_zero_accounts_and_unauthorized_are_not_callable(self):
        probe = grok_adapter.probe_account(self.port, str(self.ws))
        self.assertNotEqual(probe["state"], "ok")
        self.assertEqual(probe["total"], 0)
        _ModelsHandler.models_status = 200
        self._seed_four_build(key_mask=3)
        with patch.dict(os.environ, {"PRISMGATE_GROK_CHANNELS": "build"}, clear=False):
            self.assertEqual(grok_adapter.list_models(self.port, "wrong-key", str(self.ws)), [])
            listing = model_catalog.list_service_models(
                "grok2api",
                [{"id": "grok2api", "port": self.port, "default_test_model": "Web/grok-chat-fast"}],
                lambda _sid: "wrong-key",
                force_refresh=True,
            )
        self.assertEqual(listing["models"], [])
        self.assertEqual(listing["default_model"], "")

    def test_catalog_classifies_build_text_and_video(self):
        text = model_catalog.classify_model_meta("grok2api", "Build/grok-composer-2.5-fast")
        video = model_catalog.classify_model_meta("grok2api", "Build/grok-imagine-video-1.5")
        self.assertEqual(text["category"], "text")
        self.assertEqual(video["category"], "video")

    def test_model_tester_refuses_when_web_only_and_build_models_hidden(self):
        self._seed_four_build(key_mask=2)
        services = [{"id": "grok2api", "port": self.port, "default_test_model": "Web/grok-chat-fast"}]
        with patch.object(grok_adapter, "_managed_build_enabled", return_value=False):
            hidden = model_tester.run_model_test(
                {"id": "grok2api", "model": "Build/grok-4.7", "prompt": "hi"},
                services,
                lambda _sid: "test-grok-key",
            )
        self.assertFalse(hidden["ok"])
        self.assertTrue("未启用" in hidden["error"] or "不可调用" in hidden["error"] or "开启 Build" in hidden["error"])

        _ModelsHandler.models = []
        with patch.dict(os.environ, {"PRISMGATE_GROK_CHANNELS": "build"}, clear=False):
            denied = model_tester.run_model_test(
                {"id": "grok2api", "model": "Build/grok-4.7", "prompt": "hi"},
                services,
                lambda _sid: "test-grok-key",
            )
        self.assertFalse(denied["ok"])
        self.assertIn("不可调用", denied["error"])

    def test_account_probe_uses_real_grok_counts(self):
        self._seed_four_build(key_mask=3)
        with patch.object(grok_adapter, "_managed_build_enabled", return_value=True), \
             patch.object(grok_adapter, "is_configured", return_value=True), \
             patch.object(account_probe, "_get_google_tier_map", return_value={}):
            caps = account_probe.get_gateway_tier_capabilities(str(self.ws), force_refresh=True)
        grok = caps["grok2api"]
        self.assertEqual(grok["total_account_count"], 4)
        self.assertEqual(grok["account_count"], 4)
        self.assertEqual(grok["model_account_counts"]["build/grok-4.7"], 4)
        self.assertEqual(account_probe.count_model_accounts("grok2api", "Build/grok-4.7", grok), 4)
        self.assertEqual(account_probe.count_model_accounts("grok2api", "Build/grok-4.5", grok), 1)
        self.assertEqual(account_probe.count_model_accounts("grok2api", "Web/grok-chat-fast", grok), 0)

    def test_disabled_and_reauth_accounts_are_not_healthy(self):
        accounts = [
            (1, "grok_build", 1, "active", None, 0),
            (2, "grok_build", 0, "active", None, 0),
            (3, "grok_build", 1, "reauthRequired", None, 0),
        ]
        routes = [(1, "Build/grok-4.7", "grok_build", "grok-4.7", "responses", "discovered", 1)]
        _write_db(self.db, accounts, [(1, "grok-4.7")], routes, keys=[(1, 1, 1)])
        summary = grok_adapter.account_summary(str(self.ws))
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["enabled"], 2)
        self.assertEqual(summary["healthy"], 1)
        self.assertEqual(summary["model_account_counts"]["build/grok-4.7"], 1)


if __name__ == "__main__":
    unittest.main()
