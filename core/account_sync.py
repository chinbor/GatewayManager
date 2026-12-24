# -*- coding: utf-8 -*-
"""
多账号持久化 Chrome Profile 同步与按需低频防风控保活模块。

设计要点：
1. 使用本机正版 Chrome + 独立 --user-data-dir（不注入 webdriver 标记，避免 Google 拦截登录）。
2. 纯标准库 CDP (Chrome DevTools Protocol) 客户端，零额外第三方依赖。
3. 支持多账号隔离：每个邮箱独立 Profile 目录、独立同步开关（Flow2API / FlowMusic2API）、可选独立代理。
4. 防风控机制：平时零介入，仅在人工点击同步或网关巡检发现失效时按需急救；全局串行锁 + 单号 60 分钟冷却 + 账号间随机错峰。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import re
import shutil
import socket
import sqlite3
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from core.config import gateway_path

AUTO_HEAL_COOLDOWN_SEC = 3600  # 单账号自动急救基础冷却 60 分钟
AUTO_HEAL_BACKOFF_SECS = (3600, 21600, 86400)  # 连续失败指数退避：1h -> 6h -> 24h
AUTO_HEAL_MAX_CONSECUTIVE_FAILURES = 3  # 同一目标连续自动急救失败达上限后熔断暂停，需人工重登恢复
GATEWAY_TARGETS: tuple[str, ...] = (
    "aistudio2api",
    "gemini2api",
    "flow2api",
    "flowmusic2api",
    "vids2api",
)
_GATEWAY_SYNC_FLAGS: dict[str, str] = {
    "aistudio2api": "sync_aistudio2api",
    "gemini2api": "sync_gemini2api",
    "flow2api": "sync_flow2api",
    "flowmusic2api": "sync_flowmusic2api",
    "vids2api": "sync_vids2api",
}
FLOW_URL = "https://flow.google.com/projects"
FLOWMUSIC_URL = "https://www.flowmusic.app/"
VIDS_URL = "https://docs.google.com/videos/u/0/"

CHROME_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def find_system_chrome() -> str:
    for p in CHROME_CANDIDATES:
        if p and os.path.isfile(p):
            return p
    return shutil.which("chrome") or shutil.which("msedge") or ""


def _safe_profile_dirname(email: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", email.strip().lower()).strip("._-")
    if not cleaned:
        cleaned = "account"
    short_hash = hashlib.sha1(email.strip().lower().encode("utf-8")).hexdigest()[:8]
    return f"{cleaned[:48]}_{short_hash}"


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _normalize_profile_path(path: str) -> str:
    return os.path.normcase(os.path.abspath(str(path or "").strip().strip('"')))


def _chrome_command_lines() -> list[str]:
    """读取本机 Chrome / Edge 命令行，用于发现仍占用独立 Profile 的浏览器。"""
    lines: list[str] = []
    try:
        if os.name == "nt":
            raw = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='msedge.exe'\" | ForEach-Object { $_.CommandLine }",
                ],
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
            )
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        else:
            raw = subprocess.check_output(["ps", "-eo", "args="], text=True, errors="replace", timeout=8)
            lines = [ln.strip() for ln in raw.splitlines() if "chrome" in ln or "msedge" in ln]
    except Exception:
        return []
    return lines


def _command_flag_value(command_line: str, flag: str) -> str:
    marker = flag + "="
    if marker not in command_line:
        return ""
    rest = command_line.split(marker, 1)[1]
    if rest.startswith('"'):
        end = rest.find('"', 1)
        return rest[1:end] if end > 0 else rest[1:]
    # Chrome 也可能把整个参数写成 "--user-data-dir=D:\path with spaces"
    cuts = [i for i in (rest.find('"'), rest.find(" --")) if i >= 0]
    if cuts:
        rest = rest[: min(cuts)]
    return rest.strip().strip('"')


def find_profile_browser(profile_dir: str, command_lines: list[str] | None = None) -> tuple[bool, int]:
    """若该独立 Profile 已被 Chrome 占用，返回 (True, 调试端口)。没有调试端口时端口为 0。"""
    want = _normalize_profile_path(profile_dir)
    if not want:
        return False, 0
    for line in command_lines if command_lines is not None else _chrome_command_lines():
        if "--type=" in line:
            continue
        raw_dir = _command_flag_value(line, "--user-data-dir")
        if not raw_dir or _normalize_profile_path(raw_dir) != want:
            continue
        port_txt = _command_flag_value(line, "--remote-debugging-port")
        try:
            port = int(port_txt) if port_txt else 0
        except ValueError:
            port = 0
        return True, port
    return False, 0


# ==================== 轻量 RFC6455 CDP 客户端（纯标准库） ====================


class _SimpleCDPClient:
    def __init__(self, ws_url: str, timeout: float = 15.0) -> None:
        parsed = urllib.parse.urlparse(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket 握手失败")
            buf += chunk
        header_end = buf.index(b"\r\n\r\n") + 4
        header_text = buf[:header_end].decode("latin1", errors="replace")
        if "101" not in header_text.splitlines()[0]:
            raise RuntimeError(f"CDP 握手非 101: {header_text.splitlines()[0]}")
        self._buf = buf[header_end:]
        self._msg_id = 0

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise RuntimeError("CDP 连接提前关闭")
            self._buf += chunk
        data = self._buf[:n]
        self._buf = self._buf[n:]
        return data

    def _send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        mask_key = os.urandom(4)
        header = bytearray([0x81])  # FIN + text frame
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask_key)
        masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_frame(self) -> tuple[bool, int, bytes]:
        b1, b2 = self._recv_exact(2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        mask_key = self._recv_exact(4) if masked else b""
        data = self._recv_exact(length)
        if masked:
            data = bytes(b ^ mask_key[i % 4] for i, b in enumerate(data))
        return fin, opcode, data

    def _recv_message(self) -> str:
        chunks: list[bytes] = []
        while True:
            fin, opcode, data = self._recv_frame()
            if opcode == 0x8:  # close
                raise RuntimeError("CDP WebSocket 已关闭")
            if opcode == 0x9:  # ping -> ignore
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode in (0x1, 0x0):
                chunks.append(data)
                if fin:
                    return b"".join(chunks).decode("utf-8", errors="replace")

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
        self._msg_id += 1
        cid = self._msg_id
        self._send_text(json.dumps({"id": cid, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = self._recv_message()
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if obj.get("id") == cid:
                if "error" in obj:
                    raise RuntimeError(f"CDP {method} 报错: {obj['error']}")
                return obj.get("result") or {}
        raise TimeoutError(f"CDP {method} 超时")


def _is_cdp_port_ready(port: int) -> bool:
    if port <= 0:
        return False
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/json/version", timeout=1.2) as r:
            return r.status == 200
    except Exception:
        return False


def _wait_cdp_ws_url(port: int, timeout: float = 15.0, proc: subprocess.Popen[Any] | None = None) -> str:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"Chrome 进程提前退出 (code={proc.returncode})，可能 Profile 目录仍被刚关闭的窗口占用")
        try:
            with opener.open(f"http://127.0.0.1:{port}/json/list", timeout=2) as r:
                tabs = json.loads(r.read().decode("utf-8"))
            for t in tabs:
                if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                    return str(t["webSocketDebuggerUrl"])
        except Exception:
            pass
        time.sleep(0.35)
    raise RuntimeError(f"等待 Chrome CDP(:{port}) 就绪超时")


def _cdp_open_tabs(port: int, extra_urls: list[str]) -> None:
    if not extra_urls:
        return
    ws_url = _wait_cdp_ws_url(port, timeout=10.0)
    cdp = _SimpleCDPClient(ws_url, timeout=10.0)
    try:
        for u in extra_urls:
            try:
                cdp.call("Target.createTarget", {"url": u}, timeout=8.0)
            except Exception:
                pass
    finally:
        cdp.close()


def _cdp_collect_cookies(port: int) -> list[dict[str, Any]]:
    ws_url = _wait_cdp_ws_url(port, timeout=15.0)
    cdp = _SimpleCDPClient(ws_url, timeout=15.0)
    try:
        try:
            res = cdp.call("Storage.getCookies", {})
            cookies = res.get("cookies") or []
        except Exception:
            res = cdp.call("Network.getAllCookies", {})
            cookies = res.get("cookies") or []
        return list(cookies)
    finally:
        cdp.close()


_VIDS_EDITOR_URL_RE = re.compile(r"https://docs\.google\.com/videos/(?:u/\d+/)?d/[A-Za-z0-9_-]+/edit")


def _cdp_find_vids_editor_url(port: int, auto_create: bool = False) -> str:
    """从运行中 Chrome 的 CDP 标签页提取 Google Vids /edit 链接；未找到且允许时自动访问 /videos/create 新建空白文档。"""
    if port <= 0:
        return ""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _scan() -> str:
        try:
            with opener.open(f"http://127.0.0.1:{port}/json", timeout=3) as resp:
                tabs = json.loads(resp.read().decode("utf-8", errors="replace"))
            for tab in tabs or []:
                m = _VIDS_EDITOR_URL_RE.search(str(tab.get("url") or ""))
                if m:
                    return m.group(0)
        except Exception:
            pass
        return ""

    found = _scan()
    if found or not auto_create:
        return found
    try:
        _cdp_open_tabs(port, ["https://docs.google.com/videos/create"])
        for _ in range(12):
            time.sleep(1.0)
            found = _scan()
            if found:
                return found
    except Exception:
        pass
    return ""


def _cdp_close_browser(port: int) -> None:
    """优先通过 CDP 优雅关闭无头 Chrome，确保 Cookie SQLite 正常落盘。"""
    if port <= 0:
        return
    try:
        ws_url = _wait_cdp_ws_url(port, timeout=3.0)
        cdp = _SimpleCDPClient(ws_url, timeout=3.0)
        try:
            cdp.call("Browser.close", {}, timeout=3.0)
        finally:
            cdp.close()
    except Exception:
        pass


def _normalize_chrome_cookies(raw_cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for c in raw_cookies:
        name = str(c.get("name") or "")
        value = str(c.get("value") or "")
        domain = str(c.get("domain") or "")
        if not name or not domain:
            continue
        item: dict[str, Any] = {
            "name": name,
            "value": value,
            "domain": domain,
            "path": str(c.get("path") or "/"),
            "hostOnly": not domain.startswith("."),
            "httpOnly": bool(c.get("httpOnly", False)),
            "secure": bool(c.get("secure", False)),
            "session": bool(c.get("session", False)),
        }
        if c.get("sameSite"):
            item["sameSite"] = str(c["sameSite"]).lower()
        exp = c.get("expires")
        if isinstance(exp, (int, float)) and exp > 0:
            item["expirationDate"] = float(exp)
        out.append(item)
    return out


def _filter_flow2api_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for c in cookies:
        dom = c.get("domain", "").lower().lstrip(".")
        if (
            dom == "google.com"
            or dom.endswith(".google.com")
            or dom == "labs.google"
            or dom.endswith(".labs.google")
            or dom.endswith(".googleusercontent.com")
        ):
            kept.append(c)
    return kept


def _has_flowmusic_session_cookie(cookies: list[dict[str, Any]] | None) -> bool:
    return any(str(c.get("name", "")).startswith("sb-sb-auth-token.") for c in (cookies or []))


def _collect_flowmusic_cookies_headed_offscreen(chrome: str, profile_dir: str, proxy: str = "") -> list[dict[str, Any]]:
    """无头模式经常完不成 FlowMusic 的 Google 静默登录，改用屏幕外有头窗口补采会话 Cookie。"""
    port = _pick_free_port()
    cmd = [
        chrome,
        f"--user-data-dir={profile_dir}",
        f"--remote-debugging-port={port}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-mode",
        "--window-position=-2400,-2400",
        "--window-size=1200,900",
        FLOWMUSIC_URL,
    ]
    if proxy:
        cmd.insert(-1, f"--proxy-server={proxy}")
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _wait_cdp_ws_url(port, timeout=15.0, proc=proc)
        time.sleep(4.0)
        return _wait_flowmusic_session_cookies(port, timeout=18.0)
    finally:
        try:
            _cdp_close_browser(port)
        except Exception:
            pass
        try:
            proc.wait(timeout=4)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def _wait_flowmusic_session_cookies(port: int, timeout: float = 18.0) -> list[dict[str, Any]]:
    """无头打开 flowmusic.app 后轮询，直到采到 sb-sb-auth-token 或超时。"""
    deadline = time.time() + max(1.0, timeout)
    latest: list[dict[str, Any]] = []
    while True:
        latest = _normalize_chrome_cookies(_cdp_collect_cookies(port))
        if _has_flowmusic_session_cookie(latest) or time.time() >= deadline:
            return latest
        time.sleep(1.5)


def _filter_flowmusic_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for c in cookies:
        dom = c.get("domain", "").lower().lstrip(".")
        if dom == "flowmusic.app" or dom.endswith(".flowmusic.app"):
            kept.append(c)
    return kept


# ==================== 账号中心管理器 ====================


class AccountSyncManager:
    def __init__(
        self,
        manager_dir: str,
        workspace_dir: str,
        default_proxy_url: str,
        admin_token_getter: Callable[[str], str],
        on_after_sync: Callable[[], None] | None = None,
        on_event: Callable[[str, str], None] | None = None,
        account_cache_getter: Callable[[], dict[str, dict[str, Any]]] | None = None,
    ) -> None:
        self.manager_dir = manager_dir
        self.workspace_dir = workspace_dir
        self.default_proxy_url = default_proxy_url
        self.admin_token_getter = admin_token_getter
        self.on_after_sync = on_after_sync
        self.on_event = on_event
        self.account_cache_getter = account_cache_getter
        self.store_path = os.path.join(manager_dir, "account-profiles.json")
        self.profiles_root = os.path.join(manager_dir, "profiles")
        self._lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._accounts: list[dict[str, Any]] = []
        self._headed: dict[str, dict[str, Any]] = {}  # email -> {proc, port, started_at}
        self._healing = False
        self._load()

    def _emit_event(self, message: str, level: str = "INFO") -> None:
        if self.on_event:
            try:
                self.on_event(message, level)
            except Exception:
                pass

    def _get_target_cooldown_until(self, acc: dict[str, Any], target: str) -> float:
        cd_map = acc.get("cooldowns")
        if isinstance(cd_map, dict) and target in cd_map:
            return float(cd_map.get(target) or 0)
        return float(acc.get("cooldown_until") or 0)

    def _max_cooldown_until(self, acc: dict[str, Any]) -> float:
        vals = [float(acc.get("cooldown_until") or 0)]
        cd_map = acc.get("cooldowns")
        if isinstance(cd_map, dict):
            vals.extend(float(v or 0) for v in cd_map.values())
        return max(vals) if vals else 0.0

    def _load(self) -> None:
        if os.path.isfile(self.store_path):
            try:
                with open(self.store_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    changed = False
                    for acc in data:
                        if not isinstance(acc, dict):
                            continue
                        for flag_key in _GATEWAY_SYNC_FLAGS.values():
                            if flag_key not in acc:
                                acc[flag_key] = True
                                changed = True
                    self._accounts = data
                    if changed:
                        self._save()
                    return
            except Exception:
                pass
        self._accounts = []
        self._seed_existing_emails()

    def _seed_existing_emails(self) -> None:
        """首次启动时自动发现已有网关数据库中的邮箱（不读取任何密码/Cookie）。"""
        seen: dict[str, dict[str, bool]] = {}
        f2_db = gateway_path(self.workspace_dir, "Flow2API", "data", "flow.db")
        if os.path.isfile(f2_db):
            try:
                conn = sqlite3.connect(f2_db, timeout=3)
                try:
                    for (em,) in conn.execute("SELECT email FROM tokens WHERE email IS NOT NULL AND email != ''"):
                        e = str(em).strip().lower()
                        if "@" in e and not e.endswith("@flow.local"):
                            seen.setdefault(e, {"flow2api": False, "flowmusic2api": False})["flow2api"] = True
                finally:
                    conn.close()
            except Exception:
                pass
        fm_db = gateway_path(self.workspace_dir, "FlowMusic2API", "data", "flowmusic2api.db")
        if os.path.isfile(fm_db):
            try:
                conn = sqlite3.connect(fm_db, timeout=3)
                try:
                    for (em,) in conn.execute("SELECT email FROM accounts WHERE email IS NOT NULL AND email != ''"):
                        e = str(em).strip().lower()
                        if "@" in e:
                            seen.setdefault(e, {"flow2api": False, "flowmusic2api": False})["flowmusic2api"] = True
                finally:
                    conn.close()
            except Exception:
                pass
        if seen:
            for em, flags in sorted(seen.items()):
                self._accounts.append({
                    "email": em,
                    "profile_dir": _safe_profile_dirname(em),
                    "sync_aistudio2api": True,
                    "sync_gemini2api": True,
                    "sync_flow2api": flags["flow2api"],
                    "sync_flowmusic2api": flags["flowmusic2api"],
                    "auto_heal": True,
                    "proxy_url": "",
                    "last_sync_at": 0,
                    "last_status": "idle",
                    "last_message": "待首次浏览器登录建立独立 Profile",
                    "cooldown_until": 0,
                })
            self._save()

    def _save(self) -> None:
        try:
            with open(self.store_path, "w", encoding="utf-8") as f:
                json.dump(self._accounts, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def _find(self, email: str) -> dict[str, Any] | None:
        key = email.strip().lower()
        for acc in self._accounts:
            if acc.get("email", "").lower() == key:
                return acc
        return None

    def _is_headed_alive(self, email: str, check_cdp: bool = False) -> tuple[bool, int]:
        info = self._headed.get(email.lower())
        if not info:
            return False, 0
        proc = info.get("proc")
        port = int(info.get("port") or 0)
        if proc is not None and proc.poll() is None:
            if not check_cdp or _is_cdp_port_ready(port):
                return True, port
            # 窗口刚关闭但进程仍在收尾，稍等其退出避免锁冲突
            try:
                proc.wait(timeout=2.5)
            except Exception:
                pass
        self._headed.pop(email.lower(), None)
        return False, 0

    def _fetch_real_tiers(self) -> dict[str, str]:
        """从 AIStudio2API / Gemini2API 实时读取各 Google 账号的真实订阅等级。"""
        tiers: dict[str, str] = {}
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        sources = (
            ("Gemini2API", 8007, "email", "tier"),
            ("AIStudio2API", 2048, "label", "benefit_tier"),
        )
        for folder, port, email_key, tier_key in sources:
            try:
                ck = self._go_gateway_auth_cookie(folder, port)
                headers = {"Cookie": ck} if ck else {}
                req = urllib.request.Request(f"http://127.0.0.1:{port}/api/accounts", headers=headers, method="GET")
                with opener.open(req, timeout=2.0) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                accs = data.get("accounts") if isinstance(data, dict) else (data if isinstance(data, list) else [])
                for a in accs or []:
                    if not isinstance(a, dict):
                        continue
                    em = str(a.get(email_key) or a.get("email") or "").strip().lower()
                    raw_t = str(a.get(tier_key) or a.get("tier") or "").strip()
                    if not em or not raw_t:
                        continue
                    low = raw_t.lower()
                    if "ultra" in low:
                        lbl = "Ultra"
                    elif "pro" in low or "advanced" in low:
                        lbl = "Pro"
                    elif "plus" in low:
                        lbl = "Plus"
                    elif "free" in low:
                        lbl = "Free"
                    else:
                        lbl = raw_t[:12]
                    if em not in tiers or tiers[em] == "Free":
                        tiers[em] = lbl
            except Exception:
                continue
        return tiers

    def _build_live_gateways(
        self,
        email: str,
        acc: dict[str, Any],
        acc_cache: dict[str, dict[str, Any]],
        now: float | None = None,
    ) -> tuple[dict[str, dict[str, Any]], str]:
        """复用主界面 _ACCOUNT_CACHE 构造单账号五端实时状态，并融合按网关同步结果、上次成功与下次可重试时间。"""
        el = email.strip().lower()
        now_ts = float(now if now is not None else time.time())
        gw_sync_map = acc.get("gateway_sync") if isinstance(acc.get("gateway_sync"), dict) else {}
        fail_map = acc.get("heal_failures") if isinstance(acc.get("heal_failures"), dict) else {}
        paused_set = set(acc.get("heal_paused_targets") or [])
        gateways: dict[str, dict[str, Any]] = {}
        checked_states: list[str] = []
        for sid in GATEWAY_TARGETS:
            flag_key = _GATEWAY_SYNC_FLAGS[sid]
            enabled = bool(acc.get(flag_key, True))
            svc_info = acc_cache.get(sid) or {}
            svc_state = str(svc_info.get("state") or "offline")
            per_acc = svc_info.get("per_account") if isinstance(svc_info.get("per_account"), dict) else {}
            if svc_state == "offline":
                entry: dict[str, Any] = {"state": "offline", "label": "网关未运行"}
            elif el in per_acc and isinstance(per_acc[el], dict):
                entry = {
                    "state": str(per_acc[el].get("state") or "ok"),
                    "label": str(per_acc[el].get("label") or "正常"),
                }
            elif per_acc:
                entry = {"state": "missing", "label": "未导入"}
            else:
                entry = {"state": svc_state, "label": str(svc_info.get("summary") or "未知")}

            rec = gw_sync_map.get(sid) if isinstance(gw_sync_map.get(sid), dict) else {}
            cd_until = self._get_target_cooldown_until(acc, sid)
            retry_left_sec = max(0, int(cd_until - now_ts))
            next_retry_at = int(cd_until) if retry_left_sec > 0 else 0
            entry.update({
                "enabled": enabled,
                "sync_status": str(rec.get("status") or "idle"),
                "sync_outcome": str(rec.get("outcome") or "idle"),
                "sync_message": str(rec.get("message") or ""),
                "last_sync_at": int(rec.get("last_sync_at") or 0),
                "last_success_at": int(rec.get("last_success_at") or 0),
                "next_retry_at": next_retry_at,
                "retry_left_sec": retry_left_sec,
                "heal_failures": int(fail_map.get(sid) or 0),
                "heal_paused": sid in paused_set,
            })
            gateways[sid] = entry
            if enabled:
                checked_states.append(str(entry["state"]))

        if not checked_states or all(s == "offline" for s in checked_states):
            live_status = "offline"
        elif any(s == "err" for s in checked_states):
            live_status = "err"
        elif any(s in ("warn", "missing") for s in checked_states):
            live_status = "warn"
        else:
            live_status = "ok"
        return gateways, live_status

    def list_emails(self) -> list[str]:
        """轻量读取已登记账号邮箱列表（不做 HTTP 探测或查找 Chrome）。"""
        with self._lock:
            return [str(acc.get("email") or "").strip().lower() for acc in self._accounts if acc.get("email")]

    def list_state(self) -> dict[str, Any]:
        chrome_path = find_system_chrome()
        now = time.time()
        real_tiers = self._fetch_real_tiers()
        acc_cache = self.account_cache_getter() if self.account_cache_getter else {}
        items: list[dict[str, Any]] = []
        with self._lock:
            for acc in self._accounts:
                em = acc["email"]
                pdir = os.path.join(self.profiles_root, acc["profile_dir"])
                alive, _ = self._is_headed_alive(em)
                max_cd = self._max_cooldown_until(acc)
                cd_left = max(0, int(max_cd - now))
                gateways, live_status = self._build_live_gateways(em, acc, acc_cache, now=now)
                failed_targets = [
                    sid for sid in GATEWAY_TARGETS
                    if gateways[sid]["enabled"] and gateways[sid]["sync_status"] == "err"
                ]
                gw_success_times = [int(gateways[sid].get("last_success_at") or 0) for sid in GATEWAY_TARGETS]
                last_success_at = max(gw_success_times) if gw_success_times else 0
                if last_success_at == 0 and str(acc.get("last_status") or "") == "ok":
                    last_success_at = int(acc.get("last_sync_at") or 0)
                items.append({
                    "email": em,
                    "tier": real_tiers.get(em.lower(), ""),
                    "sync_aistudio2api": bool(acc.get("sync_aistudio2api", True)),
                    "sync_gemini2api": bool(acc.get("sync_gemini2api", True)),
                    "sync_flow2api": bool(acc.get("sync_flow2api", True)),
                    "sync_flowmusic2api": bool(acc.get("sync_flowmusic2api", True)),
                    "sync_vids2api": bool(acc.get("sync_vids2api", True)),
                    "auto_heal": bool(acc.get("auto_heal", True)),
                    "proxy_url": str(acc.get("proxy_url") or ""),
                    "profile_ready": os.path.isdir(pdir) and bool(os.listdir(pdir)) if os.path.isdir(pdir) else False,
                    "browser_open": alive,
                    "last_sync_at": int(acc.get("last_sync_at") or 0),
                    "last_success_at": last_success_at,
                    "last_status": str(acc.get("last_status") or "idle"),
                    "last_message": str(acc.get("last_message") or ""),
                    "cooldown_left_min": (cd_left + 59) // 60 if cd_left > 0 else 0,
                    "next_retry_at": int(max_cd) if cd_left > 0 else 0,
                    "heal_paused_targets": list(acc.get("heal_paused_targets") or []),
                    "failed_targets": failed_targets,
                    "gateways": gateways,
                    "live_status": live_status,
                })
        return {
            "chrome_available": bool(chrome_path),
            "chrome_path": chrome_path,
            "default_proxy": self.default_proxy_url,
            "healing": self._healing,
            "accounts": items,
        }

    @staticmethod
    def normalize_targets(targets: Any) -> set[str] | None:
        """将外部传入的 targets（list/set/tuple/逗号分隔串）规范化为合法网关集合；None 表示未限定。"""
        if targets is None:
            return None
        raw_items: list[str]
        if isinstance(targets, str):
            raw_items = [x.strip().lower() for x in targets.split(",") if x.strip()]
        elif isinstance(targets, (list, tuple, set)):
            raw_items = [str(x).strip().lower() for x in targets if str(x).strip()]
        else:
            return set()
        valid = set(GATEWAY_TARGETS)
        return {item for item in raw_items if item in valid}

    def get_failed_targets(self, email: str) -> list[str]:
        """返回该账号当前已启用且最近一次同步失败的网关 ID 列表（供局部重试使用）。"""
        key = email.strip().lower()
        with self._lock:
            acc = self._find(key)
            if not acc:
                return []
            gw_sync_map = acc.get("gateway_sync") if isinstance(acc.get("gateway_sync"), dict) else {}
            failed: list[str] = []
            for sid in GATEWAY_TARGETS:
                if not bool(acc.get(_GATEWAY_SYNC_FLAGS[sid], True)):
                    continue
                rec = gw_sync_map.get(sid)
                if isinstance(rec, dict) and str(rec.get("status") or "") == "err":
                    failed.append(sid)
            return failed

    def retry_failed_targets(
        self,
        email: str,
        targets: list[str] | set[str] | tuple[str, ...] | str | None = None,
    ) -> tuple[bool, str]:
        """局部重试：仅重试失败项（或调用方指定的失败网关子集），绝不触碰已成功的网关。"""
        key = email.strip().lower()
        with self._lock:
            acc = self._find(key)
            if not acc:
                return False, f"未找到账号 {key}"
            enabled_set = {sid for sid in GATEWAY_TARGETS if bool(acc.get(_GATEWAY_SYNC_FLAGS[sid], True))}
        if targets is not None:
            requested = self.normalize_targets(targets) or set()
            chosen = requested & enabled_set & set(self.get_failed_targets(key))
            if not chosen:
                return False, f"{key} 未指定有效的已启用失败网关"
        else:
            failed = self.get_failed_targets(key)
            chosen = set(failed) & enabled_set
            if not chosen:
                return False, f"{key} 当前没有待重试的失败网关"
        return self.sync_account(key, is_auto_heal=False, only_targets=chosen)

    def upsert_account(self, payload: dict[str, Any]) -> tuple[bool, str]:
        email = str(payload.get("email") or "").strip().lower()
        if not email or "@" not in email:
            return False, "请输入有效的 Google 邮箱地址"
        with self._lock:
            acc = self._find(email)
            if acc is None:
                acc = {
                    "email": email,
                    "profile_dir": _safe_profile_dirname(email),
                    "sync_aistudio2api": bool(payload.get("sync_aistudio2api", True)),
                    "sync_gemini2api": bool(payload.get("sync_gemini2api", True)),
                    "sync_flow2api": bool(payload.get("sync_flow2api", True)),
                    "sync_flowmusic2api": bool(payload.get("sync_flowmusic2api", True)),
                    "sync_vids2api": bool(payload.get("sync_vids2api", True)),
                    "auto_heal": bool(payload.get("auto_heal", True)),
                    "proxy_url": str(payload.get("proxy_url") or "").strip(),
                    "last_sync_at": 0,
                    "last_status": "idle",
                    "last_message": "已创建，请点击「登录」打开浏览器登录一次",
                    "cooldown_until": 0,
                }
                self._accounts.append(acc)
                msg = f"已添加账号 {email}"
            else:
                if "sync_aistudio2api" in payload:
                    acc["sync_aistudio2api"] = bool(payload["sync_aistudio2api"])
                if "sync_gemini2api" in payload:
                    acc["sync_gemini2api"] = bool(payload["sync_gemini2api"])
                if "sync_flow2api" in payload:
                    acc["sync_flow2api"] = bool(payload["sync_flow2api"])
                if "sync_flowmusic2api" in payload:
                    acc["sync_flowmusic2api"] = bool(payload["sync_flowmusic2api"])
                if "sync_vids2api" in payload:
                    acc["sync_vids2api"] = bool(payload["sync_vids2api"])
                if "auto_heal" in payload:
                    acc["auto_heal"] = bool(payload["auto_heal"])
                if "proxy_url" in payload:
                    acc["proxy_url"] = str(payload["proxy_url"] or "").strip()
                msg = f"已更新账号 {email} 配置"
            self._save()
        return True, msg

    def delete_account(self, email: str, remove_profile: bool = False) -> tuple[bool, str]:
        key = email.strip().lower()
        with self._lock:
            acc = self._find(key)
            if not acc:
                return False, "账号不存在"
            self._accounts = [a for a in self._accounts if a["email"].lower() != key]
            self._save()
        info = self._headed.pop(key, None)
        if info and info.get("proc") and info["proc"].poll() is None:
            try:
                info["proc"].terminate()
            except Exception:
                pass
        if remove_profile:
            pdir = os.path.join(self.profiles_root, acc["profile_dir"])
            shutil.rmtree(pdir, ignore_errors=True)
        return True, f"已移除账号 {key}"

    def open_login_browser(self, email: str) -> tuple[bool, str]:
        chrome = find_system_chrome()
        if not chrome:
            return False, "未检测到本机 Chrome 或 Edge 浏览器"
        key = email.strip().lower()
        with self._lock:
            acc = self._find(key)
            if not acc:
                return False, f"未找到账号 {key}"
            pdir = os.path.join(self.profiles_root, acc["profile_dir"])
            proxy = str(acc.get("proxy_url") or "").strip() or self.default_proxy_url
            urls: list[str] = []
            if acc.get("sync_flow2api", True):
                urls.append(FLOW_URL)
            if acc.get("sync_flowmusic2api", True):
                urls.append(FLOWMUSIC_URL)
            if acc.get("sync_vids2api", True):
                urls.append(VIDS_URL)
            if not urls:
                urls = [FLOW_URL]

        alive, port = self._is_headed_alive(key)
        if alive:
            return True, f"{key} 的独立登录浏览器已在运行（端口 :{port}），登录完成后直接点「同步」即可"

        os.makedirs(pdir, exist_ok=True)
        port = _pick_free_port()
        cmd = [
            chrome,
            f"--user-data-dir={pdir}",
            f"--remote-debugging-port={port}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-mode",
        ]
        if proxy:
            cmd.append(f"--proxy-server={proxy}")
        cmd.extend(urls)
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._headed[key] = {"proc": proc, "port": port, "started_at": time.time()}
            return True, f"已为 {key} 打开独立 Chrome 窗口，完成 Google / FlowMusic 登录后点「同步」即可"
        except Exception as e:
            return False, f"启动 Chrome 失败: {e}"

    def _get_flow2api_plugin_token(self) -> str:
        f2_db = gateway_path(self.workspace_dir, "Flow2API", "data", "flow.db")
        if not os.path.isfile(f2_db):
            return ""
        try:
            conn = sqlite3.connect(f2_db, timeout=3)
            try:
                row = conn.execute("SELECT connection_token FROM plugin_config LIMIT 1").fetchone()
                if row and row[0]:
                    return str(row[0]).strip()
            finally:
                conn.close()
        except Exception:
            pass
        return ""

    def _push_to_flow2api(self, email: str, cookies: list[dict[str, Any]]) -> tuple[bool, str]:
        f2_cookies = _filter_flow2api_cookies(cookies)
        if not f2_cookies:
            return False, "Flow2API: 未读取到 Google/Flow Cookie"
        conn_token = self._get_flow2api_plugin_token()
        if not conn_token:
            return False, "Flow2API: 未读取到 plugin_config.connection_token"

        payload = {
            "google_cookies": json.dumps(f2_cookies, ensure_ascii=False),
            "login_account": email,
            "protocol_mode": "protocol",
        }
        req = urllib.request.Request(
            "http://127.0.0.1:8009/api/plugin/update-token",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {conn_token}",
            },
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return True, f"Flow2API: {data.get('message') or '已同步'}"
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")[:180]
            return False, f"Flow2API 失败({e.code}): {err_body}"
        except Exception as e:
            return False, f"Flow2API 请求异常: {e}"

    def _is_cached_gateway_account_healthy(self, service_id: str, email: str) -> bool:
        """基于 _ACCOUNT_CACHE 实时探测结果判断 AIStudio2API / Gemini2API 账号是否健康且未临期。"""
        if not self.account_cache_getter:
            return False
        try:
            cache = self.account_cache_getter() or {}
            svc = cache.get(service_id) or {}
            per_acc = svc.get("per_account")
            if not isinstance(per_acc, dict):
                return False
            entry = per_acc.get(email.strip().lower())
            return isinstance(entry, dict) and str(entry.get("state") or "").lower() == "ok"
        except Exception:
            return False

    def _is_flow2api_account_healthy(self, email: str) -> bool:
        """检查 Flow2API 数据库中该账号是否在线、未封禁、AT 未过期且最近刷新正常。"""
        f2_db = gateway_path(self.workspace_dir, "Flow2API", "data", "flow.db")
        if not os.path.isfile(f2_db):
            return False
        try:
            conn = sqlite3.connect(f2_db, timeout=3)
            try:
                conn.row_factory = sqlite3.Row
                cols = {c[1] for c in conn.execute("PRAGMA table_info(tokens)").fetchall()}
                ref_col = "last_st_refresh_result" if "last_st_refresh_result" in cols else "'' AS last_st_refresh_result"
                ban_col = "ban_reason" if "ban_reason" in cols else "'' AS ban_reason"
                row = conn.execute(
                    f"SELECT is_active, at, at_expires, {ref_col}, {ban_col} FROM tokens WHERE LOWER(email) = ? LIMIT 1",
                    (email.strip().lower(),),
                ).fetchone()
            finally:
                conn.close()
            if not row or not row["is_active"]:
                return False
            if str(row["ban_reason"] or "").strip():
                return False
            if not str(row["at"] or "").strip():
                return False
            ref_res = str(row["last_st_refresh_result"] or "").strip().lower()
            if ref_res and ("success" not in ref_res) and (ref_res != "ok"):
                return False
            raw_exp = str(row["at_expires"] or "").strip()
            if not raw_exp:
                return False
            from datetime import UTC, datetime
            s_clean = re.sub(r"\s*\+0000\s*UTC$", "+00:00", raw_exp)
            if s_clean.endswith("Z"):
                s_clean = s_clean[:-1] + "+00:00"
            s_clean = re.sub(r"\.(\d{6})\d+", r".\1", s_clean)
            dt = datetime.fromisoformat(s_clean)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.timestamp() > time.time() + 60
        except Exception:
            return False

    _ADMIN_PROXY_PORTS: dict[str, tuple[int, int]] = {
        "flow2api": (8009, 18991),
        "flowmusic2api": (8008, 18992),
        "vids2api": (8687, 18993),
    }

    def _open_with_admin_proxy_retry(
        self,
        service_id: str,
        path: str,
        headers: dict[str, str],
        opener: urllib.request.OpenerDirector,
        method: str = "GET",
        data: bytes | None = None,
        timeout: float = 15.0,
    ) -> bytes:
        """直连网关后台 API；若因重启导致缓存的管理员 Token 返回 401，自动经本机免密代理静默重登并刷新 Token。"""
        direct_port, proxy_port = self._ADMIN_PROXY_PORTS[service_id]
        req = urllib.request.Request(
            f"http://127.0.0.1:{direct_port}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code != 401:
                raise
            proxy_headers = {k: v for k, v in headers.items() if k.lower() != "authorization"}
            proxy_req = urllib.request.Request(
                f"http://127.0.0.1:{proxy_port}{path}",
                data=data,
                headers=proxy_headers,
                method=method,
            )
            try:
                with opener.open(proxy_req, timeout=timeout) as resp:
                    body = resp.read()
            except Exception:
                raise e
            fresh = self.admin_token_getter(service_id) if self.admin_token_getter else ""
            if fresh:
                headers["Authorization"] = f"Bearer {fresh}"
            return body

    def _try_flow2api_protocol_refresh(self, email: str) -> tuple[bool, str]:
        """优先调用 Flow2API 自带纯 HTTP 协议刷新（POST /api/tokens/{id}/refresh-at），避免无故拉起 Chrome。"""
        admin_token = self.admin_token_getter("flow2api") if self.admin_token_getter else ""
        if not admin_token:
            return False, "Flow2API: 无法获取管理员 Token"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {admin_token}",
        }
        tid: int | None = None
        try:
            raw_rows = self._open_with_admin_proxy_retry(
                "flow2api", "/api/tokens", headers, opener, method="GET", timeout=10.0
            )
            rows = json.loads(raw_rows.decode("utf-8", errors="replace"))
            items = rows.get("tokens") if isinstance(rows, dict) else rows
            if isinstance(items, list):
                for item in items:
                    if str(item.get("email") or "").strip().lower() == email.strip().lower():
                        tid = int(item["id"])
                        break
        except Exception as e:
            return False, f"Flow2API 查询账号失败: {e}"
        if tid is None:
            return False, "Flow2API: 账号尚未导入"
        try:
            raw_body = self._open_with_admin_proxy_retry(
                "flow2api", f"/api/tokens/{tid}/refresh-at", headers, opener, method="POST", data=b"{}", timeout=30.0
            )
            body_txt = raw_body.decode("utf-8", errors="replace")
            try:
                res_obj = json.loads(body_txt) if body_txt.strip() else {}
            except Exception:
                res_obj = {}
            if isinstance(res_obj, dict) and (res_obj.get("error") or res_obj.get("success") is False):
                return False, f"Flow2API 协议续签失败: {res_obj.get('error') or res_obj.get('message') or body_txt[:120]}"
            try:
                self._open_with_admin_proxy_retry(
                    "flow2api", f"/api/tokens/{tid}/refresh-credits", headers, opener, method="POST", data=b"{}", timeout=15.0
                )
            except Exception:
                pass
            return True, f"Flow2API: 后台协议续签成功 ({email})"
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")[:160]
            return False, f"Flow2API 协议续签失败({e.code}): {err_body}"
        except Exception as e:
            return False, f"Flow2API 协议续签异常: {e}"

    def _is_flowmusic_account_healthy(self, email: str) -> bool:
        """检查 FlowMusic2API 数据库中该账号是否在线、AT 未过期且最近刷新正常。"""
        fm_db = gateway_path(self.workspace_dir, "FlowMusic2API", "data", "flowmusic2api.db")
        if not os.path.isfile(fm_db):
            return False
        try:
            conn = sqlite3.connect(fm_db, timeout=3)
            try:
                conn.row_factory = sqlite3.Row
                cols = {c[1] for c in conn.execute("PRAGMA table_info(accounts)").fetchall()}
                ref_col = "last_refresh_result" if "last_refresh_result" in cols else "'' AS last_refresh_result"
                row = conn.execute(
                    f"SELECT is_active, at_expires, {ref_col} FROM accounts WHERE LOWER(email) = ? LIMIT 1",
                    (email.strip().lower(),),
                ).fetchone()
            finally:
                conn.close()
            if not row or not row["is_active"]:
                return False
            ref_res = str(row["last_refresh_result"] or "").strip().lower()
            if ref_res and ("success" not in ref_res) and (ref_res != "ok"):
                return False
            raw_exp = str(row["at_expires"] or "").strip()
            if not raw_exp:
                return False
            from datetime import UTC, datetime
            s_clean = re.sub(r"\s*\+0000\s*UTC$", "+00:00", raw_exp)
            if s_clean.endswith("Z"):
                s_clean = s_clean[:-1] + "+00:00"
            s_clean = re.sub(r"\.(\d{6})\d+", r".\1", s_clean)
            dt = datetime.fromisoformat(s_clean)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.timestamp() > time.time() + 60
        except Exception:
            return False

    def _try_flowmusic_protocol_refresh(self, email: str) -> tuple[bool, str]:
        """优先调用 FlowMusic2API 自带协议刷新（使用 DB 中最新 Supabase refresh_token，不启动浏览器避免冲突）。"""
        admin_token = self.admin_token_getter("flowmusic2api")
        if not admin_token:
            return False, "FlowMusic2API: 无法获取管理员 Token"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {admin_token}",
        }
        tid: int | None = None
        try:
            raw_rows = self._open_with_admin_proxy_retry(
                "flowmusic2api", "/api/tokens", headers, opener, method="GET", timeout=10.0
            )
            rows = json.loads(raw_rows.decode("utf-8", errors="replace"))
            if isinstance(rows, list):
                for item in rows:
                    if str(item.get("email") or "").strip().lower() == email.strip().lower():
                        tid = int(item["id"])
                        break
        except Exception as e:
            return False, f"FlowMusic2API 查询账号失败: {e}"
        if tid is None:
            return False, "FlowMusic2API: 账号尚未导入"
        try:
            raw_body = self._open_with_admin_proxy_retry(
                "flowmusic2api", f"/api/tokens/{tid}/refresh-at", headers, opener, method="POST", data=b"{}", timeout=25.0
            )
            body_txt = raw_body.decode("utf-8", errors="replace")
            try:
                res_obj = json.loads(body_txt) if body_txt.strip() else {}
            except Exception:
                res_obj = {}
            if isinstance(res_obj, dict) and (res_obj.get("error") or res_obj.get("success") is False):
                return False, f"FlowMusic2API 协议续签失败: {res_obj.get('error') or res_obj.get('detail') or res_obj.get('message') or body_txt[:120]}"
            try:
                self._open_with_admin_proxy_retry(
                    "flowmusic2api", f"/api/tokens/{tid}/refresh-credits", headers, opener, method="POST", data=b"{}", timeout=15.0
                )
            except Exception:
                pass
            if not self._is_flowmusic_account_healthy(email):
                return False, f"FlowMusic2API 协议续签后账号仍未恢复 ({email})"
            return True, f"FlowMusic2API: 后台协议续签成功 ({email})"
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")[:160]
            return False, f"FlowMusic2API 协议续签失败({e.code}): {err_body}"
        except Exception as e:
            return False, f"FlowMusic2API 协议续签异常: {e}"

    def _push_to_flowmusic2api(self, email: str, cookies: list[dict[str, Any]]) -> tuple[bool, str]:
        fm_cookies = _filter_flowmusic_cookies(cookies)
        has_sb = any(str(c.get("name", "")).startswith("sb-sb-auth-token.") for c in fm_cookies)
        if not has_sb:
            if self._is_flowmusic_account_healthy(email):
                return True, "FlowMusic2API: 后台协议保活正常（无需浏览器覆盖）"
            return False, "FlowMusic2API: 未检测到 sb-sb-auth-token.*（请先在浏览器打开 flowmusic.app 登录）"

        admin_token = self.admin_token_getter("flowmusic2api")
        if not admin_token:
            return False, "FlowMusic2API: 无法获取管理员 Token"

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {admin_token}",
        }
        existing_id: int | None = None
        try:
            raw_rows = self._open_with_admin_proxy_retry(
                "flowmusic2api", "/api/tokens", headers, opener, method="GET", timeout=10.0
            )
            rows = json.loads(raw_rows.decode("utf-8", errors="replace"))
            if isinstance(rows, list):
                for item in rows:
                    if str(item.get("email") or "").strip().lower() == email:
                        existing_id = int(item["id"])
                        break
        except Exception as e:
            return False, f"FlowMusic2API 查询账号列表失败: {e}"

        body = json.dumps({
            "email": email,
            "google_cookies": json.dumps(fm_cookies, ensure_ascii=False),
            "auto_refresh_enabled": True,
        }).encode("utf-8")

        try:
            if existing_id is not None:
                path = f"/api/tokens/{existing_id}"
                method = "PUT"
            else:
                path = "/api/tokens"
                method = "POST"
            raw_res = self._open_with_admin_proxy_retry(
                "flowmusic2api", path, headers, opener, method=method, data=body, timeout=20.0
            )
            res_data = json.loads(raw_res.decode("utf-8", errors="replace"))
            tid = existing_id or (res_data.get("id") if isinstance(res_data, dict) else None)
            if tid:
                # 触发一次立即刷新激活 Bearer 并拉取最新余额
                for suffix in ("refresh-at", "refresh-credits"):
                    try:
                        self._open_with_admin_proxy_retry(
                            "flowmusic2api",
                            f"/api/tokens/{tid}/{suffix}",
                            headers,
                            opener,
                            method="POST",
                            data=b"{}",
                            timeout=20.0,
                        )
                    except Exception:
                        pass
            if not self._is_flowmusic_account_healthy(email):
                return False, f"FlowMusic2API: Cookie 已写入但账号仍未恢复 ({email})"
            act = "已更新" if existing_id is not None else "已新增"
            return True, f"FlowMusic2API: {act}并刷新 ({email})"
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")[:180]
            return False, f"FlowMusic2API 失败({e.code}): {err_body}"
        except Exception as e:
            return False, f"FlowMusic2API 请求异常: {e}"

    def _go_gateway_auth_cookie(self, folder: str, port: int) -> str:
        """若 AIStudio2API / Gemini2API 开启了后台密码，则静默登录拿 Session Cookie。"""
        env_path = gateway_path(self.workspace_dir, folder, ".env")
        env_map: dict[str, str] = {}
        if os.path.isfile(env_path):
            try:
                with open(env_path, "r", encoding="utf-8") as f:
                    for raw in f:
                        line = raw.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        k, v = line.split("=", 1)
                        env_map[k.strip()] = v.strip().strip('"').strip("'")
            except OSError:
                pass
        if env_map.get("ADMIN_AUTH_ENABLED", "false").lower() != "true":
            return ""
        username = env_map.get("ADMIN_USERNAME") or "admin"
        password = env_map.get("ADMIN_PASSWORD") or ""
        if not password:
            return ""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for login_path in ("/api/auth/login", "/api/login"):
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{login_path}",
                    data=json.dumps({"username": username, "password": password}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req, timeout=8) as resp:
                    cookies = [sc.split(";", 1)[0].strip() for sc in (resp.headers.get_all("Set-Cookie") or []) if sc]
                    if cookies:
                        return "; ".join(cookies)
            except Exception:
                continue
        return ""

    def _poll_go_import_task(self, port: int, task_id: str, headers: dict[str, str], timeout: float = 25.0) -> tuple[bool, str]:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{port}/api/accounts/tasks", headers=headers, method="GET")
                with opener.open(req, timeout=8) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                tasks = data.get("tasks") if isinstance(data, dict) else (data if isinstance(data, list) else [])
                for t in tasks or []:
                    if str(t.get("id") or "") == task_id:
                        items = t.get("items") or []
                        if items:
                            st = str(items[0].get("state") or items[0].get("status") or "").lower()
                            if st in ("done", "completed", "success", "succeeded"):
                                return True, "导入成功"
                            if st in ("failed", "error"):
                                return False, str(items[0].get("error") or items[0].get("message") or "导入失败")
                        t_state = str(t.get("state") or t.get("status") or "").lower()
                        if t_state in ("done", "completed"):
                            return True, "导入成功"
                        if t_state in ("failed", "error"):
                            return False, str(t.get("error") or "导入失败")
            except Exception:
                pass
            time.sleep(0.8)
        return True, "已提交后台导入任务"

    def _push_to_aistudio2api(self, email: str, cookies: list[dict[str, Any]] | None, proxy: str) -> tuple[bool, str]:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        headers = {"Content-Type": "application/json"}
        ck = self._go_gateway_auth_cookie("AIStudio2API", 2048)
        if ck:
            headers["Cookie"] = ck

        # 1. 优先尝试原生本机 Chrome 导入（可获 400 天 DBSC 续签材料）
        try:
            req = urllib.request.Request("http://127.0.0.1:2048/api/accounts/import/chrome", headers=headers, method="GET")
            with opener.open(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            chrome_accounts = (
                (data.get("profiles") or data.get("accounts") or [])
                if isinstance(data, dict)
                else (data if isinstance(data, list) else [])
            )
            matched_id = ""
            for item in chrome_accounts or []:
                if str(item.get("email") or "").strip().lower() == email:
                    matched_id = str(item.get("id") or "")
                    break
            if matched_id:
                post_req = urllib.request.Request(
                    "http://127.0.0.1:2048/api/accounts/import/chrome",
                    data=json.dumps({
                        "accounts": [{"id": matched_id, "email": email}],
                        "proxy": proxy,
                    }).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with opener.open(post_req, timeout=15) as resp:
                    res = json.loads(resp.read().decode("utf-8", errors="replace"))
                tid = str((res.get("task") or res).get("id") or "")
                ok_t, msg_t = self._poll_go_import_task(2048, tid, headers) if tid else (True, "已导入")
                if ok_t:
                    return True, "AIStudio2API: 原生 Chrome 导入成功(长期续签)"
        except Exception:
            pass

        # 2. 回退：用独立 Profile 提取的 Google Cookie JSON 导入
        if not cookies:
            return False, "AIStudio2API: 本机默认 Chrome 未找到该号，且独立 Profile 尚未登录"
        g_cookies = _filter_flow2api_cookies(cookies)
        if not g_cookies:
            return False, "AIStudio2API: 未读取到 Google Cookie"
        try:
            post_req = urllib.request.Request(
                "http://127.0.0.1:2048/api/accounts/import/cookies",
                data=json.dumps({
                    "items": [{"email": email, "cookies": json.dumps(g_cookies, ensure_ascii=False), "auth_user": 0}],
                    "proxy": proxy,
                }).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with opener.open(post_req, timeout=15) as resp:
                res = json.loads(resp.read().decode("utf-8", errors="replace"))
            tid = str((res.get("task") or res).get("id") or "")
            ok_t, msg_t = self._poll_go_import_task(2048, tid, headers) if tid else (True, "已导入")
            return ok_t, f"AIStudio2API: {'独立环境 Cookie 导入成功' if ok_t else msg_t}"
        except urllib.error.HTTPError as e:
            return False, f"AIStudio2API 失败({e.code}): {e.read().decode('utf-8', errors='replace')[:140]}"
        except Exception as e:
            return False, f"AIStudio2API 异常: {e}"

    def _push_to_gemini2api(self, email: str, cookies: list[dict[str, Any]] | None, proxy: str) -> tuple[bool, str]:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        headers = {"Content-Type": "application/json"}
        ck = self._go_gateway_auth_cookie("Gemini2API", 8007)
        if ck:
            headers["Cookie"] = ck

        # 1. 优先尝试原生本机 Chrome 导入（可获 400 天 DBSC 续签材料）
        try:
            post_req = urllib.request.Request(
                "http://127.0.0.1:8007/api/accounts/import/chrome",
                data=json.dumps({"emails": [email], "proxy": proxy}).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with opener.open(post_req, timeout=15) as resp:
                res = json.loads(resp.read().decode("utf-8", errors="replace"))
            tid = str((res.get("task") or res).get("id") or "")
            ok_t, msg_t = self._poll_go_import_task(8007, tid, headers) if tid else (True, "已导入")
            if ok_t:
                return True, "Gemini2API: 原生 Chrome 导入成功(长期续签)"
        except Exception:
            pass

        # 2. 回退：用独立 Profile 提取的 Google Cookie JSON 导入
        if not cookies:
            return False, "Gemini2API: 本机默认 Chrome 未找到该号，且独立 Profile 尚未登录"
        g_cookies = _filter_flow2api_cookies(cookies)
        if not g_cookies:
            return False, "Gemini2API: 未读取到 Google Cookie"
        try:
            post_req = urllib.request.Request(
                "http://127.0.0.1:8007/api/accounts/import/cookie",
                data=json.dumps({
                    "cookies": json.dumps(g_cookies, ensure_ascii=False),
                    "proxy": proxy,
                    "accounts": [{"email": email, "auth_user": 0}],
                }).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with opener.open(post_req, timeout=15) as resp:
                res = json.loads(resp.read().decode("utf-8", errors="replace"))
            tid = str((res.get("task") or res).get("id") or "")
            ok_t, msg_t = self._poll_go_import_task(8007, tid, headers) if tid else (True, "已导入")
            return ok_t, f"Gemini2API: {'独立环境 Cookie 导入成功' if ok_t else msg_t}"
        except urllib.error.HTTPError as e:
            return False, f"Gemini2API 失败({e.code}): {e.read().decode('utf-8', errors='replace')[:140]}"
        except Exception as e:
            return False, f"Gemini2API 异常: {e}"

    def _discover_vids_editor_url(self, cookies: list[dict[str, Any]], proxy: str) -> str:
        """从 Google Vids 首页自动发现该账号已有的 Vids 文档编辑链接。"""
        cookie_hdr = "; ".join(
            f"{c['name']}={c['value']}"
            for c in cookies
            if c.get("name") and c.get("value") and ("google.com" in str(c.get("domain") or "").lower())
        )
        if not cookie_hdr:
            return ""
        handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(
            "https://docs.google.com/videos/?authuser=0",
            headers={
                "Cookie": cookie_hdr,
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            },
        )
        try:
            with opener.open(req, timeout=20) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            m = re.search(r"https://docs\.google\.com(/videos/(?:u/\d+/)?d/[A-Za-z0-9_-]+/edit)", html)
            if m:
                return f"https://docs.google.com{m.group(1)}"
            m2 = re.search(r"(/videos/(?:u/\d+/)?d/[A-Za-z0-9_-]+/edit)", html)
            if m2:
                return f"https://docs.google.com{m2.group(1)}"
            m3 = re.search(r'["\'](/videos/(?:u/\d+/)?d/[A-Za-z0-9_-]+)["\']', html)
            if m3:
                return f"https://docs.google.com{m3.group(1)}/edit"
        except Exception:
            pass
        return ""

    def _vids_account_exists(self, email: str) -> bool:
        db_p = gateway_path(self.workspace_dir, "Vids2API", "data", "vids2api.db")
        if not os.path.isfile(db_p):
            return False
        try:
            conn = sqlite3.connect(db_p, timeout=2)
            try:
                row = conn.execute("SELECT 1 FROM accounts WHERE LOWER(email) = ? LIMIT 1", (email.strip().lower(),)).fetchone()
                return bool(row)
            finally:
                conn.close()
        except Exception:
            return False

    def _is_vids2api_account_healthy(self, email: str) -> bool:
        """检查 Vids2API 数据库中该账号是否处于活跃且 ready（内置 HTTP Keepalive 保活正常），避免无故浏览器覆盖触发风控。"""
        db_p = gateway_path(self.workspace_dir, "Vids2API", "data", "vids2api.db")
        if not os.path.isfile(db_p):
            return False
        try:
            conn = sqlite3.connect(db_p, timeout=2)
            try:
                row = conn.execute(
                    "SELECT is_active, status FROM accounts WHERE LOWER(email) = ? LIMIT 1",
                    (email.strip().lower(),),
                ).fetchone()
                if not row:
                    return False
                return bool(row[0]) and str(row[1] or "").strip().lower() == "ready"
            finally:
                conn.close()
        except Exception:
            return False

    def _push_to_vids2api(
        self,
        email: str,
        cookies: list[dict[str, Any]],
        proxy: str = "",
        editor_url: str = "",
    ) -> tuple[bool, str]:
        """将 Google Cookie 推送到内置 Vids2API (:8687)——已存在账号自动替换 Cookie 续登，新账号自动发现 Vids 文档导入。"""
        allowed_domains = {"google.com", ".google.com", "docs.google.com", ".docs.google.com"}
        google_cookies: list[dict[str, Any]] = []
        for c in (cookies or []):
            cname = str(c.get("name") or "").strip()
            cval = str(c.get("value") or "")
            cdom = str(c.get("domain") or "").strip().lower()
            cpath = str(c.get("path") or "/")
            if not cname or not cval or cdom not in allowed_domains:
                continue
            is_secure = bool(c.get("secure", False)) or cname.startswith("__Secure-") or cname.startswith("__Host-")
            is_host_only = not cdom.startswith(".")
            if cname.startswith("__Host-") and (not is_host_only or cpath != "/"):
                continue
            exp_val = c.get("expirationDate")
            if not isinstance(exp_val, (int, float)):
                exp_val = c.get("expires")
            has_exp = isinstance(exp_val, (int, float)) and float(exp_val) > 0 and not bool(c.get("session", False))
            ck_item: dict[str, Any] = {
                "name": cname,
                "value": cval,
                "domain": cdom,
                "path": cpath,
                "secure": is_secure,
                "httpOnly": bool(c.get("httpOnly", False)),
                "hostOnly": is_host_only,
                "session": not has_exp,
            }
            if has_exp:
                ck_item["expirationDate"] = float(exp_val)
            google_cookies.append(ck_item)
        if not google_cookies:
            return False, "Vids2API: 未提取到 Google Cookie，请先完成登录"

        admin_token = self.admin_token_getter("vids2api") if self.admin_token_getter else ""
        if not admin_token:
            return False, "Vids2API: 未获取到后台管理员令牌（请确认 Vids2API 已启动）"

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        headers = {
            "Authorization": f"Bearer {admin_token}",
            "Content-Type": "application/json",
        }
        cookies_json = json.dumps(google_cookies, ensure_ascii=False)

        # 1. 查询已有账号列表，若已存在则走 replace-cookies 无感续登
        # 若 Vids2API 刚重启导致缓存的 admin_token 返回 401，通过本机免密代理 :18993 触发自动重登并刷新 token 后重试
        existing_id: int | None = None
        existing_active = True
        try:
            raw_data = self._open_with_admin_proxy_retry(
                "vids2api", "/api/accounts", headers, opener, method="GET", timeout=10.0
            )
            data = json.loads(raw_data.decode("utf-8", errors="replace"))
            for item in (data.get("data") or []):
                if str(item.get("email") or "").strip().lower() == email.lower():
                    existing_id = int(item["id"])
                    existing_active = bool(item.get("is_active", True))
                    break
        except Exception as e:
            return False, f"Vids2API: 连接 :8687 失败 ({e})"

        if existing_id is not None:
            try:
                body = json.dumps({"cookies": cookies_json}, ensure_ascii=False).encode("utf-8")
                self._open_with_admin_proxy_retry(
                    "vids2api",
                    f"/api/accounts/{existing_id}/replace-cookies",
                    headers,
                    opener,
                    method="POST",
                    data=body,
                    timeout=30.0,
                )
                if not existing_active:
                    try:
                        self._open_with_admin_proxy_retry(
                            "vids2api",
                            f"/api/accounts/{existing_id}/enable",
                            headers,
                            opener,
                            method="POST",
                            data=b"{}",
                            timeout=10.0,
                        )
                    except Exception:
                        pass
                return True, "Vids2API: 已自动续签 Cookie"
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", errors="replace")[:140]
                return False, f"Vids2API: 续签失败 (HTTP {e.code} {detail})"
            except Exception as e:
                return False, f"Vids2API: 续签异常 ({e})"

        # 2. 新账号：优先使用从 Chrome CDP 捕获到的 editor_url，否则回退扫描首页
        eff_editor_url = (editor_url or "").strip() or self._discover_vids_editor_url(google_cookies, proxy)
        if not eff_editor_url:
            return False, "Vids2API: 未找到 Vids 文档（请在该号浏览器打开 docs.google.com/videos/create 后再点同步）"
        try:
            imp_payload = {
                "editor_url": eff_editor_url,
                "cookies": cookies_json,
                "remark": email,
                "proxy_url": proxy,
                "image_enabled": True,
                "video_enabled": True,
                "speech_enabled": True,
            }
            self._open_with_admin_proxy_retry(
                "vids2api",
                "/api/accounts/import",
                headers,
                opener,
                method="POST",
                data=json.dumps(imp_payload, ensure_ascii=False).encode("utf-8"),
                timeout=35.0,
            )
            return True, "Vids2API: 已自动发现 Vids 文档并导入账号"
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:160]
            return False, f"Vids2API: 导入失败 (HTTP {e.code} {detail})"
        except Exception as e:
            return False, f"Vids2API: 导入异常 ({e})"

    def sync_account(
        self,
        email: str,
        is_auto_heal: bool = False,
        only_targets: set[str] | list[str] | tuple[str, ...] | None = None,
    ) -> tuple[bool, str]:
        chrome = find_system_chrome()
        if not chrome:
            return False, "未检测到本机 Chrome 或 Edge 浏览器"
        key = email.strip().lower()
        norm_targets = self.normalize_targets(only_targets) if only_targets is not None else None
        with self._lock:
            acc = self._find(key)
            if not acc:
                return False, f"未找到账号 {key}"
            pdir = os.path.join(self.profiles_root, acc["profile_dir"])
            if norm_targets is not None:
                sync_ai = ("aistudio2api" in norm_targets) and bool(acc.get("sync_aistudio2api", True))
                sync_gm = ("gemini2api" in norm_targets) and bool(acc.get("sync_gemini2api", True))
                sync_f2 = ("flow2api" in norm_targets) and bool(acc.get("sync_flow2api", True))
                sync_fm = ("flowmusic2api" in norm_targets) and bool(acc.get("sync_flowmusic2api", True))
                sync_vids = ("vids2api" in norm_targets) and bool(acc.get("sync_vids2api", True))
            else:
                sync_ai = (not is_auto_heal) and bool(acc.get("sync_aistudio2api", True))
                sync_gm = (not is_auto_heal) and bool(acc.get("sync_gemini2api", True))
                sync_f2 = bool(acc.get("sync_flow2api", True))
                sync_fm = bool(acc.get("sync_flowmusic2api", True))
                sync_vids = (not is_auto_heal) and bool(acc.get("sync_vids2api", True))
            proxy = str(acc.get("proxy_url") or "").strip() or self.default_proxy_url
            now = time.time()
            if is_auto_heal:
                active_targets = [
                    t for t, enabled in (
                        ("aistudio2api", sync_ai),
                        ("gemini2api", sync_gm),
                        ("flow2api", sync_f2),
                        ("flowmusic2api", sync_fm),
                        ("vids2api", sync_vids),
                    )
                    if enabled
                ]
                if active_targets and all(now < self._get_target_cooldown_until(acc, t) for t in active_targets):
                    return False, f"{key} 处于防风控冷却期内，已跳过自动急救"

        if not (sync_ai or sync_gm or sync_f2 or sync_fm or sync_vids):
            return False, f"{key} 未勾选任何同步目标"

        planned_targets: list[str] = [
            t for t, enabled in (
                ("aistudio2api", sync_ai),
                ("gemini2api", sync_gm),
                ("flow2api", sync_f2),
                ("flowmusic2api", sync_fm),
                ("vids2api", sync_vids),
            )
            if enabled
        ]

        with self._sync_lock:
            alive, headed_port = self._is_headed_alive(key, check_cdp=True)
            results: list[str] = []
            target_outcomes: dict[str, dict[str, Any]] = {}
            all_ok = True

            # 1) 全 5 个 Google 系网关低风险防冲突处理（未打开人工登录窗口时生效）：
            #    - 常规同步（not is_auto_heal）：后台已健康的网关直接跳过覆盖，既不冲掉后台已轮换的新凭证，也尽量 0 次启动 Chrome。
            #    - 自动急救（is_auto_heal）：Flow2API / FlowMusic2API 优先走后台纯 HTTP 协议刷新，失败再兜底无头 Chrome。
            if sync_ai and not alive and not is_auto_heal:
                if self._is_cached_gateway_account_healthy("aistudio2api", key):
                    msg = "AIStudio2API: 后台长期凭证正常（跳过覆盖防冲突）"
                    results.append(msg)
                    target_outcomes["aistudio2api"] = {"ok": True, "outcome": "skipped_healthy", "message": msg}
                    sync_ai = False
            if sync_gm and not alive and not is_auto_heal:
                if self._is_cached_gateway_account_healthy("gemini2api", key):
                    msg = "Gemini2API: 后台长期凭证正常（跳过覆盖防冲突）"
                    results.append(msg)
                    target_outcomes["gemini2api"] = {"ok": True, "outcome": "skipped_healthy", "message": msg}
                    sync_gm = False
            if sync_f2 and not alive:
                if is_auto_heal:
                    ok_f2_proto, msg_f2_proto = self._try_flow2api_protocol_refresh(key)
                    if ok_f2_proto:
                        results.append(msg_f2_proto)
                        target_outcomes["flow2api"] = {"ok": True, "outcome": "synced", "message": msg_f2_proto}
                        sync_f2 = False
                elif self._is_flow2api_account_healthy(key):
                    msg = "Flow2API: 后台协议保活正常（跳过浏览器覆盖防冲突）"
                    results.append(msg)
                    target_outcomes["flow2api"] = {"ok": True, "outcome": "skipped_healthy", "message": msg}
                    sync_f2 = False
            if sync_fm and not alive:
                if is_auto_heal:
                    ok_proto, msg_proto = self._try_flowmusic_protocol_refresh(key)
                    if ok_proto:
                        results.append(msg_proto)
                        target_outcomes["flowmusic2api"] = {"ok": True, "outcome": "synced", "message": msg_proto}
                        sync_fm = False
                elif self._is_flowmusic_account_healthy(key):
                    msg = "FlowMusic2API: 后台协议保活正常（跳过浏览器覆盖防冲突）"
                    results.append(msg)
                    target_outcomes["flowmusic2api"] = {"ok": True, "outcome": "skipped_healthy", "message": msg}
                    sync_fm = False
            if sync_vids and not alive and not is_auto_heal:
                if self._is_vids2api_account_healthy(key):
                    msg = "Vids2API: 后台 HTTP 保活正常（跳过浏览器覆盖防冲突）"
                    results.append(msg)
                    target_outcomes["vids2api"] = {"ok": True, "outcome": "skipped_healthy", "message": msg}
                    sync_vids = False

            cookies: list[dict[str, Any]] | None = None
            has_profile = os.path.isdir(pdir) and bool(os.listdir(pdir))
            need_profile_cookies = (
                sync_f2
                or sync_fm
                or sync_vids
                or (alive and (sync_ai or sync_gm))
                or ((sync_ai or sync_gm) and has_profile)
            )
            temp_proc: subprocess.Popen[Any] | None = None
            headless_port = 0
            vids_editor_url = ""
            if need_profile_cookies:
                try:
                    if not alive:
                        # 管家重启后内存记录会丢，但独立 Profile 的 Chrome 可能还开着并持有最新会话。
                        profile_running, profile_port = find_profile_browser(pdir)
                        if profile_running and profile_port > 0 and _is_cdp_port_ready(profile_port):
                            alive, headed_port = True, profile_port
                        elif profile_running:
                            raise RuntimeError("独立浏览器仍在运行且无法接入调试端口，已跳过以免重复启动冲突")
                    if alive:
                        raw_cookies = _cdp_collect_cookies(headed_port)
                        cookies = _normalize_chrome_cookies(raw_cookies)
                        if sync_vids:
                            vids_editor_url = _cdp_find_vids_editor_url(headed_port, auto_create=not self._vids_account_exists(key))
                    elif has_profile:
                        urls: list[str] = []
                        if sync_f2 or sync_ai or sync_gm:
                            urls.append(FLOW_URL)
                        if sync_fm:
                            urls.append(FLOWMUSIC_URL)
                        if not urls:
                            urls = [FLOW_URL]
                        last_err: Exception | None = None
                        port = 0
                        for attempt in range(2):
                            port = _pick_free_port()
                            cmd = [
                                chrome,
                                "--headless=new",
                                f"--user-data-dir={pdir}",
                                f"--remote-debugging-port={port}",
                                "--no-first-run",
                                "--no-default-browser-check",
                                "--disable-background-mode",
                                "--disable-gpu",
                            ]
                            if proxy:
                                cmd.append(f"--proxy-server={proxy}")
                            # Chrome --headless=new 命令行不支持多个 URL（否则退出码 13），只传首个 URL，其余通过 CDP 打开
                            cmd.append(urls[0])
                            temp_proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                            try:
                                _wait_cdp_ws_url(port, timeout=15.0, proc=temp_proc)
                                last_err = None
                                headless_port = port
                                break
                            except Exception as e:
                                last_err = e
                                try:
                                    temp_proc.terminate()
                                    temp_proc.wait(timeout=3)
                                except Exception:
                                    pass
                                temp_proc = None
                                if attempt == 0:
                                    time.sleep(2.0)
                        if last_err is not None:
                            raise last_err
                        if len(urls) > 1:
                            _cdp_open_tabs(port, urls[1:])
                        # 等待页面脚本完成静默 Cookie / 会话续签
                        time.sleep(6.0)
                        if sync_fm:
                            cookies = _wait_flowmusic_session_cookies(port, timeout=18.0)
                        else:
                            raw_cookies = _cdp_collect_cookies(port)
                            cookies = _normalize_chrome_cookies(raw_cookies)
                        if sync_vids:
                            vids_editor_url = _cdp_find_vids_editor_url(port, auto_create=not self._vids_account_exists(key))
                        if cookies is None:
                            raw_cookies = _cdp_collect_cookies(port)
                            cookies = _normalize_chrome_cookies(raw_cookies)
                    elif sync_f2 or sync_fm or sync_vids:
                        msg = f"{key} 尚未建立独立环境，请先点「登录」完成首次人工登录"
                        for pending_t in planned_targets:
                            if pending_t not in target_outcomes:
                                target_outcomes[pending_t] = {"ok": False, "outcome": "failed", "message": msg}
                        self._record_result(
                            key,
                            "warn",
                            msg,
                            set_cooldown=is_auto_heal,
                            targets=planned_targets,
                            is_auto_heal=is_auto_heal,
                            target_outcomes=target_outcomes,
                        )
                        return False, msg
                except Exception as e:
                    if sync_f2 or sync_fm or sync_vids:
                        msg = f"采集 {key} Cookie 失败: {e}"
                        for pending_t in planned_targets:
                            if pending_t not in target_outcomes:
                                target_outcomes[pending_t] = {"ok": False, "outcome": "failed", "message": msg}
                        self._record_result(
                            key,
                            "err",
                            msg,
                            set_cooldown=is_auto_heal,
                            targets=planned_targets,
                            is_auto_heal=is_auto_heal,
                            target_outcomes=target_outcomes,
                        )
                        return False, msg
                    self._emit_event(f"采集 {key} 独立环境 Cookie 失败，将尝试默认 Chrome 回退: {e}", "WARN")
                finally:
                    if temp_proc is not None:
                        if headless_port > 0:
                            _cdp_close_browser(headless_port)
                        try:
                            temp_proc.wait(timeout=4)
                        except Exception:
                            try:
                                temp_proc.terminate()
                                temp_proc.wait(timeout=3)
                            except Exception:
                                try:
                                    temp_proc.kill()
                                except Exception:
                                    pass

            if sync_fm and not _has_flowmusic_session_cookie(cookies):
                try:
                    headed_cookies = _collect_flowmusic_cookies_headed_offscreen(chrome, pdir, proxy)
                    if _has_flowmusic_session_cookie(headed_cookies):
                        cookies = headed_cookies
                except Exception as e:
                    self._emit_event(f"FlowMusic 屏幕外补采 Cookie 失败: {e}", "WARN")

            if sync_ai:
                ok_ai, msg_ai = self._push_to_aistudio2api(key, cookies, proxy)
                results.append(msg_ai)
                target_outcomes["aistudio2api"] = {"ok": bool(ok_ai), "outcome": "synced" if ok_ai else "failed", "message": msg_ai}
                if not ok_ai:
                    all_ok = False
            if sync_gm:
                ok_gm, msg_gm = self._push_to_gemini2api(key, cookies, proxy)
                results.append(msg_gm)
                target_outcomes["gemini2api"] = {"ok": bool(ok_gm), "outcome": "synced" if ok_gm else "failed", "message": msg_gm}
                if not ok_gm:
                    all_ok = False
            if sync_f2:
                ok_f2, msg_f2 = self._push_to_flow2api(key, cookies or [])
                results.append(msg_f2)
                target_outcomes["flow2api"] = {"ok": bool(ok_f2), "outcome": "synced" if ok_f2 else "failed", "message": msg_f2}
                if not ok_f2:
                    all_ok = False
            if sync_fm:
                ok_fm, msg_fm = self._push_to_flowmusic2api(key, cookies or [])
                results.append(msg_fm)
                target_outcomes["flowmusic2api"] = {"ok": bool(ok_fm), "outcome": "synced" if ok_fm else "failed", "message": msg_fm}
                if not ok_fm:
                    all_ok = False
            if sync_vids:
                ok_vids, msg_vids = self._push_to_vids2api(key, cookies or [], proxy=proxy, editor_url=vids_editor_url)
                results.append(msg_vids)
                target_outcomes["vids2api"] = {"ok": bool(ok_vids), "outcome": "synced" if ok_vids else "failed", "message": msg_vids}
                if not ok_vids:
                    all_ok = False

            summary = "；".join(results)
            self._record_result(
                key,
                "ok" if all_ok else "warn",
                summary,
                set_cooldown=is_auto_heal,
                targets=planned_targets,
                is_auto_heal=is_auto_heal,
                target_outcomes=target_outcomes,
            )
            if is_auto_heal:
                self._emit_event(
                    f"自动续登 {key} ({','.join(planned_targets)}) -> {'成功' if all_ok else '告警'}: {summary[:160]}",
                    "INFO" if all_ok else "WARN",
                )
            if self.on_after_sync:
                try:
                    self.on_after_sync()
                except Exception:
                    pass
            return all_ok, summary

    def _record_result(
        self,
        email: str,
        status: str,
        message: str,
        set_cooldown: bool = False,
        targets: list[str] | None = None,
        is_auto_heal: bool = False,
        target_outcomes: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        now = int(time.time())
        paused_notice: list[str] = []
        with self._lock:
            acc = self._find(email)
            if acc:
                acc["last_sync_at"] = now
                acc["last_status"] = status
                acc["last_message"] = message[:260]
                fail_map = acc.get("heal_failures")
                if not isinstance(fail_map, dict):
                    fail_map = {}
                paused_set = set(acc.get("heal_paused_targets") or [])
                gw_sync = acc.get("gateway_sync")
                if not isinstance(gw_sync, dict):
                    gw_sync = {}
                cd_map = acc.get("cooldowns")
                if not isinstance(cd_map, dict):
                    cd_map = {}

                if target_outcomes:
                    for t, info in target_outcomes.items():
                        ok_t = bool(info.get("ok"))
                        outcome_t = str(info.get("outcome") or ("synced" if ok_t else "failed"))
                        msg_t = str(info.get("message") or "")[:200]
                        prev = gw_sync.get(t) if isinstance(gw_sync.get(t), dict) else {}
                        prev_success = int(prev.get("last_success_at") or 0)
                        gw_sync[t] = {
                            "status": "ok" if ok_t else "err",
                            "outcome": outcome_t,
                            "message": msg_t,
                            "last_sync_at": now,
                            "last_success_at": now if ok_t else prev_success,
                        }
                        if ok_t:
                            fail_map.pop(t, None)
                            paused_set.discard(t)
                            if not is_auto_heal:
                                cd_map.pop(t, None)
                        elif is_auto_heal:
                            cnt = int(fail_map.get(t) or 0) + 1
                            fail_map[t] = cnt
                            if cnt >= AUTO_HEAL_MAX_CONSECUTIVE_FAILURES:
                                paused_set.add(t)
                                paused_notice.append(t)

                    if set_cooldown:
                        for t, info in target_outcomes.items():
                            if bool(info.get("ok")):
                                backoff = AUTO_HEAL_COOLDOWN_SEC
                            else:
                                cnt = max(1, int(fail_map.get(t) or 1))
                                idx = min(cnt - 1, len(AUTO_HEAL_BACKOFF_SECS) - 1)
                                backoff = AUTO_HEAL_BACKOFF_SECS[idx]
                            cd_map[t] = now + backoff
                    if cd_map or "cooldowns" in acc:
                        acc["cooldowns"] = cd_map
                else:
                    if targets:
                        for t in targets:
                            prev = gw_sync.get(t) if isinstance(gw_sync.get(t), dict) else {}
                            prev_success = int(prev.get("last_success_at") or 0)
                            ok_t = status == "ok"
                            gw_sync[t] = {
                                "status": "ok" if ok_t else "err",
                                "outcome": "synced" if ok_t else "failed",
                                "message": message[:200],
                                "last_sync_at": now,
                                "last_success_at": now if ok_t else prev_success,
                            }

                    if status == "ok":
                        # 无论自动急救还是人工同步成功，均清零对应目标的连续失败计数与熔断暂停状态
                        for t in (targets or list(fail_map.keys())):
                            fail_map.pop(t, None)
                            paused_set.discard(t)
                            if not is_auto_heal:
                                cd_map.pop(t, None)
                    elif is_auto_heal and targets:
                        for t in targets:
                            cnt = int(fail_map.get(t) or 0) + 1
                            fail_map[t] = cnt
                            if cnt >= AUTO_HEAL_MAX_CONSECUTIVE_FAILURES:
                                paused_set.add(t)
                                paused_notice.append(t)

                    if set_cooldown:
                        if targets:
                            for t in targets:
                                if status == "ok":
                                    backoff = AUTO_HEAL_COOLDOWN_SEC
                                else:
                                    cnt = max(1, int(fail_map.get(t) or 1))
                                    idx = min(cnt - 1, len(AUTO_HEAL_BACKOFF_SECS) - 1)
                                    backoff = AUTO_HEAL_BACKOFF_SECS[idx]
                                cd_map[t] = now + backoff
                            acc["cooldowns"] = cd_map
                        else:
                            acc["cooldown_until"] = now + AUTO_HEAL_COOLDOWN_SEC
                    elif cd_map or "cooldowns" in acc:
                        acc["cooldowns"] = cd_map

                acc["gateway_sync"] = gw_sync
                acc["heal_failures"] = fail_map
                acc["heal_paused_targets"] = sorted(paused_set)
                self._save()
        if paused_notice:
            self._emit_event(
                f"{email} ({','.join(paused_notice)}) 连续自动续登失败 {AUTO_HEAL_MAX_CONSECUTIVE_FAILURES} 次，已熔断暂停自动续登防风控，请点「🌐 登录」人工重新认证",
                "WARN",
            )

    def sync_all_accounts(self) -> tuple[bool, str]:
        """手动一键串行错峰同步所有已建独立环境的账号（防风控串行，账号间随机间隔 5~10 秒）。"""
        if self._healing:
            return False, "已有批量同步或自动续登任务正在进行中，请稍候"
        targets: list[str] = []
        with self._lock:
            for acc in self._accounts:
                pdir = os.path.join(self.profiles_root, acc["profile_dir"])
                if os.path.isdir(pdir) and os.listdir(pdir):
                    targets.append(acc["email"])
        if not targets:
            return False, "暂无已建独立环境的账号可同步，请先点「🌐 登录」完成首次登录"

        def _worker() -> None:
            self._healing = True
            try:
                for idx, em in enumerate(targets):
                    if idx > 0:
                        time.sleep(random.uniform(5.0, 10.0))
                    self.sync_account(em, is_auto_heal=False)
            finally:
                self._healing = False

        threading.Thread(target=_worker, name="account-sync-all", daemon=True).start()
        return True, f"已启动后台串行错峰同步（共 {len(targets)} 个账号，逐个处理防风控）"

    def trigger_auto_heal_if_needed(
        self,
        flow2api_bad: bool = False,
        flowmusic_bad: bool = False,
        bad_emails_by_service: dict[str, list[str]] | None = None,
    ) -> None:
        """按需防风控急救：仅当对应网关异常、账号已建 Profile 且对应网关不在冷却期内时，后台串行错峰定向续签。"""
        bad_map = {
            sid: {str(e).strip().lower() for e in (ems or []) if str(e).strip()}
            for sid, ems in (bad_emails_by_service or {}).items()
        }
        has_any_bad = flow2api_bad or flowmusic_bad or any(bool(v) for v in bad_map.values())
        if not has_any_bad:
            return
        if self._healing:
            return
        now = time.time()
        candidates: list[tuple[str, set[str]]] = []
        with self._lock:
            for acc in self._accounts:
                if not acc.get("auto_heal", True):
                    continue
                em = str(acc["email"]).strip().lower()
                pdir = os.path.join(self.profiles_root, acc["profile_dir"])
                has_profile = os.path.isdir(pdir) and bool(os.listdir(pdir))

                targets: set[str] = set()
                paused_targets = set(acc.get("heal_paused_targets") or [])
                f2_bad_set = bad_map.get("flow2api") or set()
                fm_bad_set = bad_map.get("flowmusic2api") or set()
                ai_bad_set = bad_map.get("aistudio2api") or set()
                gm_bad_set = bad_map.get("gemini2api") or set()
                vids_bad_set = bad_map.get("vids2api") or set()

                if has_profile and acc.get("sync_flow2api", True) and "flow2api" not in paused_targets:
                    if (em in f2_bad_set) or (flow2api_bad and not f2_bad_set):
                        if self._get_target_cooldown_until(acc, "flow2api") <= now:
                            targets.add("flow2api")
                if has_profile and acc.get("sync_vids2api", True) and em in vids_bad_set and "vids2api" not in paused_targets:
                    if self._get_target_cooldown_until(acc, "vids2api") <= now:
                        targets.add("vids2api")
                if acc.get("sync_flowmusic2api", True) and "flowmusic2api" not in paused_targets:
                    # FlowMusic2API 优先走后台协议刷新，即使未建 Profile 也可尝试协议续签；
                    # 兼容旧单测：仅在未传 bad_emails_by_service 且走旧标志触发时仍要求 has_profile
                    fm_eligible = has_profile or (em in fm_bad_set)
                    if fm_eligible and ((em in fm_bad_set) or (flowmusic_bad and not fm_bad_set)):
                        if self._get_target_cooldown_until(acc, "flowmusic2api") <= now:
                            targets.add("flowmusic2api")
                if acc.get("sync_aistudio2api", True) and em in ai_bad_set and "aistudio2api" not in paused_targets:
                    if self._get_target_cooldown_until(acc, "aistudio2api") <= now:
                        targets.add("aistudio2api")
                if acc.get("sync_gemini2api", True) and em in gm_bad_set and "gemini2api" not in paused_targets:
                    if self._get_target_cooldown_until(acc, "gemini2api") <= now:
                        targets.add("gemini2api")

                if targets:
                    candidates.append((acc["email"], targets))
        if not candidates:
            return

        plan_desc = ", ".join(f"{em}({'+'.join(sorted(ts))})" for em, ts in candidates)
        self._emit_event(f"触发后台定向自动续登：{plan_desc}", "INFO")

        def _worker() -> None:
            self._healing = True
            try:
                for idx, (em, targets) in enumerate(candidates):
                    if idx > 0:
                        time.sleep(random.uniform(15.0, 30.0))
                    try:
                        self.sync_account(em, is_auto_heal=True, only_targets=targets)
                    except TypeError:
                        # 兼容单元测试中 mock sync_account(em, is_auto_heal=...) 未声明 only_targets 参数的情况
                        self.sync_account(em, is_auto_heal=True)
            finally:
                self._healing = False

        threading.Thread(target=_worker, name="account-auto-heal", daemon=True).start()
