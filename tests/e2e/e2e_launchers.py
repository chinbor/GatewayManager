"""在临时工程里执行两个 Windows 启动器，不触碰真实启动项或管理器。"""
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import venv
from pathlib import Path


@unittest.skipUnless(sys.platform == "win32", "仅 Windows 支持这些启动器")
class WindowsLauncherTests(unittest.TestCase):
    def test_launch_from_unrelated_directory(self):
        scripts = Path(__file__).resolve().parents[2] / "scripts"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp).resolve() / "本地 PrismGate"
            (root / "scripts").mkdir(parents=True)
            venv.EnvBuilder(with_pip=False).create(root / ".venv")
            (root / "app.py").write_text(
                "import sys, pathlib\n"
                "pathlib.Path('cwd.txt').write_text(sys.prefix, encoding='utf8')\n",
                encoding="utf8",
            )
            for ext, command in [
                ("ps1", ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]),
                ("vbs", ["cscript.exe", "//nologo"]),
            ]:
                with self.subTest(ext=ext):
                    launcher = shutil.copy(scripts / f"启动管理器.{ext}", root / "scripts")
                    subprocess.run([*command, launcher], cwd=tmp, check=True, timeout=20)
                    marker = root / "cwd.txt"
                    for _ in range(100):
                        if marker.exists() and marker.stat().st_size:
                            break
                        time.sleep(0.1)
                    self.assertEqual(
                        Path(marker.read_text(encoding="utf8")).resolve(),
                        (root / ".venv").resolve(),
                    )
                    marker.unlink()
                    time.sleep(0.3)
