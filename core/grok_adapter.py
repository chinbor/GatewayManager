# -*- coding: utf-8 -*-
"""Grok2API 适配：独立账号、渠道前缀、默认仅 Web，未配置密钥时禁用。"""
from __future__ import annotations

import base64
import http.client
import json
import os
import sqlite3
import time
import urllib.parse
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SERVICE_ID = "grok2api"
DEFAULT_PORT = 8010
API_KEY_ENV = "PRISMGATE_GROK_API_KEY"
CHANNELS_ENV = "PRISMGATE_GROK_CHANNELS"
CHANNEL_PREFIX = {"web": "Web", "build": "Build", "console": "Console"}
PREFIX_CHANNEL = {v.lower(): k for k, v in CHANNEL_PREFIX.items()}
PROVIDER_CHANNEL = {"grok_web": "web", "grok_build": "build", "grok_console": "console"}
CHANNEL_PROVIDER = {v: k for k, v in PROVIDER_CHANNEL.items()}
CHANNEL_SCOPE_BIT = {"build": 1, "web": 2, "console": 4}
DEFAULT_CHANNELS = ("web",)
WEB_BASIC_MEDIA_MODELS = {
    "grok-imagine-image-quality",
    "grok-imagine-image-2.0",
    "imagine-image-edit",
    "grok-imagine-video",
}
_PAID_PLAN_NAMES = {
    "super",
    "supergrok",
    "supergrokpro",
    "supergrokheavy",
    "supergroklite",
    "supergrokplus",
    "grokpro",
    "xpremium",
    "xpremiumplus",
    "apikey",
}

# v3.2.0 内置目录。Build 对话模型按账号动态发现，不在此写死。
WEB_MODELS = {
    "grok-chat-fast",
    "grok-chat-auto",
    "grok-chat-expert",
    "grok-chat-heavy",
    "grok-imagine-image-lite",
    "grok-imagine-image",
    "grok-imagine-image-2.0",
    "grok-imagine-image-edit",
    "grok-imagine-video",
}
CONSOLE_MODELS = {
    "grok-4.20-0309-non-reasoning",
    "grok-4.20-0309-reasoning",
    "grok-4.20-multi-agent-0309",
    "grok-4.5",
    "grok-4.7",
    "grok-4.3",
    "grok-build-0.1",
    "grok-imagine-image",
    "grok-imagine-image-quality",
    "grok-imagine-image-2.0",
    "grok-imagine-video",
    "grok-imagine-video-1.5",
    "grok-voice-latest",
    "grok-voice-think-fast-2.0",
    "grok-voice-think-fast-1.0",
    "grok-stt",
}
_BLOCKED_SUBSTRINGS = ("realtime", "music", "imagine-music")


def _read_windows_user_env(name: str) -> str:
    if os.name != "nt":
        return ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
            value, _typ = winreg.QueryValueEx(key, name)
        return str(value or "").strip()
    except OSError:
        return ""


def api_key() -> str:
    value = str(os.environ.get(API_KEY_ENV) or "").strip()
    if value:
        return value
    override = _read_windows_user_env(API_KEY_ENV)
    if override:
        return override
    from core.config import GATEWAYS_DIR
    try:
        with open(os.path.join(GATEWAYS_DIR, "Grok2API", "data", "prismgate.key"), encoding="utf-8") as f:
            return f.read(4096).strip()
    except (OSError, UnicodeError):
        return ""


def is_configured() -> bool:
    return bool(api_key())


def _normalize_channel(raw: str) -> str:
    text = str(raw or "").strip().lower()
    if text in CHANNEL_PREFIX:
        return text
    if text in PREFIX_CHANNEL:
        return PREFIX_CHANNEL[text]
    if text.startswith("grok_"):
        return _normalize_channel(text[5:])
    return ""


def _managed_build_enabled() -> bool:
    try:
        from core.grok_channels import managed_build_enabled
    except Exception:
        return False
    try:
        return bool(managed_build_enabled())
    except Exception:
        return False


