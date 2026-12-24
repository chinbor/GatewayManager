# -*- coding: utf-8 -*-
"""
Google Colab CLI (google-colab-cli) 多账号管理封装。

核心机制：
- google-colab-cli 默认把 OAuth2 token 存在系统 Keyring (google-colab-cli / oauth_token)。
- 本模块为每个 Google 邮箱维护独立目录 GatewayManager/colab-accounts/<safe_email>/：
  - oauth_token.json（该账号的 OAuth2 token 备份）
  - state.json（通过 --config 传入的独立会话状态）
- 切换/执行某账号命令前，加锁将该账号的 token 载入 Keyring 并配合独立 --config 运行，
  实现多账号共存、切号免重登、独立计算单元查询与按需 GPU 跑脚本。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import webbrowser
from collections.abc import Callable
from typing import Any

try:
    import keyring  # type: ignore
except ImportError:  # pragma: no cover
    keyring = None  # type: ignore

KEYRING_SERVICE = "google-colab-cli"
KEYRING_USER = "oauth_token"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[mK]")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "").strip()


def _safe_dir(email: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", email.strip().lower()).strip("._-") or "default"
    short_hash = hashlib.sha1(email.strip().lower().encode("utf-8")).hexdigest()[:8]
    return f"{cleaned[:48]}_{short_hash}"


class ColabClient:
    def __init__(
        self,
        manager_dir: str,
        workspace_dir: str,
        proxy_url: str = "",
        emails_getter: Callable[[], list[str]] | None = None,
    ) -> None:
        self.manager_dir = manager_dir
        self.workspace_dir = workspace_dir
        self.proxy_url = proxy_url
        self.emails_getter = emails_getter
        from core.layout import location
        self.accounts_root = location(manager_dir, "colab-accounts")
        self._lock = threading.Lock()
        self._op_lock = threading.Lock()
        self._version = ""
        self._active_email = ""
        self._per_account: dict[str, dict[str, Any]] = {}
        self._last_activity: dict[str, float] = {}
        self._login_proc: subprocess.Popen[str] | None = None
        self._login_email = ""
        self._login_url = ""
        self._cli_path = self._find_cli()

    def _cli_cmd(self) -> list[str]:
        """解析可用的 colab CLI 启动命令（支持 .venv / 便携 runtime/python / 系统 PATH）。"""
        for cand in (
            os.path.join(self.manager_dir, ".venv", "Scripts", "colab.exe"),
            os.path.join(self.manager_dir, "runtime", "python", "Scripts", "colab.exe"),
            os.path.join(self.workspace_dir, "gateways", "Flow2API", ".venv", "Scripts", "colab.exe"),
        ):
            if os.path.isfile(cand):
                return [cand]
        # Windows Release 便携嵌入式 Python（通过 --target 安装在 Lib/site-packages/colab_cli）
        embed_py = os.path.join(self.manager_dir, "runtime", "python", "python.exe")
        embed_pkg = os.path.join(self.manager_dir, "runtime", "python", "Lib", "site-packages", "colab_cli")
        if os.path.isfile(embed_py) and os.path.isdir(embed_pkg):
            return [embed_py, "-c", "import sys; from colab_cli.cli import main; sys.exit(main())"]
        found = shutil.which("colab")
        return [found] if found else []

    def _find_cli(self) -> str:
        cmd = self._cli_cmd()
        return cmd[0] if cmd else ""

    def install_cli(self) -> tuple[bool, str]:
        """一键安装 google-colab-cli（优先安装到管家 .venv，兼容源码运行与便携目录）。"""
        if self._cli_cmd():
            return True, "google-colab-cli 已安装，无需重复安装"
        import sys as _sys

        py_cands = [
            os.path.join(self.manager_dir, ".venv", "Scripts", "python.exe"),
            os.path.join(self.workspace_dir, "gateways", "Flow2API", ".venv", "Scripts", "python.exe"),
        ]
        if not getattr(_sys, "frozen", False) and os.path.isfile(_sys.executable):
            py_cands.append(_sys.executable)
        sys_py = shutil.which("python") or shutil.which("python3")
        if sys_py:
            py_cands.append(sys_py)

        py_exe = next((p for p in py_cands if p and os.path.isfile(p)), "")
        if not py_exe:
            return False, "未找到可用 Python 环境，请下载完整 Windows Release 安装包或先安装 Python 3.10+"
        try:
            res = subprocess.run(
                [py_exe, "-m", "pip", "install", "-q", "google-colab-cli"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._build_env(),
                timeout=180.0,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if res.returncode != 0:
                tail = _strip_ansi((res.stderr or res.stdout or "")[-300:])
                return False, f"安装失败：{tail or f'exit {res.returncode}'}"
            self._cli_path = self._find_cli()
            if not self._cli_cmd():
                return False, "pip 安装完成但未定位到 colab 可执行文件，请重启管家后重试"
            return True, "google-colab-cli 一键安装成功！现在可以点击「登录」授权 Google Colab。"
        except Exception as exc:
            return False, f"安装异常：{exc}"

    def _build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        if self.proxy_url:
            env["HTTP_PROXY"] = self.proxy_url
            env["HTTPS_PROXY"] = self.proxy_url
        env["NO_COLOR"] = "1"
        env["TERM"] = "dumb"
        # 关闭 google-colab-cli 内置的 3 次指数重试（避免 A100/L4 老接口 503 时白等 2~3 分钟）
        env.setdefault("COLAB_CLI_ASSIGN_RETRIES", "0")
        return env

    def _known_emails(self) -> list[str]:
        seen: list[str] = []
        if self.emails_getter:
            try:
                for em in self.emails_getter() or []:
                    e = str(em).strip().lower()
                    if e and e not in seen:
                        seen.append(e)
            except Exception:
                pass
        if os.path.isdir(self.accounts_root):
            try:
                for fn in os.listdir(self.accounts_root):
                    meta = os.path.join(self.accounts_root, fn, "meta.json")
                    if os.path.isfile(meta):
                        with open(meta, "r", encoding="utf-8") as f:
                            em = str((json.load(f) or {}).get("email") or "").strip().lower()
                        if em and em not in seen:
                            seen.append(em)
            except Exception:
                pass
        return seen or ["default"]

    def _resolve_email(self, email: str = "") -> str:
        e = (email or "").strip().lower()
        if e:
            return e
        if self._active_email:
            return self._active_email
        emails = self._known_emails()
        return emails[0] if emails else "default"

    def _account_dir(self, email: str) -> str:
        return os.path.join(self.accounts_root, _safe_dir(email))

    def _token_path(self, email: str) -> str:
        return os.path.join(self._account_dir(email), "oauth_token.json")

    def _state_path(self, email: str) -> str:
        return os.path.join(self._account_dir(email), "state.json")

    def _read_keyring_token(self) -> str:
        if keyring is not None:
            try:
                val = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
                if val and len(val.strip()) > 20:
                    return val.strip()
            except Exception:
                pass
        legacy = os.path.expanduser("~/.config/colab-cli/token.json")
        if os.path.isfile(legacy):
            try:
                with open(legacy, "r", encoding="utf-8") as f:
                    raw = f.read().strip()
                if len(raw) > 20:
                    return raw
            except OSError:
                pass
        return ""

    def _write_keyring_token(self, token_json: str) -> None:
        if keyring is not None:
            try:
                if token_json:
                    keyring.set_password(KEYRING_SERVICE, KEYRING_USER, token_json)
                else:
                    try:
                        keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
                    except Exception:
                        pass
                return
            except Exception:
                pass
        legacy = os.path.expanduser("~/.config/colab-cli/token.json")
        if token_json:
            os.makedirs(os.path.dirname(legacy), exist_ok=True)
            with open(legacy, "w", encoding="utf-8") as f:
                f.write(token_json)
        elif os.path.isfile(legacy):
            try:
                os.remove(legacy)
            except OSError:
                pass

    def _save_account_token(self, email: str, token_json: str) -> None:
        adir = self._account_dir(email)
        os.makedirs(adir, exist_ok=True)
        with open(self._token_path(email), "w", encoding="utf-8") as f:
            f.write(token_json)
        with open(os.path.join(adir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"email": email}, f, ensure_ascii=False)

    def _load_account_token(self, email: str) -> str:
        p = self._token_path(email)
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    raw = f.read().strip()
                if len(raw) > 20:
                    return raw
            except OSError:
                pass
        return ""

    def _has_account_auth(self, email: str) -> bool:
        return bool(self._load_account_token(email))

    def _run_cmd_raw(self, args: list[str], timeout: float = 25.0) -> tuple[int, str]:
        cmd = self._cli_cmd()
        if not cmd:
            return -1, "未安装 google-colab-cli"
        res = subprocess.run(
            [*cmd, *args],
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

    def _run_for_account(self, email: str, args: list[str], timeout: float = 25.0) -> tuple[int, str]:
        tok = self._load_account_token(email)
        if not tok:
            return -2, f"账号 {email} 尚未授权 Colab"
        os.makedirs(self._account_dir(email), exist_ok=True)
        state_file = self._state_path(email)
        with self._op_lock:
            self._write_keyring_token(tok)
            rc, out = self._run_cmd_raw(["--config", state_file, *args], timeout=timeout)
            # 若 CLI 自动刷新了 access_token，回写备份保持最新
            refreshed = self._read_keyring_token()
            if refreshed and refreshed != tok:
                self._save_account_token(email, refreshed)
            return rc, out

    def get_fast_state(self, email: str = "") -> dict[str, Any]:
        installed = bool(self._find_cli())
        emails = self._known_emails()
        active = self._resolve_email(email)
        if active not in emails and emails:
            active = emails[0]
        self._active_email = active

        accounts_list: list[dict[str, Any]] = []
        authed_cnt = 0
        total_active_sessions = 0
        total_cu = 0.0
        has_any_cu = False
        cu_details: list[str] = []
        with self._lock:
            for em in emails:
                cached = dict(self._per_account.get(em) or {})
                has_auth = self._has_account_auth(em)
                if has_auth:
                    authed_cnt += 1
                sess_cnt = int(cached.get("active_sessions") or 0)
                total_active_sessions += sess_cnt
                cu_str = str(cached.get("compute_units") or "")
                m_cu = re.search(r"([0-9]+(?:\.[0-9]+)?)", cu_str)
                if m_cu:
                    try:
                        total_cu += float(m_cu.group(1))
                        has_any_cu = True
                    except ValueError:
                        pass
                if has_auth:
                    cu_details.append(f"{em}({cu_str or '未刷新'})")
                accounts_list.append({
                    "email": em,
                    "authenticated": has_auth,
                    "compute_units": cu_str,
                    "active_sessions": sess_cnt,
                    "summary": str(cached.get("summary") or ("已授权" if has_auth else "未授权")),
                    "usage_text": str(cached.get("usage_text") or ""),
                    "sessions_text": str(cached.get("sessions_text") or ""),
                })
            cur_info = next((a for a in accounts_list if a["email"] == active), accounts_list[0] if accounts_list else {})
            logging_in = self._login_proc is not None and self._login_proc.poll() is None and bool(self._login_url)
            login_url = self._login_url if logging_in else ""
            login_email = self._login_email if logging_in else ""

        total_cu_text = f"{total_cu:.2f} CU" if has_any_cu else ""
        if not installed:
            state, summary = "off", "未安装 google-colab-cli"
        elif logging_in:
            state, summary = "warn", f"等待 {login_email} 授权码..."
        elif authed_cnt == 0:
            state, summary = "warn", f"0/{len(emails)} 已授权 · 点登录绑定"
        else:
            state = "ok"
            cu_part = f" · {total_cu_text}" if total_cu_text else ""
            sess_part = f" · {total_active_sessions}会话" if total_active_sessions > 0 else " · 空闲"
            summary = f"{authed_cnt}/{len(emails)} 已授权{cu_part}{sess_part}"

        return {
            "installed": installed,
            "version": self._version or "v0.8.1",
            "authenticated": authed_cnt > 0,
            "authed_count": authed_cnt,
            "total_count": len(emails),
            "active_email": active,
            "active_sessions": total_active_sessions,
            "total_compute_units": round(total_cu, 2) if has_any_cu else None,
            "total_cu_text": total_cu_text,
            "detail": ", ".join(cu_details),
            "state": state,
            "summary": summary,
            "logging_in": logging_in,
            "login_email": login_email,
            "auth_url": login_url,
            "usage_text": cur_info.get("usage_text", ""),
            "sessions_text": cur_info.get("sessions_text", ""),
            "accounts": accounts_list,
        }

    def refresh_status(self, force: bool = False, email: str = "") -> dict[str, Any]:
        if not self._find_cli():
            return self.get_fast_state(email)
        if not self._version:
            rc_v, out_v = self._run_cmd_raw(["version"], timeout=10.0)
            if rc_v == 0 and out_v:
                m = re.search(r"(\d+\.\d+\.\d+)", out_v)
                self._version = f"v{m.group(1)}" if m else out_v.splitlines()[0][:24]

        target_email = self._resolve_email(email)
        self._active_email = target_email

        # 首次兼容迁移：如果系统 Keyring 里已有旧 token 且没有任何单号备份，自动归档到当前选定账号
        if not any(self._has_account_auth(e) for e in self._known_emails()):
            existing_kr = self._read_keyring_token()
            if existing_kr:
                self._save_account_token(target_email, existing_kr)

        if not self._has_account_auth(target_email):
            return self.get_fast_state(target_email)

        if not force:
            with self._lock:
                cached = self._per_account.get(target_email)
                if cached and time.time() - float(cached.get("updated_at") or 0) < 120:
                    return self.get_fast_state(target_email)

        rc_u, out_u = self._run_for_account(target_email, ["usage"], timeout=25.0)
        rc_s, out_s = self._run_for_account(target_email, ["sessions"], timeout=20.0)

        cu_str = ""
        m_cu = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(?:compute\s*units?|CU\b|计算单元)", out_u, re.IGNORECASE)
        if not m_cu:
            m_cu = re.search(r"balance[:\s]+([0-9]+(?:\.[0-9]+)?)", out_u, re.IGNORECASE)
        if m_cu:
            cu_str = f"{m_cu.group(1)} CU"

        active_cnt = 0
        if rc_s == 0 and out_s and "no active" not in out_s.lower() and "no sessions" not in out_s.lower():
            lines = [ln for ln in out_s.splitlines() if ln.strip() and not ln.strip().startswith(("┌", "└", "├", "─", "Name", "SESSION"))]
            active_cnt = len(lines)

        summary = f"已授权 · {cu_str or '额度已同步'}" + (f" · {active_cnt}会话" if active_cnt else " · 空闲") if rc_u == 0 else "查询异常"
        with self._lock:
            self._per_account[target_email] = {
                "compute_units": cu_str,
                "active_sessions": active_cnt,
                "summary": summary,
                "usage_text": out_u,
                "sessions_text": out_s,
                "updated_at": int(time.time()),
            }
        return self.get_fast_state(target_email)

    def refresh_all_accounts(self, force: bool = False) -> dict[str, Any]:
        """依次刷新全部已授权账号的 CU 与活跃会话，用于主表总 CU 汇总。"""
        if not self._find_cli():
            return self.get_fast_state()
        orig_active = self._active_email
        for em in self._known_emails():
            if self._has_account_auth(em):
                try:
                    self.refresh_status(force=force, email=em)
                except Exception:
                    pass
        if orig_active:
            self._active_email = orig_active
        return self.get_fast_state(self._active_email)

    def start_login(self, email: str = "") -> tuple[bool, str, str]:
        cmd = self._cli_cmd()
        if not cmd:
            return False, "未安装 google-colab-cli", ""
        target_email = self._resolve_email(email)
        self._active_email = target_email

        if self._login_proc is not None and self._login_proc.poll() is None:
            try:
                self._login_proc.kill()
            except Exception:
                pass
        self._login_proc = None
        self._login_url = ""
        self._login_email = target_email

        # 先清空当前 Keyring 槽位，强制发起全新的 Google OAuth 授权流
        self._write_keyring_token("")
        os.makedirs(self._account_dir(target_email), exist_ok=True)
        try:
            proc = subprocess.Popen(
                [*cmd, "--config", self._state_path(target_email), "usage"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._build_env(),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except Exception as e:
            return False, f"启动 colab 授权进程失败: {e}", ""

        self._login_proc = proc
        url_found = threading.Event()
        collected_err: list[str] = []

        def _read_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                clean = _strip_ansi(line)
                collected_err.append(clean)
                m = re.search(r"(https://accounts\.google\.com/o/oauth2/auth\S+)", clean)
                if m and not self._login_url:
                    self._login_url = m.group(1)
                    url_found.set()

        threading.Thread(target=_read_stderr, name="colab-auth-stderr", daemon=True).start()
        url_found.wait(timeout=8.0)

        if self._login_url:
            try:
                webbrowser.open(self._login_url)
            except Exception:
                pass
            return True, f"已为 {target_email} 打开 Google 授权页，请在浏览器选择该账号授权后粘贴授权码", self._login_url

        try:
            proc.kill()
        except Exception:
            pass
        self._login_proc = None
        err_tail = " ".join(collected_err)[-200:]
        return False, f"未获取到 Google 授权链接: {err_tail or '请检查代理 127.0.0.1:7897 是否正常'}", ""

    def submit_auth_code(self, code: str, email: str = "") -> tuple[bool, str]:
        auth_code = (code or "").strip()
        if not auth_code:
            return False, "请先粘贴 Google 授权码"
        proc = self._login_proc
        target_email = self._login_email or self._resolve_email(email)
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False, "当前没有等待中的授权流程，请重新点击「授权当前账号」"
        try:
            proc.stdin.write(auth_code + "\n")
            proc.stdin.flush()
            proc.stdin.close()
            out, _ = proc.communicate(timeout=30.0)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            return False, "提交授权码超时，请重新点击「授权当前账号」"
        except Exception as e:
            return False, f"写入授权码失败: {e}"
        finally:
            self._login_proc = None
            self._login_url = ""
            self._login_email = ""

        if rc == 0:
            tok = self._read_keyring_token()
            if tok:
                self._save_account_token(target_email, tok)
            self.refresh_status(force=True, email=target_email)
            return True, f"{target_email} Colab 授权成功！已独立保存凭证并刷新计算单元"
        return False, f"授权失败（可能授权码无效或已过期）: {_strip_ansi(out or '')[-200:]}"

    def logout(self, email: str = "") -> tuple[bool, str]:
        target_email = self._resolve_email(email)
        tp = self._token_path(target_email)
        if os.path.isfile(tp):
            try:
                os.remove(tp)
            except OSError:
                pass
        with self._lock:
            self._per_account.pop(target_email, None)
        return True, f"已移除 {target_email} 的 Colab 授权凭证"

    def stop_all_sessions(self, email: str = "") -> tuple[bool, str]:
        target_email = self._resolve_email(email)
        rc, out = self._run_for_account(target_email, ["stop", "--all"], timeout=30.0)
        self.refresh_status(force=True, email=target_email)
        return rc == 0, out or (f"已释放 {target_email} 全部 Colab 会话" if rc == 0 else "停止会话失败")

    def check_idle_auto_stop(self, idle_minutes: int) -> list[str]:
        """空闲自动熔断防烧 CU：释放超过 idle_minutes 分钟无活动的活跃 Colab GPU 会话。"""
        if not idle_minutes or idle_minutes <= 0:
            return []
        threshold = float(idle_minutes) * 60.0
        now = time.monotonic()
        to_stop: list[str] = []
        with self._lock:
            for em, cached in self._per_account.items():
                if int(cached.get("active_sessions") or 0) <= 0:
                    self._last_activity.pop(em, None)
                    continue
                last_ts = self._last_activity.setdefault(em, now)
                if (now - last_ts) >= threshold:
                    to_stop.append(em)
        stopped: list[str] = []
        for em in to_stop:
            ok, _ = self.stop_all_sessions(email=em)
            if ok:
                stopped.append(em)
                with self._lock:
                    self._last_activity.pop(em, None)
        return stopped

    def _parse_cu_value(self, cu_str: str) -> float:
        m = re.search(r"([0-9]+(?:\.[0-9]+)?)", str(cu_str or ""))
        if not m:
            return -1.0
        try:
            return float(m.group(1))
        except ValueError:
            return -1.0

    def pick_best_account(self, require_cu: bool = False, preferred_email: str = "") -> str:
        """为 Colab 任务挑选最合适账号：高阶 GPU（A100/L4/H100）自动优先选择 CU 余额最高的已授权账号。"""
        pref = (preferred_email or "").strip().lower()
        if pref and self._has_account_auth(pref):
            return pref
        authed = [em for em in self._known_emails() if self._has_account_auth(em)]
        if not authed:
            return self._resolve_email(preferred_email)
        if not require_cu:
            return self._resolve_email(preferred_email)
        with self._lock:
            scored = [
                (self._parse_cu_value(str((self._per_account.get(em) or {}).get("compute_units") or "")), em)
                for em in authed
            ]
        # 若缓存中均无 CU 数值，保守返回当前激活/首个已授权账号；否则按 CU 余额降序取最高
        scored.sort(key=lambda item: item[0], reverse=True)
        if scored[0][0] > 0:
            return scored[0][1]
        return self._resolve_email(preferred_email)

    @staticmethod
    def _is_gpu_capacity_error(output: str) -> bool:
        low = (output or "").lower()
        return any(
            kw in low
            for kw in (
                "503",
                "service unavailable",
                "assignment request failed",
                "cannot connect to gpu",
                "no gpu available",
                "timed out",
                "超时",
                "quota exceeded",
                "usage limit",
            )
        )

    def find_online_session(self, email: str, target_gpu: str = "") -> str:
        """查询当前账号是否已有在线的 Colab 会话（如网页端手动连好的 A100），返回可复用的 session 名或空串。"""
        target_email = self._resolve_email(email)
        if not self._has_account_auth(target_email):
            return ""
        rc, out = self._run_for_account(target_email, ["sessions"], timeout=20.0)
        if rc != 0 or not out or "no active sessions" in out.lower():
            return ""
        want = (target_gpu or "").strip().upper()
        for raw in out.splitlines():
            line = _strip_ansi(raw).strip()
            if not line or line.startswith(("[colab]", "NAME", "Name", "---", "===")):
                continue
            parts = line.split()
            if not parts:
                continue
            if want and want not in line.upper():
                continue
            return parts[0]
        return ""

    def run_script(
        self,
        script_code: str,
        gpu: str = "",
        timeout: float = 180.0,
        email: str = "",
        high_mem: bool = False,
        fallback_gpus: list[str] | tuple[str, ...] | None = None,
        reuse_existing: bool = True,
    ) -> dict[str, Any]:
        code_text = (script_code or "").strip()
        if not code_text:
            return {"ok": False, "error": "脚本内容不能为空"}

        gpu_norm = (gpu or "").strip().upper()
        if gpu_norm not in ("", "CPU", "T4", "L4", "A100", "H100"):
            return {"ok": False, "error": f"不支持的加速器类型: {gpu_norm}"}

        # 构建 GPU 阶梯候选列表（去重保序）
        gpu_chain: list[str] = [gpu_norm]
        for fg in (fallback_gpus or ()):
            fgn = str(fg or "").strip().upper()
            if fgn in ("", "CPU", "T4", "L4", "A100", "H100") and fgn not in gpu_chain:
                gpu_chain.append(fgn)

        needs_paid_gpu = any(g in ("A100", "L4", "H100") for g in gpu_chain)
        target_email = self.pick_best_account(require_cu=needs_paid_gpu, preferred_email=email)
        with self._lock:
            self._last_activity[target_email] = time.monotonic()
        if not self._has_account_auth(target_email):
            return {"ok": False, "error": f"账号 {target_email} 尚未授权 Colab，请先点击「授权当前账号」"}

        tmp_path = ""
        started = time.monotonic()
        attempts: list[dict[str, Any]] = []
        last_err = ""
        last_rc = -1
        last_out = ""
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".py", encoding="utf-8", delete=False) as tf:
                tf.write(code_text + "\n")
                tmp_path = tf.name

            # 高阶卡（A100/L4/H100）优先复用网页端已在线会话，彻底绕过 colab-cli 老接口 POST /tun/m/assign 503
            if reuse_existing and gpu_norm in ("A100", "L4", "H100"):
                online_sess = self.find_online_session(target_email, target_gpu=gpu_norm)
                if online_sess:
                    try:
                        rc, out = self._run_for_account(
                            target_email,
                            ["exec", "-s", online_sess, "-f", tmp_path, "--timeout", str(int(timeout))],
                            timeout=timeout + 30.0,
                        )
                    except subprocess.TimeoutExpired:
                        rc, out = -1, f"复用在线 {gpu_norm} 会话 {online_sess} 执行超时"
                    attempts.append({"gpu": gpu_norm, "reused_session": online_sess, "exit_code": rc})
                    if rc == 0:
                        return {
                            "ok": True,
                            "email": target_email,
                            "gpu_used": gpu_norm,
                            "reused_session": online_sess,
                            "high_mem": bool(high_mem),
                            "attempts": attempts,
                            "exit_code": 0,
                            "elapsed_sec": round(time.monotonic() - started, 1),
                            "output": out,
                            "error": "",
                        }
                    last_rc, last_out = rc, out
                    last_err = out[-400:] or f"复用在线会话退出码 {rc}"

            for idx, cur_gpu in enumerate(gpu_chain):
                args = ["run"]
                if cur_gpu and cur_gpu != "CPU":
                    args.extend(["--gpu", cur_gpu])
                # L4 与 CPU 忽略 --high-mem（colab-cli 明确标注 Ignored for L4 and TPU）
                use_high_mem = bool(high_mem) and cur_gpu in ("A100", "H100", "T4")
                if use_high_mem:
                    args.append("--high-mem")
                args.extend(["--timeout", str(int(timeout)), tmp_path])

                # 若有后续回退 GPU 且当前为稀缺卡(A100/H100/L4)，限制单次分配+执行等待避免 503 死等
                has_next = (idx + 1) < len(gpu_chain)
                proc_timeout = min(timeout + 45.0, 90.0) if (has_next and cur_gpu in ("A100", "H100")) else (timeout + 45.0)
                try:
                    rc, out = self._run_for_account(target_email, args, timeout=proc_timeout)
                except subprocess.TimeoutExpired:
                    rc, out = -1, f"{cur_gpu or 'CPU'} 分配或执行超时（机房繁忙/503）"

                last_rc, last_out = rc, out
                attempts.append({"gpu": cur_gpu or "CPU", "high_mem": use_high_mem, "exit_code": rc})
                if rc == 0:
                    elapsed = round(time.monotonic() - started, 1)
                    return {
                        "ok": True,
                        "email": target_email,
                        "gpu_used": cur_gpu or "CPU",
                        "high_mem": use_high_mem,
                        "attempts": attempts,
                        "exit_code": 0,
                        "elapsed_sec": elapsed,
                        "output": out,
                        "error": "",
                    }
                last_err = out[-400:] or f"退出码 {rc}"
                if has_next and self._is_gpu_capacity_error(out):
                    continue
                break

            elapsed = round(time.monotonic() - started, 1)
            return {
                "ok": False,
                "email": target_email,
                "gpu_used": gpu_chain[-1] or "CPU",
                "attempts": attempts,
                "exit_code": last_rc,
                "elapsed_sec": elapsed,
                "output": last_out,
                "error": last_err,
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}
        finally:
            if tmp_path and os.path.isfile(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
