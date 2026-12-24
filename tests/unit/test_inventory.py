# -*- coding: utf-8 -*-
"""离线能力清单生成与漂移校验单元测试（零网络依赖、不读写运行态敏感数据）。"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import mcp_server
from core import admin_auth, colab_studio, v1_gateway
from scripts import generate_inventory

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


class InventoryTests(unittest.TestCase):
    def test_collect_inventory_matches_source_registries(self):
        inv = generate_inventory.collect_inventory(repo_root=REPO_ROOT)
        counts = inv["counts"]

        with open(os.path.join(REPO_ROOT, "config", "services.json"), "r", encoding="utf-8") as f:
            services_json = json.load(f)

        self.assertEqual(counts["services_total"], len(services_json))
        self.assertEqual(counts["services_total"], 7)
        self.assertEqual(counts["google_services"], 5)
        self.assertEqual(counts["non_google_services"], 2)
        self.assertEqual(
            counts["google_services"] + counts["non_google_services"],
            counts["services_total"],
        )

        by_id = {s["id"]: s for s in inv["services"]}
        self.assertTrue(by_id["vids2api"]["is_google"])
        self.assertFalse(by_id["muse2api"]["is_google"])
        self.assertFalse(by_id["grok2api"]["is_google"])
        self.assertEqual(by_id["grok2api"]["port"], 8010)
        self.assertEqual(by_id["grok2api"]["runtime"], "Go")
        self.assertEqual(by_id["vids2api"]["proxy_port"], admin_auth.PROXY_TARGETS["vids2api"]["proxy_port"])
        self.assertEqual(counts["admin_proxies"], len(admin_auth.PROXY_TARGETS))

        self.assertEqual(counts["colab_models"], len(colab_studio.COLAB_VIRTUAL_MODELS))
        self.assertEqual(counts["colab_models"], 13)
        self.assertEqual(sum(counts["colab_by_tier"].values()), counts["colab_models"])
        self.assertEqual(counts["colab_by_tier"], {"CPU": 4, "T4": 8, "A100": 1})

        self.assertEqual(counts["auto_aliases"], len(v1_gateway.AUTO_ALIASES))
        self.assertEqual(counts["auto_aliases"], 7)

        self.assertEqual(counts["mcp_tools"], len(mcp_server.TOOLS))
        self.assertEqual(counts["mcp_tools"], 11)
        tool_names = [t["name"] for t in inv["mcp_tools"]]
        self.assertIn("transcribe_audio", tool_names)

    def test_render_is_deterministic_and_contains_key_distinctions(self):
        md1 = generate_inventory.generate_markdown(repo_root=REPO_ROOT)
        md2 = generate_inventory.generate_markdown(repo_root=REPO_ROOT)
        self.assertEqual(md1, md2)

        # 不得泄露本机盘符路径或 CRLF
        self.assertNotIn("\r\n", md1)
        self.assertIsNone(re.search(r"[A-Za-z]:\\", md1))

        # 关键口径：区分 5 个 Google 服务与 6 个总数、13 个 Colab 已在目录中、6 个 MCP 工具含 transcribe_audio
        self.assertIn("内置 2API 网关总数 | **7**", md1)
        self.assertIn("Google 账号托管服务 | **5**", md1)
        self.assertIn("独立账号服务 | **2**", md1)
        self.assertIn("`grok2api`", md1)
        self.assertIn("Colab 开源算力虚拟模型（`colab/*`） | **13**", md1)
        self.assertIn("不再重复相加", md1)
        self.assertIn("本机 MCP Server 工具 | **11**", md1)
        self.assertIn("`transcribe_audio`", md1)
        self.assertIn("`vids2api`", md1)
        self.assertIn("`colab/talking-minimax-h3`", md1)
        self.assertIn("`colab/talking-sonic`", md1)

    def test_committed_docs_inventory_is_up_to_date(self):
        inv_path = os.path.join(REPO_ROOT, "docs", "inventory.md")
        expected = generate_inventory.generate_markdown(repo_root=REPO_ROOT)
        ok, msg = generate_inventory.check_inventory(inv_path, expected)
        self.assertTrue(ok, msg)

    def test_cli_generate_check_crlf_and_drift_detection(self):
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "nested", "inventory.md")

            # 1. 目标不存在时 --check 失败
            err_buf = io.StringIO()
            with patch("sys.stderr", err_buf):
                rc_missing = generate_inventory.main(["--check", "--output", out_path])
            self.assertEqual(rc_missing, 1)
            self.assertIn("不存在", err_buf.getvalue())

            # 2. 生成后 --check 通过
            out_buf = io.StringIO()
            with patch("sys.stdout", out_buf):
                rc_gen = generate_inventory.main(["--output", out_path])
            self.assertEqual(rc_gen, 0)
            self.assertTrue(os.path.isfile(out_path))

            out_buf = io.StringIO()
            with patch("sys.stdout", out_buf):
                rc_ok = generate_inventory.main(["--check", "--output", out_path])
            self.assertEqual(rc_ok, 0)
            self.assertIn("无漂移", out_buf.getvalue())

            # 3. 兼容 Windows CRLF 换行检出
            with open(out_path, "r", encoding="utf-8") as f:
                content = f.read()
            with open(out_path, "w", encoding="utf-8", newline="\r\n") as f:
                f.write(content)
            out_buf = io.StringIO()
            with patch("sys.stdout", out_buf):
                rc_crlf = generate_inventory.main(["--check", "--output", out_path])
            self.assertEqual(rc_crlf, 0)

            # 4. 制造漂移后 --check 必须失败并输出 diff
            with open(out_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(content.replace("**7**", "**5**", 1))
            err_buf = io.StringIO()
            with patch("sys.stderr", err_buf):
                rc_drift = generate_inventory.main(["--check", "--output", out_path])
            self.assertEqual(rc_drift, 1)
            self.assertIn("漂移", err_buf.getvalue())
            self.assertIn("generate_inventory.py", err_buf.getvalue())

    def test_cli_stdout_and_json_modes(self):
        stdout_buf = io.StringIO()
        with patch("sys.stdout", stdout_buf):
            rc_md = generate_inventory.main(["--stdout"])
        self.assertEqual(rc_md, 0)
        self.assertIn("# PrismGate 离线能力清单（自动生成）", stdout_buf.getvalue())

        json_buf = io.StringIO()
        with patch("sys.stdout", json_buf):
            rc_json = generate_inventory.main(["--json"])
        self.assertEqual(rc_json, 0)
        parsed = json.loads(json_buf.getvalue())
        self.assertEqual(parsed["counts"]["services_total"], 7)
        self.assertEqual(parsed["counts"]["google_services"], 5)
        self.assertEqual(parsed["counts"]["colab_models"], 13)
        self.assertEqual(parsed["counts"]["mcp_tools"], 11)

    def test_synthetic_registry_change_produces_diff(self):
        base_inv = generate_inventory.collect_inventory(repo_root=REPO_ROOT)
        base_md = generate_inventory.render_inventory_markdown(base_inv)

        extra_tools = list(mcp_server.TOOLS) + [
            {
                "name": "dummy_tool",
                "description": "测试漂移 | 特殊管道符",
                "inputSchema": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}}},
            }
        ]
        changed_inv = generate_inventory.collect_inventory(repo_root=REPO_ROOT, mcp_tools=extra_tools)
        changed_md = generate_inventory.render_inventory_markdown(changed_inv)

        self.assertNotEqual(base_md, changed_md)
        self.assertEqual(changed_inv["counts"]["mcp_tools"], 12)
        self.assertIn(r"测试漂移 \| 特殊管道符", changed_md)

    def test_docs_and_ci_drift_guards_aligned(self):
        with open(os.path.join(REPO_ROOT, "README.md"), "r", encoding="utf-8") as f:
            readme = f.read()
        with open(os.path.join(REPO_ROOT, "AGENTS.md"), "r", encoding="utf-8") as f:
            agents = f.read()
        with open(os.path.join(REPO_ROOT, ".github", "workflows", "ci.yml"), "r", encoding="utf-8") as f:
            ci_yml = f.read()

        # README.md 已对齐当前 11 个 MCP 工具，并写明 Grok 接入与离线清单
        self.assertNotIn("5 个工具", readme)
        self.assertNotIn("6 个工具", readme)
        self.assertIn("transcribe_audio", readme)
        self.assertIn("11 个工具", readme)
        self.assertIn("Grok2API", readme)
        self.assertIn("Grok 多账号", readme)
        self.assertIn("docs/inventory.md", readme)
        with open(os.path.join(REPO_ROOT, "README.en.md"), "r", encoding="utf-8") as f:
            readme_en = f.read()
        self.assertIn("7 Gateways", readme_en)
        self.assertNotIn("6 Gateways", readme_en)
        self.assertIn("Grok2API", readme_en)
        self.assertIn("Grok multi-account hosting", readme_en)

        self.assertIn("docs/architecture.md", agents)
        self.assertIn("docs/inventory.md", agents)
        with open(os.path.join(REPO_ROOT, "docs", "architecture.md"), encoding="utf8") as f:
            architecture = f.read()
        for stale in ("五个本地网关", "5 个底层网关", "11 个 Colab", "11 个 colab/*"):
            self.assertNotIn(stale, architecture)
        for term in ("5 个 Google", "7 个", "13 个", "transcribe_audio", "inventory.md"):
            self.assertIn(term, architecture)

        # CI 和发版均通过同一入口校验清单，不能只检查文档中的命令。
        self.assertIn("run: python scripts/check.py", ci_yml)
        with open(os.path.join(REPO_ROOT, ".github", "workflows", "release-windows.yml"), encoding="utf8") as f:
            self.assertIn("run: python scripts/check.py", f.read())
        from scripts import check
        with patch.object(check, "run") as run, patch.object(sys, "argv", ["check.py"]):
            check.main()
        run.assert_any_call(sys.executable, "scripts/generate_inventory.py", "--check")

    def test_subprocess_cli_check_passes(self):
        proc = subprocess.run(
            [sys.executable, os.path.join(REPO_ROOT, "scripts", "generate_inventory.py"), "--check"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertIn("无漂移", proc.stdout)


if __name__ == "__main__":
    unittest.main()