def enabled_channels(settings: dict[str, Any] | None = None) -> tuple[str, ...]:
    env_raw = str(os.environ.get(CHANNELS_ENV) or "").strip()
    values: list[str] = []
    if env_raw:
        values = [_normalize_channel(part) for part in env_raw.replace(";", ",").split(",")]
    elif settings and isinstance(settings.get("grok_channels"), (list, tuple)):
        values = [_normalize_channel(str(part)) for part in settings.get("grok_channels") or []]
    else:
        try:
            from core import config as gm_config
            from core import layout

            path = layout.location(gm_config.APP_DIR, "settings.json")
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
                if isinstance(data, dict) and isinstance(data.get("grok_channels"), (list, tuple)):
                    values = [_normalize_channel(str(part)) for part in data.get("grok_channels") or []]
        except Exception:
            values = []
    cleaned = tuple(dict.fromkeys(ch for ch in values if ch))
    base = cleaned or DEFAULT_CHANNELS
    if env_raw or not _managed_build_enabled():
        return base
    merged = list(base)
    for channel in ("web", "build"):
        if channel not in merged:
            merged.append(channel)
    return tuple(merged)


def split_model(model_id: str) -> tuple[str, str]:
    text = str(model_id or "").strip()
    if "/" in text:
        prefix, _, rest = text.partition("/")
        channel = PREFIX_CHANNEL.get(prefix.lower())
        if channel and rest:
            return channel, rest
    return "", text


def qualify_model(model_id: str, channels: tuple[str, ...] | None = None) -> str:
    allowed = channels or enabled_channels()
    channel, bare = split_model(model_id)
    if not bare or _blocked(bare):
        raise ValueError("Grok 尚未接入该模型，请检查音乐或实时语音能力")
    if channel:
        if channel not in allowed:
            raise ValueError(f"Grok 渠道 {CHANNEL_PREFIX[channel]} 未启用")
        return f"{CHANNEL_PREFIX[channel]}/{bare}"
    matches = _channels_for_unprefixed(bare, allowed)
    if len(matches) == 1:
        return f"{CHANNEL_PREFIX[matches[0]]}/{bare}"
    if not matches:
        raise ValueError(f"模型 {bare} 不在已启用的 Grok 渠道中")
    raise ValueError(f"模型 {bare} 属于多个 Grok 渠道，请使用 Web/、Build/ 或 Console/ 前缀")


def _model_belongs(channel: str, bare: str) -> bool:
    mid = bare.lower()
    if channel == "web":
        return mid in WEB_MODELS or mid.startswith("grok-chat-")
    if channel == "console":
        return mid in CONSOLE_MODELS
    if channel == "build":
        return mid not in WEB_MODELS and mid not in {"grok-stt"} and not mid.startswith("grok-voice-")
    return False


def _blocked(model_id: str) -> bool:
    low = model_id.lower()
    return any(token in low for token in _BLOCKED_SUBSTRINGS)


def grok_db_path(workspace_dir: str = "") -> str:
    if workspace_dir:
        return os.path.join(workspace_dir, "gateways", "Grok2API", "data", "backend.db")
    from core.config import GATEWAYS_DIR

    return os.path.join(GATEWAYS_DIR, "Grok2API", "data", "backend.db")


