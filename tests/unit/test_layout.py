from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import layout


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(layout, "_offline"))
        (self.root / "settings.json").write_text("original")
        (self.root / "profiles").mkdir()
        (self.root / "profiles/item").write_text("profile")

    def test_upgrade_repeat_restore_rollback(self):
        backup = layout.prepare(self.root)
        self.assertIsNone(layout.prepare(self.root))
        settings = self.root / "data/settings.json"
        settings.write_text("changed")
        layout.restore(self.root, backup.name)
        self.assertEqual(settings.read_text(), "original")
        layout.restore(self.root, backup.name, legacy=True)
        self.assertEqual((self.root / "profiles/item").read_text(), "profile")
        self.assertFalse(settings.exists())

    def test_detects_corrupt_snapshot(self):
        backup = layout.prepare(self.root)
        (backup / "settings.json").write_text("corrupt")
        with self.assertRaises(ValueError):
            layout.restore(self.root, backup.name)
        self.assertEqual((self.root / "data/settings.json").read_text(), "original")

    def test_conflict_preserves_both(self):
        (self.root / "data").mkdir()
        (self.root / "data/settings.json").write_text("new")
        with self.assertRaises(FileExistsError):
            layout.prepare(self.root)
        self.assertEqual((self.root / "settings.json").read_text(), "original")

    def test_failed_rename_reverts_partial_migration(self):
        rename = Path.rename
        def fail(src, dst):
            if src.name == "profiles":
                raise PermissionError
            return rename(src, dst)
        with patch.object(Path, "rename", fail), self.assertRaises(PermissionError):
            layout.prepare(self.root)
        self.assertEqual((self.root / "settings.json").read_text(), "original")

    def test_windows_long_profile_path(self):
        relative = Path("profiles") / ("extension" * 10) / ("font" * 24) / ("name" * 15)
        target = layout._extended(self.root / relative)
        target.parent.mkdir(parents=True)
        target.write_bytes(b"fixture")
        try:
            snap = layout.prepare(self.root)
            self.assertEqual(layout._extended(snap / relative).read_bytes(), b"fixture")
            layout.restore(self.root, snap.name)
        finally:
            import shutil
            for folder in ("profiles", "data"):
                path = layout._extended(self.root / folder)
                if path.exists():
                    shutil.rmtree(path)
