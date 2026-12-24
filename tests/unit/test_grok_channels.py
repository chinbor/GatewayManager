# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from core import grok_channels


class GrokChannelTests(unittest.TestCase):
    def test_enable_build_writes_channels_without_dropping_web(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = os.path.join(tmp, "settings.json")
            with open(settings, "w", encoding="utf-8") as handle:
                json.dump({"watchdog_enabled": True}, handle)
            with patch.object(grok_channels, "_settings_path", return_value=settings), \
                 patch.dict(os.environ, {"PRISMGATE_GROK_CHANNELS": ""}, clear=False):
                os.environ.pop("PRISMGATE_GROK_CHANNELS", None)
                self.assertFalse(grok_channels.managed_build_enabled())
                result = grok_channels.enable_build()
                self.assertTrue(result["ok"])
                self.assertTrue(result["build_enabled"])
                self.assertEqual(result["channels"], ["Web", "Build"])
                with open(settings, encoding="utf-8") as handle:
                    saved = json.loads(handle.read())
                self.assertEqual(saved["grok_channels"], ["web", "build"])
                self.assertTrue(saved["watchdog_enabled"])
                self.assertTrue(grok_channels.managed_build_enabled())