def _connect_ro(path: str) -> sqlite3.Connection:
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _parse_ts(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        cleaned = text.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except ValueError:
        return None


def _norm_plan(value: Any) -> str:
    return (
        str(value or "")
        .strip()
        .lower()
        .replace(" ", "")
        .replace("_", "")
        .replace("-", "")
        .replace("+", "plus")
    )


def _paid_billing(row: sqlite3.Row | None) -> bool:
    if row is None:
        return False
    code = _norm_plan(row["plan_code"] if "plan_code" in row.keys() else "")
    name = _norm_plan(row["plan_name"] if "plan_name" in row.keys() else "")
    if code in _PAID_PLAN_NAMES or name in _PAID_PLAN_NAMES:
        return True
    if code.startswith("supergrok") or name.startswith("supergrok"):
        return True
    for key in ("monthly_limit", "on_demand_cap", "on_demand_used", "prepaid_balance"):
        try:
            if float(row[key] or 0) > 0:
                return True
        except (KeyError, TypeError, ValueError):
            continue
    return False


def _strip_public_id(public_id: str, channel: str) -> str:
    text = str(public_id or "").strip()
    prefix = CHANNEL_PREFIX.get(channel, "") + "/"
    if prefix != "/" and text.lower().startswith(prefix.lower()):
        return text[len(prefix) :].strip()
    return text


def _empty_channel_counts() -> dict[str, dict[str, int]]:
    return {ch: {"total": 0, "enabled": 0, "healthy": 0} for ch in CHANNEL_PREFIX}


def account_summary(workspace_dir: str = "") -> dict[str, Any]:
    """只读汇总本地 Grok SQLite：总数、启用、健康、分渠道和单模型支持数。不含邮箱或密钥。"""
    empty = {
        "ok": False,
        "total": 0,
        "enabled": 0,
        "healthy": 0,
        "by_channel": _empty_channel_counts(),
        "model_account_counts": {},
        "route_channels": {},
        "key_scopes": [],
        "key_allows": {ch: False for ch in CHANNEL_PREFIX},
    }
    path = grok_db_path(workspace_dir)
    if not os.path.isfile(path):
        return empty
    conn: sqlite3.Connection | None = None
    try:
        conn = _connect_ro(path)
        return _summarize_db(conn)
    except (OSError, sqlite3.Error, ValueError):
        return empty
    finally:
        if conn is not None:
            conn.close()


def _summarize_db(conn: sqlite3.Connection) -> dict[str, Any]:
    now = time.time()
    recovery_ids = {
        int(row["account_id"])
        for row in conn.execute(
            "SELECT account_id FROM account_quota_recovery WHERE status IN ('exhausted', 'probing')"
        )
    }
    billing = {
        int(row["account_id"]): row
        for row in conn.execute(
            "SELECT account_id, plan_code, plan_name, monthly_limit, on_demand_cap, on_demand_used, prepaid_balance "
            "FROM account_billing_snapshots"
        )
    }
    accounts: dict[int, dict[str, Any]] = {}
    by_channel = _empty_channel_counts()
    total = enabled = healthy = 0
    for row in conn.execute(
        "SELECT id, provider, enabled, auth_status, cooldown_until, build_super_entitled FROM provider_accounts"
    ):
        channel = PROVIDER_CHANNEL.get(str(row["provider"] or ""), "")
        if not channel:
            continue
        acc_id = int(row["id"])
        is_enabled = bool(row["enabled"])
        cooling = False
        cool_ts = _parse_ts(row["cooldown_until"])
        if cool_ts is not None and cool_ts > now:
            cooling = True
        is_healthy = (
            is_enabled
            and str(row["auth_status"] or "") == "active"
            and not cooling
            and acc_id not in recovery_ids
        )
        paid = _paid_billing(billing.get(acc_id)) or (
            channel == "build" and bool(row["build_super_entitled"])
        )
        accounts[acc_id] = {
            "channel": channel,
            "enabled": is_enabled,
            "healthy": is_healthy,
            "paid": paid,
        }
        total += 1
        by_channel[channel]["total"] += 1
        if is_enabled:
            enabled += 1
            by_channel[channel]["enabled"] += 1
        if is_healthy:
            healthy += 1
            by_channel[channel]["healthy"] += 1

    caps: dict[int, set[str]] = {acc_id: set() for acc_id in accounts}
    for row in conn.execute("SELECT account_id, upstream_model FROM account_model_capabilities"):
        acc_id = int(row["account_id"])
        if acc_id in caps:
            caps[acc_id].add(str(row["upstream_model"] or "").strip())

    bindings: dict[int, set[int]] = {}
    for row in conn.execute("SELECT model_route_id, account_id FROM model_route_accounts"):
        bindings.setdefault(int(row["model_route_id"]), set()).add(int(row["account_id"]))

    catalog_console: set[tuple[str, str]] = set()
    catalog_web_media: set[tuple[str, str]] = set()
    routes = list(
        conn.execute(
            "SELECT id, public_id, provider, upstream_model, capability, origin, enabled FROM model_routes"
        )
    )
    for row in routes:
        if str(row["origin"] or "") != "catalog":
            continue
        provider = str(row["provider"] or "")
        upstream = str(row["upstream_model"] or "").strip()
        capability = str(row["capability"] or "")
        if provider == "grok_console":
            catalog_console.add((upstream, capability))
        if provider == "grok_web" and upstream in WEB_BASIC_MEDIA_MODELS:
            catalog_web_media.add((upstream, capability))

    healthy_build_super_models: set[str] = set()
    for acc_id, info in accounts.items():
        if info["channel"] == "build" and info["healthy"] and info["paid"]:
            healthy_build_super_models.update(caps.get(acc_id) or ())

    model_counts: dict[str, int] = {}
    route_channels: dict[str, list[str]] = {}
    for row in routes:
        if not bool(row["enabled"]):
            continue
        channel = PROVIDER_CHANNEL.get(str(row["provider"] or ""), "")
        if not channel:
            continue
        bare = _strip_public_id(str(row["public_id"] or ""), channel)
        upstream = str(row["upstream_model"] or "").strip()
        if not bare or _blocked(bare) or _blocked(upstream):
            continue
        route_id = int(row["id"])
        bound = bindings.get(route_id) or set()
        capability = str(row["capability"] or "")
        origin = str(row["origin"] or "")
        supported = 0
        for acc_id, info in accounts.items():
            if info["channel"] != channel or not info["healthy"]:
                continue
            if bound:
                if acc_id in bound:
                    supported += 1
                continue
            if channel == "console" and (
                origin == "catalog" or (upstream, capability) in catalog_console
            ):
                supported += 1
                continue
            if channel == "web" and upstream in WEB_BASIC_MEDIA_MODELS and (
                origin == "catalog" or (upstream, capability) in catalog_web_media
            ):
                supported += 1
                continue
            if upstream in (caps.get(acc_id) or ()):
                supported += 1
                continue
            if (
                channel == "build"
                and info["paid"]
                and upstream in healthy_build_super_models
            ):
                supported += 1
        pub = f"{CHANNEL_PREFIX[channel]}/{bare}".lower()
        model_counts[pub] = max(int(model_counts.get(pub) or 0), supported)
        if supported > 0:
            bucket = route_channels.setdefault(bare.lower(), [])
            if channel not in bucket:
                bucket.append(channel)
            if upstream and upstream.lower() != bare.lower():
                alt = route_channels.setdefault(upstream.lower(), [])
                if channel not in alt:
                    alt.append(channel)

    key_scopes: list[int] = []
    key_allows = {ch: False for ch in CHANNEL_PREFIX}
    try:
        for row in conn.execute("SELECT enabled, provider_scope_mask FROM client_keys"):
            if not bool(row["enabled"]):
                continue
            mask = int(row["provider_scope_mask"] or 0)
            key_scopes.append(mask)
            for channel, bit in CHANNEL_SCOPE_BIT.items():
                if mask & bit:
                    key_allows[channel] = True
    except sqlite3.Error:
        pass

    grouped_total, grouped_healthy = _grouped_identity_counts(conn, accounts)
    return {
        "ok": True,
        "total": total,
        "enabled": enabled,
        "healthy": healthy,
        "grouped_total": grouped_total,
        "grouped_healthy": grouped_healthy,
        "by_channel": by_channel,
        "model_account_counts": model_counts,
        "route_channels": route_channels,
        "key_scopes": key_scopes,
        "key_allows": key_allows,
    }


def _grouped_identity_counts(conn: sqlite3.Connection, accounts: dict[int, dict[str, Any]]) -> tuple[int, int]:
    """Web 和 Build 是同一人的两条渠道记录，首页按账号人数统计，不按渠道记录数统计。"""
    links: list[tuple[int, int]] = []
    try:
        links = [
            (int(row["web_account_id"]), int(row["build_account_id"]))
            for row in conn.execute("SELECT web_account_id, build_account_id FROM account_provider_links")
        ]
    except sqlite3.Error:
        links = []
    used: set[int] = set()
    total = healthy = 0
    for web_id, build_id in links:
        members = [accounts[item] for item in (web_id, build_id) if item in accounts]
        if not members:
            continue
        used.update(item for item in (web_id, build_id) if item in accounts)
        total += 1
        if all(bool(item.get("healthy")) for item in members):
            healthy += 1
    for acc_id, info in accounts.items():
        if acc_id in used or info.get("channel") == "console":
            continue
        total += 1
        if info.get("healthy"):
            healthy += 1
    return total, healthy


def _channels_for_unprefixed(
    bare: str,
    allowed: tuple[str, ...],
    summary: dict[str, Any] | None = None,
) -> list[str]:
    info = summary if isinstance(summary, dict) else account_summary()
    if info.get("ok"):
        mapped = [
            ch
            for ch in (info.get("route_channels") or {}).get(bare.lower(), [])
            if ch in allowed
        ]
        if mapped:
            return mapped
        counts = info.get("model_account_counts") or {}
        supported = [
            ch
            for ch in allowed
            if int(counts.get(f"{CHANNEL_PREFIX[ch]}/{bare}".lower()) or 0) > 0
        ]
        if supported:
            return supported
        if int(info.get("total") or 0) > 0:
            return []
    return [ch for ch in allowed if _model_belongs(ch, bare)]


def _item_channel(item: dict[str, Any]) -> str:
    for key in ("provider", "channel"):
        channel = _normalize_channel(str(item.get(key) or ""))
        if channel:
            return channel
    owned = _normalize_channel(str(item.get("owned_by") or ""))
    return owned


def callable_hint(summary: dict[str, Any] | None = None, channels: tuple[str, ...] | None = None) -> str:
    info = summary if isinstance(summary, dict) else account_summary()
    allowed = channels or enabled_channels()
    by_channel = info.get("by_channel") or {}
    build_healthy = int((by_channel.get("build") or {}).get("healthy") or 0)
    web_healthy = int((by_channel.get("web") or {}).get("healthy") or 0)
    if allowed == ("web",) or (set(allowed) == {"web"}):
        if build_healthy > 0 and web_healthy == 0:
            return "当前仅启用 Web，已登录 Build 账号。请到 Grok 多账号开启 Build"
    if "build" in allowed and build_healthy > 0 and not (info.get("key_allows") or {}).get("build", True):
        if info.get("ok") and info.get("key_scopes"):
            return "客户端密钥未授权 Build 渠道，请到 Grok 多账号开启 Build 并同步密钥范围"
    if int(info.get("total") or 0) <= 0:
        return "没有可用的 Grok 账号"
    return ""


def _http(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdrs, raw
    finally:
        conn.close()


def _json_or_empty(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def probe_status(port: int = DEFAULT_PORT) -> dict[str, Any]:
    """进程看 /healthz，账号就绪看 /readyz。空账号时 /readyz 为 503。"""
    result = {
        "alive": False,
        "ready": False,
        "health_status": 0,
        "ready_status": 0,
        "ready_body": {},
    }
    try:
        status, _hdrs, raw = _http(port, "GET", "/healthz", timeout=2.0)
        result["health_status"] = status
        body = _json_or_empty(raw)
        result["alive"] = status == 200 and bool(body.get("ok", True))
    except OSError:
        return result
    try:
        status, _hdrs, raw = _http(port, "GET", "/readyz", timeout=2.0)
        result["ready_status"] = status
        result["ready_body"] = _json_or_empty(raw)
        result["ready"] = status == 200 and bool(result["ready_body"].get("ready", status == 200))
    except OSError:
        result["ready"] = False
    return result


def probe_account(port: int = DEFAULT_PORT, workspace_dir: str = "") -> dict[str, Any]:
    summary = account_summary(workspace_dir)
    channels = enabled_channels()
    healthy_enabled = int(summary.get("grouped_healthy") or 0)
    grouped_total = int(summary.get("grouped_total") or 0)
    payload = {
        "total": grouped_total,
        "enabled": int(summary.get("enabled") or 0),
        "healthy": healthy_enabled,
        "healthy_enabled": healthy_enabled,
        "by_channel": summary.get("by_channel") or _empty_channel_counts(),
        "model_account_counts": summary.get("model_account_counts") or {},
    }
    if not is_configured():
        return {
            "state": "warn",
            "summary": "未配置客户端密钥",
            "detail": "设置进程环境变量 PRISMGATE_GROK_API_KEY 后才会启用 Grok 调用",
            **payload,
            "total": 0,
            "healthy_enabled": 0,
        }
    status = probe_status(port)
    if not status["alive"]:
        return {"state": "err", "summary": "进程未响应 /healthz", "detail": "", **payload, "healthy_enabled": 0}
    if status["ready_status"] == 503 or not status["ready"] or int(summary.get("total") or 0) <= 0:
        hint = callable_hint(summary, channels) or "进程存活，/readyz 未就绪。请在 Grok2API 后台添加账号。"
        return {
            "state": "warn",
            "summary": "空账号或未就绪",
            "detail": hint,
            **payload,
            "total": grouped_total,
        }
    hint = callable_hint(summary, channels)
    models = list_models(port, api_key(), workspace_dir=workspace_dir)
    by_channel = summary.get("by_channel") or {}
    channel_bits = []
    for ch in channels:
        info = by_channel.get(ch) or {}
        channel_bits.append(f"{CHANNEL_PREFIX[ch]} {int(info.get('healthy') or 0)}/{int(info.get('total') or 0)}")
    channel_label = " · ".join(channel_bits) if channel_bits else ",".join(CHANNEL_PREFIX[ch] for ch in channels)
    if healthy_enabled <= 0 or not models:
        detail = hint or "当前启用渠道没有可调用模型，或客户端密钥无匹配权限"
        if not hint and int((summary.get("by_channel") or {}).get("build", {}).get("healthy") or 0) > 0 and "build" not in channels:
            detail = "当前仅启用 Web，已登录 Build 账号。请到 Grok 多账号开启 Build"
        return {
            "state": "warn",
            "summary": f"{healthy_enabled}/{grouped_total} 个账号可调用 · {channel_label}",
            "detail": detail,
            **payload,
        }
    return {
        "state": "ok",
        "summary": f"{healthy_enabled}/{grouped_total} 个账号就绪 · {channel_label}",
        "detail": "独立 Grok 账号，不走 Google 续登",
        **payload,
    }


def list_models(port: int = DEFAULT_PORT, key: str | None = None, workspace_dir: str = "") -> list[dict[str, str]]:
    token = (key if key is not None else api_key()).strip()
    if not token:
        return []
    headers = {"Authorization": f"Bearer {token}"}
    try:
        status, _hdrs, raw = _http(port, "GET", "/v1/models", headers=headers, timeout=4.0)
    except OSError:
        return []
    if status in (401, 403) or status >= 400:
        return []
    payload = _json_or_empty(raw)
    live_items: list[dict[str, Any]] = []
    for item in payload.get("data") or []:
        if isinstance(item, dict) and item.get("id"):
            live_items.append(item)
    allowed = enabled_channels()
    summary = account_summary(workspace_dir)
    counts = summary.get("model_account_counts") or {}
    published: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in live_items:
        raw_id = str(item.get("id") or "")
        channel, bare = split_model(raw_id)
        item_channel = _item_channel(item)
        candidates: list[tuple[str, str]] = []
        if channel:
            candidates.append((channel, bare))
        elif item_channel:
            candidates.append((item_channel, bare))
        else:
            for ch in _channels_for_unprefixed(bare, allowed, summary):
                candidates.append((ch, bare))
        for ch, name in candidates:
            if ch not in allowed or _blocked(name):
                continue
            pub = f"{CHANNEL_PREFIX[ch]}/{name}"
            if summary.get("ok") and int(summary.get("total") or 0) > 0:
                if int(counts.get(pub.lower()) or 0) <= 0:
                    continue
            if pub in seen:
                continue
            seen.add(pub)
            published.append({"id": pub, "desc": f"Grok {CHANNEL_PREFIX[ch]} · {name}"})
    return published


def _image_data_url(b64: str) -> str:
    raw = b""
    try:
        raw = base64.b64decode(str(b64 or "")[:64] + "==", validate=False)
    except Exception:
        raw = b""
    mime = "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif raw.startswith(b"RIFF") and b"WEBP" in raw[:16]:
        mime = "image/webp"
    elif raw.startswith(b"\x89PNG"):
        mime = "image/png"
    return f"data:{mime};base64,{b64}"


def _auth_headers(key: str, content_type: str = "application/json") -> dict[str, str]:
    headers = {"Content-Type": content_type}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _error_from(status: int, raw: bytes) -> str:
    data = _json_or_empty(raw)
    err = data.get("error")
    if isinstance(err, dict):
        return f"HTTP {status}: {err.get('message') or err.get('code') or raw[:200]!r}"
    if isinstance(err, str) and err:
        return f"HTTP {status}: {err}"
    text = raw.decode("utf-8", "replace").strip()
    return f"HTTP {status}: {text[:240] or '上游失败'}"


def _localize_media_url(port: int, key: str, url: str) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    if text.startswith("data:"):
        return text
    path = text
    if text.startswith("http://") or text.startswith("https://"):
        parsed = urllib.parse.urlparse(text)
        if parsed.hostname not in ("127.0.0.1", "localhost"):
            return text
        path = parsed.path or text
    if not path.startswith("/"):
        return text
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        status, hdrs, raw = _http(port, "GET", path, headers=headers, timeout=120.0)
    except OSError:
        return text
    if status >= 400 or not raw:
        return text
    mime = (hdrs.get("content-type") or "application/octet-stream").split(";", 1)[0].strip()
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def run_chat(port: int, key: str, model: str, prompt: str, images: list[str] | None = None) -> dict[str, Any]:
    content: Any = prompt
    if images:
        parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for url in images:
            parts.append({"type": "image_url", "image_url": {"url": url}})
        content = parts
    body = {"model": model, "messages": [{"role": "user", "content": content}], "stream": False}
    status, _hdrs, raw = _http(
        port, "POST", "/v1/chat/completions", _auth_headers(key), json.dumps(body).encode("utf-8"), timeout=360.0
    )
    if status >= 400:
        return {"ok": False, "status": status, "error": _error_from(status, raw)}
    data = _json_or_empty(raw)
    msg = ((data.get("choices") or [{}])[0]).get("message") or {}
    text = msg.get("content") if isinstance(msg.get("content"), str) else ""
    return {"ok": True, "text": text or "", "images": [], "videos": [], "audios": []}


def run_image(
    port: int,
    key: str,
    model: str,
    prompt: str,
    images: list[str],
    aspect_ratio: str = "",
    n: int = 1,
    quality: str = "",
) -> dict[str, Any]:
    _channel, bare = split_model(model)
    if images:
        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "images": [{"url": url} for url in images],
            "n": max(1, n),
            "response_format": "b64_json",
        }
        path = "/v1/images/edits"
    else:
        if "edit" in bare.lower() and "image" in bare.lower():
            return {"ok": False, "error": "改图模型必须提供参考图，不能按文生图处理"}
        payload = {
            "model": model,
            "prompt": prompt,
            "n": max(1, n),
            "response_format": "b64_json",
        }
        path = "/v1/images/generations"
    if aspect_ratio:
        payload["aspect_ratio"] = aspect_ratio
    if quality:
        payload["quality"] = quality
    status, _hdrs, raw = _http(
        port, "POST", path, _auth_headers(key), json.dumps(payload).encode("utf-8"), timeout=300.0
    )
    if status >= 400:
        return {"ok": False, "status": status, "error": _error_from(status, raw)}
    data = _json_or_empty(raw)
    out: list[str] = []
    for item in data.get("data") or []:
        if not isinstance(item, dict):
            continue
        if item.get("b64_json"):
            out.append(_image_data_url(str(item["b64_json"])))
        elif item.get("url"):
            localized = _localize_media_url(port, key, str(item["url"]))
            if localized:
                out.append(localized)
    if not out:
        return {"ok": False, "error": "生图结果为空"}
    return {"ok": True, "text": f"Grok 生图完成（{len(out)} 张）", "images": out, "videos": [], "audios": []}


def run_video(
    port: int,
    key: str,
    model: str,
    prompt: str,
    images: list[str],
    aspect_ratio: str = "",
    duration: str = "",
    resolution: str = "",
    video_media_id: str = "",
    source_videos: list[str] | None = None,
    check_active=None,
) -> dict[str, Any]:
    channel, bare = split_model(model)
    payload: dict[str, Any] = {"model": model, "prompt": prompt}
    path = "/v1/videos/generations"
    if video_media_id or source_videos:
        if channel != "console":
            return {"ok": False, "error": "视频编辑/续写仅在 Console 渠道开放"}
        video_ref = ""
        if source_videos:
            video_ref = source_videos[0]
        elif video_media_id:
            video_ref = video_media_id
        payload["video"] = {"url": video_ref}
        path = "/v1/videos/extensions" if video_media_id and not source_videos else "/v1/videos/edits"
        if path == "/v1/videos/extensions" and duration and str(duration).isdigit():
            payload["duration"] = int(duration)
    else:
        if aspect_ratio:
            payload["aspect_ratio"] = aspect_ratio
        if resolution:
            payload["resolution"] = resolution
        if duration and str(duration).isdigit():
            payload["duration"] = int(duration)
        if len(images) == 1:
            payload["image"] = {"url": images[0]}
        elif len(images) > 1:
            payload["reference_images"] = [{"url": url} for url in images]
    status, _hdrs, raw = _http(
        port, "POST", path, _auth_headers(key), json.dumps(payload).encode("utf-8"), timeout=60.0
    )
    if status >= 400:
        return {"ok": False, "status": status, "error": _error_from(status, raw)}
    created = _json_or_empty(raw)
    request_id = str(created.get("request_id") or created.get("id") or "")
    if not request_id:
        return {"ok": False, "error": f"视频任务未返回 request_id: {created}"}
    t0 = time.time()
    poll_headers = {"Authorization": f"Bearer {key}"} if key else {}
    last: dict[str, Any] = {}
    while (time.time() - t0) < 900:
        if check_active and not check_active():
            return {"ok": False, "stopped": True, "error": "任务已停止", "video_media_id": request_id}
        pst, _ph, praw = _http(port, "GET", f"/v1/videos/{urllib.parse.quote(request_id)}", poll_headers, timeout=15.0)
        last = _json_or_empty(praw)
        if pst >= 400:
            return {"ok": False, "status": pst, "error": _error_from(pst, praw), "video_media_id": request_id}
        st = str(last.get("status") or "").lower()
        if st in ("failed", "error", "cancelled"):
            return {"ok": False, "error": f"视频任务失败: {last}", "video_media_id": request_id}
        if st in ("done", "completed", "succeeded"):
            video = last.get("video") if isinstance(last.get("video"), dict) else {}
            url = str(video.get("url") or last.get("url") or last.get("video_url") or "")
            if not url:
                url = f"/v1/videos/{request_id}/content"
            localized = _localize_media_url(port, key, url)
            return {
                "ok": True,
                "text": f"Grok 视频完成（{bare}）",
                "images": [],
                "videos": [localized] if localized else [],
                "audios": [],
                "video_media_id": request_id,
            }
        time.sleep(0.05 if port != DEFAULT_PORT else 2.0)
    return {"ok": False, "outcome_unknown": True, "error": "视频查询超时", "video_media_id": request_id}


def run_tts(port: int, key: str, model: str, text: str, voice: str = "") -> dict[str, Any]:
    payload = {"model": model, "input": text, "voice": voice or "alloy", "language": "zh"}
    status, hdrs, raw = _http(
        port, "POST", "/v1/audio/speech", _auth_headers(key), json.dumps(payload).encode("utf-8"), timeout=180.0
    )
    if status >= 400:
        return {"ok": False, "status": status, "error": _error_from(status, raw)}
    ctype = (hdrs.get("content-type") or "audio/mpeg").split(";", 1)[0].strip()
    if "json" in ctype:
        data = _json_or_empty(raw)
        url = str(data.get("url") or "")
        if url:
            localized = _localize_media_url(port, key, url)
            return {"ok": True, "text": "Grok TTS 完成", "images": [], "videos": [], "audios": [localized]}
        return {"ok": False, "error": "TTS JSON 响应缺少音频"}
    audio = f"data:{ctype or 'audio/mpeg'};base64,{base64.b64encode(raw).decode('ascii')}"
    return {"ok": True, "text": "Grok TTS 完成", "images": [], "videos": [], "audios": [audio]}


def transcribe(port: int, key: str, audio_bytes: bytes, content_type: str, model: str, prompt: str = "") -> dict[str, Any]:
    try:
        model = qualify_model(model)
        if model != "Console/grok-stt":
            raise ValueError("转写仅支持 Console/grok-stt")
    except ValueError as exc:
        return {"ok": False, "status": 400, "error": str(exc)}
    boundary = "----PrismGateGrok" + uuid.uuid4().hex
    filename = "audio.wav" if "wav" in (content_type or "") else "audio.mp3"
    mime = (content_type or "audio/mpeg").split(";", 1)[0].strip() or "audio/mpeg"
    chunks = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n{model}\r\n".encode("utf-8"),
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("utf-8")
        + audio_bytes
        + b"\r\n",
    ]
    if prompt:
        chunks.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"prompt\"\r\n\r\n{prompt}\r\n".encode("utf-8"))
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(chunks)
    headers = _auth_headers(key, f"multipart/form-data; boundary={boundary}")
    status, _hdrs, raw = _http(port, "POST", "/v1/audio/transcriptions", headers, body, timeout=180.0)
    if status >= 400:
        return {"ok": False, "status": status, "error": _error_from(status, raw)}
    data = _json_or_empty(raw)
    text = str(data.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "转写结果为空"}
    return {"ok": True, "text": text, "body": data}


