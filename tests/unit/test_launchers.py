import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import app


class StartupTests(unittest.TestCase):
    def test_source_shortcut_uses_script_in_repo(self):
        with patch.object(app, "_set_autostart_lnk") as save, patch.object(sys, "frozen", False, create=True):
            app.set_service_autostart("gateway_manager", True)
        _, target, args, cwd, enabled = save.call_args.args
        script = Path(cwd) / "scripts" / "启动管理器.vbs"
        self.assertTrue(script.is_file())
        self.assertTrue(target.endswith("wscript.exe"))
        self.assertEqual(args, f'"{script}"')
        self.assertTrue(enabled)

    def test_portable_build_does_not_require_source_tree(self):
        with patch.object(app, "_set_autostart_lnk") as save, patch.object(sys, "frozen", True, create=True):
            app.set_service_autostart("gateway_manager", True)
        self.assertEqual(save.call_args.args[1:3], (sys.executable, "--no-window"))
