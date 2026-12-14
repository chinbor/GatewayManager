# -*- coding: utf-8 -*-
"""
Google Colab CLI (google-colab-cli) 管理封装。

提供：
- 检测 CLI 安装状态与版本号
- 检测本地 OAuth 凭证状态（未登录时后台绝不擅自弹浏览器）
- 查计算单元余额（colab usage）与活跃 GPU/TPU 会话（colab sessions）
- 触发浏览器 OAuth 授权登录 / 退出切换账号（colab logout）
- 一键停止全部活跃会话（colab stop --all）防止忘关机烧计算单元
- 选 GPU（CPU / T4 / L4 / A100 / H100）运行 Python 脚本，跑完自动释放 VM
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[mK]")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "").strip()


class ColabClient:
    def __init__(self, workspace_dir: str, proxy_url: str = "") -> None:
        self.workspace_dir = workspace_dir
        self.proxy_url = proxy_url
        self._lock = threading.Lock()
        self._cache: dict[str, Any] = {
            "installed": False,
            "version": "",
            "authenticated": False,
            "state": "off",
            "summary": "检测中...",
            "usage_text": "",
            "sessions_text": "",
            "active_sessions": 0,
            "compute_units": "",
            "updated_at": 0,
            "logging_in": False,
        }
        self._cli_path = self._find_cli()
        self._cache["installed"] = bool(self._cli_path)

    def _find_cli(self) -> str:
        venv_colab = os.path.join(self.workspace_dir, "Gateway", "Flow2API", ".venv", "Scripts", "colab.exe")
        if os.path.isfile(venv_colab):
            return venv_colab
        return shutil.which("colab") or ""

    def _build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        if self.proxy_url:
            env["HTTP_PROXY"] = self.proxy_url
            env["HTTPS_PROXY"] = self.proxy_url
        env["NO_COLOR"] = "1"
        env["TERM"] = "dumb"
        return env

    def _has_oauth_token(self) -> bool:
        home = os.path.expanduser("~")
        candidates = (
            os.path.join(home, ".config", "colab-cli"),
            os.path.join(home, ".colab-cli"),
            os.path.join(os.environ.get("APPDATA", ""), "colab-cli"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "colab-cli"),
        )
        for root in candidates:
            if not root or not os.path.isdir(root):
                continue
            try:
                for fn in os.listdir(root):
                    low = fn.lower()
                    if any(k in low for k in ("token", "cred", "oauth", "auth")) and low.endswith(".json"):
                        p = os.path.join(root, fn)
                        if os.path.isfile(p) and os.path.getsize(p) > 20:
                            return True
            except OSError:
                pass
        return False

    def _run_cmd(self, args: list[str], timeout: float = 25.0) -> tuple[int, str]:
        cli = self._find_cli()
        if not cli:
            return -1, "未安装 google-colab-cli"
        res = subprocess.run(
            [cli, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self._build_env(),
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        out = _strip_ansi((res.stdout or "") + ("\n" + res.stderr if res.stderr else ""))
        return res.returncode, out

    def get_fast_state(self) -> dict[str, Any]:
        with self._lock:
            snap = dict(self._cache)
        if not snap.get("installed"):
            self._cli_path = self._find_cli()
            snap["installed"] = bool(self._cli_path)
        if not snap["installed"]:
            snap.update({"state": "off", "summary": "未安装 google-colab-cli"})
            return snap
        if snap.get("logging_in"):
            snap.update({"state": "warn", "summary": "等待浏览器授权..."})
            return snap
        if not snap.get("updated_at"):
            has_tok = self._has_oauth_token()
            snap["authenticated"] = has_tok
            if not has_tok:
                snap.update({"state": "warn", "summary": "未授权 · 点登录绑定账号"})
            else:
                snap.update({"state": "ok", "summary": "已授权 · 点刷新查计算单元"})
        return snap

    def refresh_status(self, force: bool = False) -> dict[str, Any]:
        self._cli_path = self._find_cli()
        if not self._cli_path:
            with self._lock:
                self._cache.update({"installed": False, "state": "off", "summary": "未安装 google-colab-cli"})
                return dict(self._cache)

        ver = self._cache.get("version") or ""
        if not ver:
            code_v, out_v = self._run_cmd(["version"], timeout=10.0)
            if code_v == 0 and out_v:
                m = re.search(r"(\d+\.\d+\.\d+)", out_v)
                ver = f"v{m.group(1)}" if m else out_v.splitlines()[0][:24]

        has_tok = self._has_oauth_token()
        if not has_tok and not force:
            with self._lock:
                self._cache.update({
                    "installed": True,
                    "version": ver,
                    "authenticated": False,
                    "state": "warn",
                    "summary": "未授权 · 点登录绑定账号",
                    "updated_at": int(time.time()),
                })
                return dict(self._cache)

        if not has_tok:
            with self._lock:
                self._cache.update({
                    "installed": True,
                    "version": ver,
                    "authenticated": False,
                    "state": "warn",
                    "summary": "未授权 · 请先点击「登录」",
                    "usage_text": "尚未完成 Google OAuth 授权，请点击「登录」按钮在浏览器中授权（推荐选择 Pro 账号）。",
                    "sessions_text": "",
                    "active_sessions": 0,
                    "compute_units": "",
                    "updated_at": int(time.time()),
                })
                return dict(self._cache)

        code_u, out_u = self._run_cmd(["usage"], timeout=25.0)
        code_s, out_s = self._run_cmd(["sessions"], timeout=20.0)

        cu_str = ""
        m_cu = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(?:compute\s*units?|CU\b|计算单元)", out_u, re.IGNORECASE)
        if not m_cu:
            m_cu = re.search(r"balance[:\s]+([0-9]+(?:\.[0-9]+)?)", out_u, re.IGNORECASE)
        if m_cu:
            cu_str = f"{m_cu.group(1)} CU"

        active_cnt = 0
        if code_s == 0 and out_s and "no active" not in out_s.lower() and "no sessions" not in out_s.lower():
            lines = [ln for ln in out_s.splitlines() if ln.strip() and not ln.strip().startswith(("┌", "└", "├", "─", "Name", "SESSION"))]
            active_cnt = len(lines)

        if code_u == 0:
            state = "ok"
            parts = ["已授权"]
            if cu_str:
                parts.append(f"剩余 {cu_str}")
            parts.append(f"{active_cnt} 个活跃会话" if active_cnt else "空闲(0消耗)")
            summary = " · ".join(parts)
        else:
            state = "warn"
            summary = f"查询异常 · 点算力台查看"

        with self._lock:
            self._cache.update({
                "installed": True,
                "version": ver,
                "authenticated": code_u == 0 or has_tok,
                "state": state,
                "summary": summary,
                "usage_text": out_u,
                "sessions_text": out_s,
                "active_sessions": active_cnt,
                "compute_units": cu_str,
                "updated_at": int(time.time()),
            })
            return dict(self._cache)

    def start_login(self) -> tuple[bool, str]:
        """在后台线程触发 colab usage（未登录时自动弹出浏览器完成 Google OAuth2 授权）。"""
        cli = self._find_cli()
        if not cli:
            return False, "未安装 google-colab-cli"
        with self._lock:
            if self._cache.get("logging_in"):
                return True, "授权流程已在等待中，请在弹出的浏览器里完成 Google 登录"
            self._cache["logging_in"] = True

        def _worker() -> None:
            try:
                # 触发 OAuth 浏览器授权流（最长等 180 秒）
                self._run_cmd(["usage"], timeout=180.0)
            except Exception:
                pass
            finally:
                with self._lock:
                    self._cache["logging_in"] = False
                self.refresh_status(force=False)

        threading.Thread(target=_worker, name="colab-oauth-login", daemon=True).start()
        return True, "已触发 Colab OAuth 授权，请在弹出的浏览器中登录 Google 账号（推荐选 Pro 号）"

    def logout(self) -> tuple[bool, str]:
        code, out = self._run_cmd(["logout"], timeout=15.0)
        with self._lock:
            self._cache.update({
                "authenticated": False,
                "state": "warn",
                "summary": "已退出 · 点登录切换账号",
                "usage_text": "",
                "sessions_text": "",
                "active_sessions": 0,
                "compute_units": "",
                "updated_at": int(time.time()),
            })
        return code == 0, out or "已退出 Colab 登录态"

    def stop_all_sessions(self) -> tuple[bool, str]:
        code, out = self._run_cmd(["stop", "--all"], timeout=30.0)
        self.refresh_status(force=False)
        return code == 0, out or ("已释放全部 Colab 会话" if code == 0 else "停止会话失败")

    def run_script(self, script_code: str, gpu: str = "", timeout: float = 180.0) -> dict[str, Any]:
        code_text = (script_code or "").strip()
        if not code_text:
            return {"ok": False, "error": "脚本内容不能为空"}
        if not self._has_oauth_token():
            return {"ok": False, "error": "尚未授权 Colab，请先点击「登录」完成浏览器授权"}

        gpu_norm = (gpu or "").strip().upper()
        if gpu_norm not in ("", "CPU", "T4", "L4", "A100", "H100"):
            return {"ok": False, "error": f"不支持的加速器类型: {gpu_norm}"}

        tmp_path = ""
        started = time.monotonic()
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".py", encoding="utf-8", delete=False) as tf:
                tf.write(code_text + "\n")
                tmp_path = tf.name
            args = ["run"]
            if gpu_norm and gpu_norm != "CPU":
                args.extend(["--gpu", gpu_norm])
            args.extend(["--timeout", str(int(timeout)), tmp_path])
            rc, out = self._run_cmd(args, timeout=timeout + 45.0)
            elapsed = round(time.monotonic() - started, 1)
            return {
                "ok": rc == 0,
                "exit_code": rc,
                "elapsed_sec": elapsed,
                "output": out,
                "error": "" if rc == 0 else (out[-400:] or f"退出码 {rc}"),
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"执行超时（超过 {int(timeout)} 秒）"}
        except Exception as e:
            return {"ok": False, "error": str(e)}
        finally:
            if tmp_path and os.path.isfile(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
