"""在隔离目录验证 Windows 实际构建、鉴权和空账号行为，不导入任何用户数据。"""
import argparse
import json
import re
import shutil
import socket
import subprocess
import tempfile
import zipfile
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from pathlib import Path


def smoke(source, admin_check=None):
    with tempfile.TemporaryDirectory(prefix="prism grok ") as directory:
        root = Path(directory) / "gateways/Grok2API"
        root.mkdir(parents=True)
        for name in ("grok2api.exe", "启动网关.ps1", "停止网关.ps1"):
            shutil.copy2(source / name, root)
        shutil.copytree(source / "frontend/dist", root / "frontend/dist")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]

        def run(action):
            subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                            "-File", str(root / f"{action}网关.ps1"), "-Port", str(port)],
                           check=True, timeout=45)

        session = SimpleCookie()

        def request(path, status=200, payload=None, token=None, refresh=False):
            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                headers = {"Content-Type": "application/json"}
                if token:
                    headers["Authorization"] = "Bearer " + token
                if refresh:
                    headers["Cookie"] = session["grok2api_admin_refresh"].OutputString(attrs=[])
                conn.request("POST" if payload is not None else "GET", path,
                             json.dumps(payload) if payload is not None else None, headers)
                response = conn.getresponse()
                for name, value in response.getheaders():
                    if name.lower() == "set-cookie":
                        session.load(value)
                body = response.read()
                if response.status != status:
                    raise RuntimeError(f"{path} HTTP {response.status}, expected {status}")
                return body if path == "/" else json.loads(body)
            finally:
                conn.close()

        try:
            run("启动")
            assert request("/healthz")["ok"]
            assert request("/readyz", 503)["ready"] is False
            html = request("/").decode()
            assert "<html" in html
            assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
            assert assets and all((root / "frontend/dist" / a[1:]).is_file() for a in assets)
            request("/v1/models", 401)
            local_key = (root / "data/prismgate.key").read_text(encoding="utf-8")
            assert request("/v1/models", token=local_key)["data"] == []
            config = (root / "data/config.yaml").read_text(encoding="utf-8")
            password = re.search(r'password: "([^"]+)"', config)[1]
            admin = request("/api/admin/v1/auth/login", payload={
                "username": "admin", "password": password})["data"]["tokens"]["accessToken"]
            accounts = "/api/admin/v1/accounts"
            request(accounts, 401)
            request(accounts, 401, token=local_key)
            assert request(accounts, token=admin)["data"]["items"] == []
            old_refresh = session["grok2api_admin_refresh"].value
            admin = request("/api/admin/v1/auth/refresh", payload={}, refresh=True)["data"]["accessToken"]
            assert old_refresh != session["grok2api_admin_refresh"].value
            summary = request(accounts + "/summary", token=admin)["data"]
            assert summary["total"] == 0
            assert set(summary["providers"]) == {"grok_web", "grok_build", "grok_console"}
            key = request("/api/admin/v1/client-keys", 201, {
                "name": "smoke", "providerScope": ["grok_web"]}, admin)["data"]["secret"]
            assert request("/v1/models", token=key)["data"] == []
            if admin_check:
                admin_check(port, password, directory)
                request(accounts, 401, token=admin)
            run("停止")
            run("启动")
            assert (root / "data/prismgate.key").read_text(encoding="utf-8") == local_key
            assert request("/v1/models", token=local_key)["data"] == []
            assert request("/v1/models", token=key)["data"] == []
            print("PASS health, UI, admin rotation, account scopes, empty catalog, restart")
        finally:
            run("停止")


def verify_archive(path, admin_check=None):
    prefix = "gateways/Grok2API/"
    required = {"grok2api.exe", "启动网关.ps1", "停止网关.ps1", "LICENSE",
                "frontend/dist/index.html", "frontend/dist/runtime-config.js"}
    with zipfile.ZipFile(path) as bundle, tempfile.TemporaryDirectory() as temp:
        members = {n[len(prefix):]: n for n in bundle.namelist() if n.startswith(prefix) and not n.endswith("/")}
        missing = required - members.keys()
        extra = [n for n in members if n not in required and not n.startswith("frontend/dist/")]
        if missing or extra:
            raise ValueError(f"Grok2API package mismatch: missing={missing}, unexpected={extra}")
        services = json.loads(bundle.read("config/services.json").decode("utf-8-sig"))
        service = next(s for s in services if s["id"] == "grok2api")
        for field in ("start_target", "stop_target"):
            assert service[field].replace("\\", "/") in members.values()
        assert service["port"] == 8010 and bundle.getinfo("PrismGate.exe").file_size > 0
        bundle.extractall(temp, members.values())
        smoke(Path(temp) / prefix, admin_check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    if args.archive:
        verify_archive(args.archive)
    else:
        smoke(Path(__file__).resolve().parent)
