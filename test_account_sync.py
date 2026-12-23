# -*- coding: utf-8 -*-
"""AccountSyncManager 自动续登触发链、防风控冷却锁与四合一双轨导入的单元测试（零侵入）。"""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from core import account_sync


class TestAccountSyncAutoHeal(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="gm_test_sync_")
        self.mgr_dir = os.path.join(self.tmp.name, "GatewayManager")
        self.ws_dir = self.tmp.name
        os.makedirs(self.mgr_dir, exist_ok=True)
        self.mgr = account_sync.AccountSyncManager(
            manager_dir=self.mgr_dir,
            workspace_dir=self.ws_dir,
            default_proxy_url="http://127.0.0.1:7897",
            admin_token_getter=lambda sid: "dummy-token",
        )
        # 预置两个已建好独立 Profile 的测试账号 + 一个未建 Profile 的账号
        for em in ("a@gmail.com", "b@gmail.com", "no-profile@gmail.com"):
            self.mgr.upsert_account({
                "email": em,
                "sync_aistudio2api": True,
                "sync_gemini2api": True,
                "sync_flow2api": True,
                "sync_flowmusic2api": True,
                "auto_heal": True,
            })
        for em in ("a@gmail.com", "b@gmail.com"):
            acc = self.mgr._find(em)
            assert acc is not None
            pdir = os.path.join(self.mgr.profiles_root, acc["profile_dir"])
            os.makedirs(pdir, exist_ok=True)
            with open(os.path.join(pdir, "Local State"), "w", encoding="utf-8") as f:
                f.write("{}")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_no_trigger_when_healthy(self) -> None:
        called: list[str] = []
        with patch.object(self.mgr, "sync_account", side_effect=lambda em, is_auto_heal=False: (called.append(em) or (True, "ok"))):
            self.mgr.trigger_auto_heal_if_needed(flow2api_bad=False, flowmusic_bad=False)
            time.sleep(0.1)
        self.assertEqual(called, [])

    def test_auto_heal_serial_jitter_cooldown_and_skips_no_profile(self) -> None:
        done = threading.Event()
        calls: list[tuple[str, bool]] = []
        sleeps: list[float] = []

        def fake_sync(em: str, is_auto_heal: bool = False):
            calls.append((em, is_auto_heal))
            self.mgr._record_result(em, "ok", "mocked ok", set_cooldown=is_auto_heal)
            if len(calls) == 2:
                done.set()
            return True, "mocked ok"

        with (
            patch.object(self.mgr, "sync_account", side_effect=fake_sync),
            patch.object(account_sync.time, "sleep", side_effect=lambda s: sleeps.append(s)),
        ):
            self.mgr.trigger_auto_heal_if_needed(flow2api_bad=True, flowmusic_bad=False)
            self.assertTrue(done.wait(timeout=3.0), "自动急救线程应在超时前完成")
            # 等线程把 _healing 标志复位
            for _ in range(20):
                if not self.mgr._healing:
                    break
                time.sleep(0.02)

            # 1) 只处理已建 Profile 的 a 和 b，跳过 no-profile
            self.assertEqual(calls, [("a@gmail.com", True), ("b@gmail.com", True)])
            # 2) 多账号之间确实触发了 15~30s 错峰等待
            self.assertEqual(len(sleeps), 1)
            self.assertGreaterEqual(sleeps[0], 15.0)
            self.assertLessEqual(sleeps[0], 30.0)

            # 3) 紧接着再次触发必须被 60 分钟冷却锁拦截，绝不重复触发
            self.mgr.trigger_auto_heal_if_needed(flow2api_bad=True, flowmusic_bad=True)
            time.sleep(0.1)
            self.assertEqual(len(calls), 2)

    def test_auto_heal_never_touches_aistudio_or_gemini(self) -> None:
        touched: list[str] = []
        fake_cookies = [
            {"name": "SID", "value": "x", "domain": ".google.com", "path": "/"},
            {"name": "sb-sb-auth-token.0", "value": "y", "domain": "www.flowmusic.app", "path": "/"},
        ]
        with (
            patch.object(account_sync, "find_system_chrome", return_value="chrome.exe"),
            patch.object(self.mgr, "_is_headed_alive", return_value=(True, 9222)),
            patch.object(account_sync, "_cdp_collect_cookies", return_value=fake_cookies),
            patch.object(self.mgr, "_push_to_aistudio2api", side_effect=lambda *a, **kw: (touched.append("ai") or (True, "ai"))),
            patch.object(self.mgr, "_push_to_gemini2api", side_effect=lambda *a, **kw: (touched.append("gm") or (True, "gm"))),
            patch.object(self.mgr, "_push_to_flow2api", side_effect=lambda *a, **kw: (touched.append("f2") or (True, "f2"))),
            patch.object(self.mgr, "_push_to_flowmusic2api", side_effect=lambda *a, **kw: (touched.append("fm") or (True, "fm"))),
            patch.object(self.mgr, "_push_to_vids2api", side_effect=lambda *a, **kw: (touched.append("vids") or (True, "vids"))),
        ):
            ok, _ = self.mgr.sync_account("a@gmail.com", is_auto_heal=True)
            self.assertTrue(ok)
            self.assertEqual(touched, ["f2", "fm"])

            # 手动同步时（is_auto_heal=False）才五端一起同步
            touched.clear()
            ok2, _ = self.mgr.sync_account("a@gmail.com", is_auto_heal=False)
            self.assertTrue(ok2)
            self.assertEqual(touched, ["ai", "gm", "f2", "fm", "vids"])

    def test_targeted_auto_heal_only_syncs_bad_email_and_gateway(self) -> None:
        done = threading.Event()
        calls: list[tuple[str, bool, set[str] | None]] = []

        def fake_sync(em: str, is_auto_heal: bool = False, only_targets: set[str] | None = None):
            calls.append((em, is_auto_heal, set(only_targets) if only_targets else None))
            done.set()
            return True, "ok"

        with patch.object(self.mgr, "sync_account", side_effect=fake_sync):
            self.mgr.trigger_auto_heal_if_needed(
                flow2api_bad=True,
                flowmusic_bad=False,
                bad_emails_by_service={"flow2api": ["a@gmail.com"]},
            )
            self.assertTrue(done.wait(timeout=3.0))
        self.assertEqual(calls, [("a@gmail.com", True, {"flow2api"})])

    def test_manual_sync_failure_does_not_set_auto_heal_cooldown(self) -> None:
        fake_cookies = [{"name": "SID", "value": "x", "domain": ".google.com", "path": "/"}]
        with (
            patch.object(account_sync, "find_system_chrome", return_value="chrome.exe"),
            patch.object(self.mgr, "_is_headed_alive", return_value=(True, 9222)),
            patch.object(account_sync, "_cdp_collect_cookies", return_value=fake_cookies),
            patch.object(self.mgr, "_push_to_aistudio2api", return_value=(True, "ai ok")),
            patch.object(self.mgr, "_push_to_gemini2api", return_value=(True, "gm ok")),
            patch.object(self.mgr, "_push_to_flow2api", return_value=(True, "f2 ok")),
            patch.object(self.mgr, "_push_to_flowmusic2api", return_value=(False, "fm fail")),
        ):
            ok, _ = self.mgr.sync_account("a@gmail.com", is_auto_heal=False)
            self.assertFalse(ok)
        acc = self.mgr._find("a@gmail.com")
        assert acc is not None
        self.assertEqual(float(acc.get("cooldown_until") or 0), 0.0)
        self.assertFalse(acc.get("cooldowns"))

    def test_flowmusic_auto_heal_prefers_protocol_refresh_without_chrome(self) -> None:
        with (
            patch.object(account_sync, "find_system_chrome", return_value="chrome.exe"),
            patch.object(self.mgr, "_is_headed_alive", return_value=(False, 0)),
            patch.object(self.mgr, "_try_flowmusic_protocol_refresh", return_value=(True, "FlowMusic2API: 协议续签成功")) as mock_proto,
            patch.object(account_sync.subprocess, "Popen") as mock_popen,
        ):
            ok, msg = self.mgr.sync_account("a@gmail.com", is_auto_heal=True, only_targets={"flowmusic2api"})
            self.assertTrue(ok)
            self.assertIn("协议续签成功", msg)
            mock_proto.assert_called_once_with("a@gmail.com")
            mock_popen.assert_not_called()

    def test_per_gateway_cooldown_isolation(self) -> None:
        # 仅 flow2api 在冷却期，flowmusic2api 仍应正常触发自动续期
        self.mgr._record_result("a@gmail.com", "ok", "f2 healed", set_cooldown=True, targets=["flow2api"])
        done = threading.Event()
        calls: list[tuple[str, set[str] | None]] = []

        def fake_sync(em: str, is_auto_heal: bool = False, only_targets: set[str] | None = None):
            calls.append((em, set(only_targets) if only_targets else None))
            done.set()
            return True, "ok"

        with patch.object(self.mgr, "sync_account", side_effect=fake_sync):
            self.mgr.trigger_auto_heal_if_needed(
                flow2api_bad=True,
                flowmusic_bad=True,
                bad_emails_by_service={"flow2api": ["a@gmail.com"], "flowmusic2api": ["a@gmail.com"]},
            )
            self.assertTrue(done.wait(timeout=3.0))
        self.assertEqual(calls, [("a@gmail.com", {"flowmusic2api"})])


if __name__ == "__main__":
    unittest.main()
