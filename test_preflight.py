import os
import tempfile
import unittest
from unittest import mock

from core import preflight


class PreflightTests(unittest.TestCase):
    def test_resolve_python_runtime_prefers_gateway_venv_then_bundled_embed(self):
        with tempfile.TemporaryDirectory() as td:
            gw_dir = os.path.join(td, "gateways", "Flow2API")
            bundled_py = os.path.join(td, "runtime", "python", "python.exe")
            os.makedirs(os.path.dirname(bundled_py), exist_ok=True)
            with open(bundled_py, "wb") as f:
                f.write(b"MZ")

            res = preflight.resolve_python_runtime(td, gw_dir)
            self.assertEqual(res["mode"], "bundled_embed")
            self.assertEqual(res["path"], bundled_py)

            gw_py = os.path.join(gw_dir, ".venv", "Scripts", "python.exe")
            os.makedirs(os.path.dirname(gw_py), exist_ok=True)
            with open(gw_py, "wb") as f:
                f.write(b"MZ")

            res2 = preflight.resolve_python_runtime(td, gw_dir)
            self.assertEqual(res2["mode"], "gateway_venv")
            self.assertEqual(res2["path"], gw_py)

    def test_run_preflight_checks_all_pass_with_bundled_runtime(self):
        with tempfile.TemporaryDirectory() as td:
            # Create bundled runtime
            bundled_py = os.path.join(td, "runtime", "python", "python.exe")
            os.makedirs(os.path.dirname(bundled_py), exist_ok=True)
            with open(bundled_py, "wb") as f:
                f.write(b"MZ")
            # Create gateways
            entries = {
                "AIStudio2API": "aistudio2api.exe",
                "Gemini2API": "gemini-web2api.exe",
                "FlowMusic2API": "flowmusic2api.exe",
                "Flow2API": "main.py",
                "muse2api": "app.py",
            }
            for folder, entry in entries.items():
                gdir = os.path.join(td, "gateways", folder)
                os.makedirs(gdir, exist_ok=True)
                for fn in (entry, "启动网关.ps1"):
                    with open(os.path.join(gdir, fn), "w", encoding="utf-8") as f:
                        f.write("# ok\n")
            with open(os.path.join(td, "settings.json"), "w", encoding="utf-8") as f:
                f.write("{}")

            services = [
                {"id": "aistudio2api", "name": "AIStudio2API", "port": 2048},
                {"id": "gemini2api", "name": "Gemini2API", "port": 8007},
                {"id": "flowmusic2api", "name": "FlowMusic2API", "port": 8008},
                {"id": "flow2api", "name": "Flow2API", "port": 8009},
                {"id": "muse2api", "name": "Muse2API", "port": 18610},
            ]
            with mock.patch.object(preflight, "_find_browser_path", return_value=("Google Chrome", "C:\\chrome.exe")), \
                 mock.patch.object(preflight, "_tcp_reachable", return_value=True):
                result = preflight.run_preflight_checks(
                    app_dir=td,
                    services=services,
                    proxy_url="http://127.0.0.1:7897",
                    runtime_cache={"flow2api": {"running": True}},
                    account_cache={"flow2api": {"total": 2}},
                )

            self.assertTrue(result["ok"])
            self.assertEqual(result["summary"]["error"], 0)
            self.assertEqual(result["summary"]["warn"], 0)
            self.assertEqual(result["summary"]["pass"], 6)

    def test_run_preflight_checks_detects_missing_gateways(self):
        with tempfile.TemporaryDirectory() as td:
            services = [{"id": "flow2api", "name": "Flow2API", "port": 8009}]
            with mock.patch.object(preflight, "_find_browser_path", return_value=("", "")), \
                 mock.patch.object(preflight, "_tcp_reachable", return_value=False):
                result = preflight.run_preflight_checks(app_dir=td, services=services, proxy_url="http://127.0.0.1:7897")
            self.assertFalse(result["ok"])
            ids = {c["id"]: c["status"] for c in result["checks"]}
            self.assertEqual(ids["gateways_ready"], "error")
            self.assertEqual(ids["browser"], "warn")
            self.assertEqual(ids["proxy"], "warn")

    def test_detect_local_proxies_and_hint(self):
        with tempfile.TemporaryDirectory() as td:
            services = [{"id": "flow2api", "name": "Flow2API", "port": 8009}]

            def fake_tcp(host, port, timeout=0.6):
                return port == 7890

            with mock.patch.object(preflight, "_find_browser_path", return_value=("Google Chrome", "C:\\chrome.exe")), \
                 mock.patch.object(preflight, "_tcp_reachable", side_effect=fake_tcp):
                detected = preflight.detect_local_proxies()
                self.assertEqual(len(detected), 1)
                self.assertEqual(detected[0]["url"], "http://127.0.0.1:7890")
                res = preflight.run_preflight_checks(app_dir=td, services=services, proxy_url="http://127.0.0.1:7897")
            proxy_chk = next(c for c in res["checks"] if c["id"] == "proxy")
            self.assertEqual(proxy_chk["status"], "warn")
            self.assertIn("http://127.0.0.1:7890", proxy_chk["hint"])
            self.assertEqual(len(proxy_chk["detected_proxies"]), 1)


if __name__ == "__main__":
    unittest.main()
