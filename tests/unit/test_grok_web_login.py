# -*- coding: utf-8 -*-
from __future__ import annotations

import unittest
import unittest.mock

from core.grok_accounts import _group_accounts
from core.grok_web_login import GrokWebLogin, extract_sso_token


class GrokWebLoginTests(unittest.TestCase):
    def test_extract_prefers_grok_sso_and_ignores_foreign_cookies(self):
        token = extract_sso_token([
            {"name": "sso", "value": "foreign", "domain": ".example.com"},
            {"name": "sso-rw", "value": "rw-token", "domain": ".grok.com"},
            {"name": "sso", "value": "web-token", "domain": ".grok.com"},
            {"name": "cf_clearance", "value": "clear", "domain": ".grok.com"},
        ])
        self.assertEqual(token, "web-token")

    def test_extract_falls_back_to_sso_rw(self):
        token = extract_sso_token([
            {"name": "sso-rw", "value": "only-rw", "domain": "accounts.x.ai"},
        ])
        self.assertEqual(token, "only-rw")

    def test_extract_empty_when_missing(self):
        self.assertEqual(extract_sso_token([]), "")
        self.assertEqual(extract_sso_token(None), "")

    def test_group_linked_web_and_build_as_one_account(self):
        grouped = _group_accounts([
            {"id": "11", "label": "alice@example.com", "provider": "web", "status": "ok", "enabled": True, "quota": "1", "needs_reauth": False, "linked_ids": ["22"], "linked_providers": ["build"], "has_profile": True},
            {"id": "22", "label": "alice@example.com", "provider": "build", "status": "ok", "enabled": True, "quota": "2", "needs_reauth": False, "linked_ids": ["11"], "linked_providers": ["web"]},
            {"id": "33", "label": "carol@example.com", "provider": "console", "status": "ok", "enabled": True, "quota": "3", "needs_reauth": False},
        ])
        self.assertEqual(len(grouped), 1)
        self.assertEqual(grouped[0]["web_id"], "11")
        self.assertEqual(grouped[0]["build_id"], "22")
        self.assertTrue(grouped[0]["web_ready"])
        self.assertTrue(grouped[0]["build_ready"])

    def test_dead_launcher_keeps_session_when_profile_browser_still_open(self):
        login = GrokWebLogin()
        session = {"proc": type("P", (), {"poll": staticmethod(lambda: 0)})(), "profile": "C:/tmp/grok-profile", "port": 9222}
        with unittest.mock.patch("core.grok_web_login.find_profile_browser", return_value=(True, 9333)):
            self.assertTrue(login._browser_alive(session))
            self.assertEqual(session["port"], 9333)
        with unittest.mock.patch("core.grok_web_login.find_profile_browser", return_value=(False, 0)):
            self.assertFalse(login._browser_alive(session))

    def test_login_in_progress_tracks_open_sessions(self):
        login = GrokWebLogin()
        self.assertFalse(login.login_in_progress())
        login._sessions["demo"] = {
            "session_id": "demo",
            "proc": type("P", (), {"poll": staticmethod(lambda: None)})(),
            "profile": "C:/tmp/grok-profile",
            "port": 9222,
            "started_at": __import__("time").time(),
        }
        self.assertTrue(login.login_in_progress())

    def test_cleanup_renames_bound_pending_profile_and_removes_orphans(self):
        import os
        import tempfile

        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        old = os.environ.get("PRISMGATE_GROK_PROFILES")
        os.environ["PRISMGATE_GROK_PROFILES"] = root.name
        self.addCleanup(lambda: os.environ.__setitem__("PRISMGATE_GROK_PROFILES", old) if old is not None else os.environ.pop("PRISMGATE_GROK_PROFILES", None))
        pending = "pending-" + ("b" * 32)
        os.makedirs(os.path.join(root.name, pending))
        os.makedirs(os.path.join(root.name, "pending-" + ("c" * 32)))
        os.makedirs(os.path.join(root.name, "acc-9"))
        os.makedirs(os.path.join(root.name, "036d07586b5c4148b275896752a9fd24"))
        login = GrokWebLogin()
        login._write_index("10", pending)
        result = login.cleanup_stale_profiles(["10"])
        self.assertTrue(result.get("ok"), result)
        self.assertTrue(os.path.isdir(os.path.join(root.name, "acc-10")))
        self.assertFalse(os.path.isdir(os.path.join(root.name, pending)))
        self.assertFalse(os.path.isdir(os.path.join(root.name, "pending-" + ("c" * 32))))
        self.assertFalse(os.path.isdir(os.path.join(root.name, "acc-9")))
        self.assertFalse(os.path.isdir(os.path.join(root.name, "036d07586b5c4148b275896752a9fd24")))
        self.assertEqual(login._read_index().get("10"), "acc-10")

    def test_pending_session_is_reused_for_new_account_login(self):
        login = GrokWebLogin()
        login._sessions["demo"] = {
            "session_id": "demo",
            "proc": type("P", (), {"poll": staticmethod(lambda: None)})(),
            "profile": "C:/tmp/grok-profile",
            "profile_name": "pending-" + ("a" * 32),
            "account_id": "",
            "port": 9222,
            "started_at": __import__("time").time(),
        }
        found = login._pending_session()
        self.assertIsNotNone(found)
        self.assertEqual(found["session_id"], "demo")
