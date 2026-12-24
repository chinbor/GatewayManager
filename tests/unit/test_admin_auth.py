# -*- coding: utf-8 -*-
"""core/admin_auth.py 单元测试：.env/TOML/SQLite 凭据同步与本机免密代理状态。"""
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core import admin_auth


class AdminAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ws = Path(self.temp.name)
        # 搭建 5 个网关最小目录骨架
        for folder in ("AIStudio2API", "Gemini2API", "FlowMusic2API", "Flow2API", "muse2api"):
            (self.ws / "Gateway" / folder).mkdir(parents=True, exist_ok=True)

        # FlowMusic2API SQLite
        fm_db = self.ws / "Gateway" / "FlowMusic2API" / "data" / "flowmusic2api.db"
        fm_db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(fm_db)
        try:
            conn.execute("CREATE TABLE admin_config (username TEXT, password_hash TEXT, updated_at TEXT)")
            conn.execute("INSERT INTO admin_config VALUES ('old_fm', 'hash1', '')")
            conn.commit()
        finally:
            conn.close()

        # Flow2API SQLite + setting.toml
        f2_db = self.ws / "Gateway" / "Flow2API" / "data" / "flow.db"
        f2_db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(f2_db)
        try:
            conn.execute("CREATE TABLE admin_config (username TEXT, password TEXT, updated_at TEXT)")
            conn.execute("INSERT INTO admin_config VALUES ('old_f2', 'old_pwd', '')")
            conn.commit()
        finally:
            conn.close()

        f2_toml = self.ws / "Gateway" / "Flow2API" / "config" / "setting.toml"
        f2_toml.parent.mkdir(parents=True, exist_ok=True)
        f2_toml.write_text(
            '[global]\napi_key = "k"\n\n[admin]\nusername = "old_f2"\npassword = "old_pwd"\n',
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_env_helpers_preserve_comments_and_quotes(self):
        env_path = str(self.ws / "sample.env")
        Path(env_path).write_text('# comment\nA="hello"\nB=1\n', encoding="utf-8")
        parsed = admin_auth._read_env_map(env_path)
        self.assertEqual(parsed, {"A": "hello", "B": "1"})

        changed = admin_auth._upsert_env_file(env_path, {"B": "2", "C": "3"})
        self.assertTrue(changed)
        text = Path(env_path).read_text(encoding="utf-8")
        self.assertIn("# comment", text)
        self.assertIn("B=2", text)
        self.assertIn("C=3", text)
        # 幂等：再次写入相同值不触发修改
        self.assertFalse(admin_auth._upsert_env_file(env_path, {"B": "2", "C": "3"}))

    def test_mask_secret(self):
        self.assertEqual(admin_auth._mask_secret(""), "")
        self.assertEqual(admin_auth._mask_secret("123456"), "******")
        self.assertEqual(admin_auth._mask_secret("sk-1234567890abcd"), "sk-1****abcd")

    def test_update_flow2api_toml_only_modifies_admin_section(self):
        toml_path = str(self.ws / "Gateway" / "Flow2API" / "config" / "setting.toml")
        changed = admin_auth._update_flow2api_toml(toml_path, "new_admin", "new_pass")
        self.assertTrue(changed)
        content = Path(toml_path).read_text(encoding="utf-8")
        self.assertIn('api_key = "k"', content)
        self.assertIn('username = "new_admin"', content)
        self.assertIn('password = "new_pass"', content)
        self.assertFalse(admin_auth._update_flow2api_toml(toml_path, "new_admin", "new_pass"))

    def test_apply_and_read_admin_auth_settings(self):
        settings: dict = {}
        restarted: list[str] = []
        proxy = MagicMock()

        ok, msg, ids = admin_auth.apply_admin_auth_settings(
            str(self.ws),
            settings,
            {
                "username": "root_admin",
                "password": "",  # 不改密码以避免强依赖 bcrypt
                "local_no_auth": False,
                "auto_login_enabled": True,
                "muse_key": "muse-secret-key-9999",
            },
            restart_fn=lambda sid: (restarted.append(sid) or True, "ok"),
            proxy_manager=proxy,
        )
        self.assertTrue(ok, msg)
        self.assertIn("aistudio2api", ids)
        self.assertIn("gemini2api", ids)
        self.assertIn("flow2api", ids)
        self.assertIn("muse2api", ids)
        proxy.invalidate_all.assert_called_once()

        state = admin_auth.get_admin_auth_state(str(self.ws), settings)
        self.assertEqual(state["unified_username"], "root_admin")
        self.assertFalse(state["local_no_auth"])
        self.assertTrue(state["muse_has_key"])
        self.assertEqual(state["muse_key_masked"], "muse****9999")
        by_id = {g["id"]: g for g in state["gateways"]}
        self.assertTrue(by_id["aistudio2api"]["auth_enabled"])
        self.assertEqual(by_id["flow2api"]["username"], "root_admin")
        self.assertEqual(by_id["flowmusic2api"]["username"], "root_admin")

    @unittest.skipIf(admin_auth.bcrypt is None, "需要 bcrypt")
    def test_grok_custom_password_requires_proof_and_preserves_other_accounts(self):
        data = self.ws / "Gateway/Grok2API/data"
        data.mkdir(parents=True)
        db = sqlite3.connect(data / "backend.db")
        try:
            db.executescript("""
                CREATE TABLE admins(id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT, updated_at TEXT);
                CREATE TABLE admin_sessions(admin_id INTEGER);
                INSERT INTO admin_sessions VALUES (1);
                CREATE TABLE accounts(id INTEGER);
                INSERT INTO accounts VALUES (42);
            """)
            hashed = admin_auth.bcrypt.hashpw(b"custom-local", admin_auth.bcrypt.gensalt(4)).decode()
            db.execute("INSERT INTO admins VALUES(1, 'admin', ?, '')", (hashed,))
            db.commit()
            cfg = {"username": "shared", "password": "unified-local"}
            with self.assertRaises(ValueError):
                admin_auth.sync_grok_admin(str(self.ws), cfg)
            self.assertEqual(db.execute("SELECT count(*) FROM admin_sessions").fetchone()[0], 1)
            self.assertTrue(admin_auth.sync_grok_admin(str(self.ws), cfg, current="custom-local"))
            self.assertTrue(admin_auth.grok_admin_state(str(self.ws), cfg)["synced"])
            self.assertEqual(db.execute("SELECT count(*) FROM admin_sessions").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT id FROM accounts").fetchone()[0], 42)
            self.assertTrue(admin_auth.sync_grok_admin(str(self.ws), dict(cfg, password="new-password"), previous=cfg["password"]))
        finally:
            db.close()

    def test_admin_proxy_effective_url(self):
        settings = {"admin_auth": {"auto_login_enabled": True}}
        mgr = admin_auth.AdminProxyManager(str(self.ws), lambda: settings)
        # 未启动代理服务时退回默认地址
        self.assertEqual(
            mgr.get_effective_admin_url("flow2api", "http://127.0.0.1:8009/manage"),
            "http://127.0.0.1:8009/manage",
        )
        # 模拟服务已挂载
        mgr._servers["flow2api"] = MagicMock()
        self.assertEqual(
            mgr.get_effective_admin_url("flow2api", "http://127.0.0.1:8009/manage"),
            "http://127.0.0.1:18991/manage",
        )
        settings["admin_auth"]["auto_login_enabled"] = False
        self.assertEqual(
            mgr.get_effective_admin_url("flow2api", "http://127.0.0.1:8009/manage"),
            "http://127.0.0.1:8009/manage",
        )


if __name__ == "__main__":
    unittest.main()
