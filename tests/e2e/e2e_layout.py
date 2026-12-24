import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class LayoutCliTests(unittest.TestCase):
    def test_cli_upgrade_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"core").mkdir()
            shutil.copy(Path(__file__).resolve().parents[2]/"core/layout.py", root/"core")
            # 隔离测试根目录，不连接本机生产管理器。
            def cli(*args):
                return subprocess.check_output([sys.executable, "-c",
                    "from core import layout;layout._offline=lambda root:None;layout.main()", *args],
                    cwd=root, timeout=15).strip().decode("utf8", errors="replace")
            db = root/"v1-tasks.db"
            conn = sqlite3.connect(db)
            try:
                conn.execute("CREATE TABLE v1_tasks(id TEXT PRIMARY KEY)")
                conn.execute("INSERT INTO v1_tasks VALUES ('example')")
                conn.commit()
            finally:
                conn.close()
            before = db.read_bytes()
            snapshot = cli("migrate")
            target = root/"data/databases/v1-tasks.db"
            self.assertEqual(target.read_bytes(), before)
            shutil.copy(target, root/"data/backups/tasks-20260101.db")
            target.write_bytes(b"bad")
            cli("restore-db", "tasks-20260101.db")
            self.assertEqual(target.read_bytes(), before)
            cli("rollback", snapshot)
            self.assertEqual(db.read_bytes(), before)

