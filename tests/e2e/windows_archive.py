"""Verify the actual Windows workflow archive before uploading it."""
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import zipfile


def verify(path):
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise ValueError("Windows ZIP CRC failure")
        names = {i.filename.replace("\\", "/").lower(): i for i in archive.infolist()}
        for name in ("PrismGate.exe", "runtime/python/python.exe",
                     "gateways/AIStudio2API/aistudio2api.exe", "gateways/Gemini2API/gemini-web2api.exe",
                     "gateways/FlowMusic2API/flowmusic2api.exe", "gateways/Grok2API/grok2api.exe"):
            with archive.open(names[name.lower()]) as stream:
                if stream.read(2) != b"MZ":
                    raise ValueError(f"Invalid executable: {name}")
        for name in names:
            if name.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", "/.env", ".key")):
                raise ValueError("Unexpected runtime data in Windows archive")
    print("PASS Windows ZIP integrity, executables and runtime data checks")


def first_boot(path):
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise RuntimeError("Requires an isolated GitHub-hosted runner")
    with socket.socket() as check:
        check.bind(("127.0.0.1", 18999))
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        with zipfile.ZipFile(path) as archive:
            archive.extractall(root)
        (root / "data").mkdir(exist_ok=True)
        (root / "data/settings.json").write_text(json.dumps({
            "watchdog_enabled": False, "notify_enabled": False, "require_v1_auth": True,
        }), encoding="utf-8")
        proc = subprocess.Popen([str(root / "PrismGate.exe"), "--no-window"], cwd=root)
        try:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline and proc.poll() is None:
                conn = http.client.HTTPConnection("127.0.0.1", 18999, timeout=3)
                try:
                    conn.request("GET", "/")
                    response = conn.getresponse()
                    if response.status == 200 and b"PrismGate" in response.read():
                        time.sleep(3)
                        if proc.poll() is None:
                            print("PASS extracted PrismGate.exe --no-window on loopback")
                            return
                except OSError:
                    pass
                finally:
                    conn.close()
                time.sleep(1)
            raise RuntimeError("Extracted Windows application failed to start")
        finally:
            if proc.poll() is None:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], check=True)
            proc.wait(timeout=15)


if __name__ == "__main__":
    verify(sys.argv[1])
    if "--first-boot" in sys.argv:
        first_boot(sys.argv[1])