def run_model(payload: dict[str, Any], port: int, key: str, check_active=None) -> dict[str, Any]:
    if not key:
        return {"ok": False, "error": "Grok 未配置 PRISMGATE_GROK_API_KEY，默认禁用"}
    try:
        model = qualify_model(str(payload.get("model") or ""))
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    prompt = str(payload.get("prompt") or "").strip()
    images = [str(x) for x in (payload.get("images") or []) if str(x).strip()]
    _channel, bare = split_model(model)
    low = bare.lower()
    t0 = time.time()
    try:
        if "stt" in low or "transcribe" in low:
            return {"ok": False, "error": "请通过 /v1/audio/transcriptions 调用 Grok STT"}
        if "voice" in low or low.endswith("-tts") or "tts" in low:
            result = run_tts(port, key, model, prompt, str(payload.get("voice") or ""))
        elif "video" in low:
            result = run_video(
                port,
                key,
                model,
                prompt,
                images,
                aspect_ratio=str(payload.get("aspect_ratio") or ""),
                duration=str(payload.get("duration") or ""),
                resolution=str(payload.get("resolution") or ""),
                video_media_id=str(payload.get("video_media_id") or ""),
                source_videos=list(payload.get("source_videos") or []),
                check_active=check_active,
            )
        elif "image" in low:
            result = run_image(
                port,
                key,
                model,
                prompt,
                images,
                aspect_ratio=str(payload.get("aspect_ratio") or ""),
                n=int(payload.get("n") or 1),
                quality=str(payload.get("quality") or ""),
            )
        else:
            result = run_chat(port, key, model, prompt, images)
    except OSError as exc:
        return {"ok": False, "error": f"Grok 连接失败: {exc}", "elapsed_sec": round(time.time() - t0, 2)}
    result["elapsed_sec"] = round(time.time() - t0, 2)
    return result
