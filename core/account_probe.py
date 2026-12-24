from __future__ import annotations

import glob
import http.client
import json
import os
import re
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from core.config import gateway_path


def _http_get_json(port: int, path: str, headers: dict[str, str] | None = None, timeout: float = 3.0) -> dict[str, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
    try:
        conn.request("GET", path, headers=headers or {})
        resp = conn.getresponse()
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}")
        return json.loads(resp.read().decode("utf-8", "replace"))
    finally:
        conn.close()


def parse_iso_ts(val: Any) -> float | None:
    if not val:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        s_clean = re.sub(r"\s*\+0000\s*UTC$", "+00:00", s)
        if s_clean.endswith("Z"):
            s_clean = s_clean[:-1] + "+00:00"
        s_clean = re.sub(r"\.(\d{6})\d+", r".\1", s_clean)
        dt = datetime.fromisoformat(s_clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except Exception:
        return None


def min_cookie_days_left(storage_path: str) -> float | None:
    if not os.path.isfile(storage_path):
        return None
    try:
        with open(storage_path, encoding="utf-8", errors="ignore") as f:
            d = json.load(f)
        cookies = d.get("cookies") if isinstance(d, dict) else d
        if not isinstance(cookies, list):
            return None
        now = time.time()
        key_names = {"SID", "__Secure-1PSID", "__Secure-3PSID", "LSID", "__Host-GAPS"}
        exps = [
            float(c.get("expires", 0))
            for c in cookies
            if isinstance(c, dict)
            and (c.get("name") in key_names)
            and float(c.get("expires") or 0) > 0
        ]
        if not exps:
            exps = [
                float(c.get("expires", 0))
                for c in cookies
                if isinstance(c, dict) and float(c.get("expires") or 0) > 0
            ]
        if not exps:
            return None
        return round((min(exps) - now) / 86400.0, 1)
    except Exception:
        return None


_TIER_CAPS_LOCK = __import__("threading").Lock()
_TIER_CAPS_CACHE: tuple[float, dict[str, dict[str, Any]]] = (0.0, {})
_TIER_CAPS_TTL = 60.0


def _get_google_tier_map(workspace_dir: str = "") -> dict[str, str]:
    """聚合 AIStudio2API / FlowMusic2API / Gemini2API 中各 Google 账号的真实订阅等级。

    注意：Gemini2API(8007) 目前对普通账号也可能返回 pro，因此以 AIStudio2API(2048) 的
    benefit_tier 与 FlowMusic2API 数据库的 subscription_tier 作为权威源，8007 仅作兜底。
    """
    tier_map: dict[str, str] = {}

    # 1. 权威源 A: AIStudio2API (2048) benefit_tier
    try:
        api_data = _http_get_json(2048, "/api/accounts", timeout=1.8)
        api_accs = api_data.get("accounts") if isinstance(api_data, dict) else (api_data if isinstance(api_data, list) else [])
        for a in api_accs or []:
            if not isinstance(a, dict):
                continue
            em = str(a.get("label") or a.get("email") or "").strip().lower()
            t = _normalize_tier_label(a.get("benefit_tier") or a.get("tier"))
            if em and t:
                tier_map[em] = t
    except Exception:
        pass

    # 2. 权威源 B: FlowMusic2API 数据库 subscription_tier（可补充 AIStudio 把 Plus 计为 Free 的情况）
    if workspace_dir:
        fm_db = gateway_path(workspace_dir, "FlowMusic2API", "data", "flowmusic2api.db")
        if os.path.isfile(fm_db):
            try:
                conn = sqlite3.connect(fm_db, timeout=2.0)
                try:
                    for em_raw, st_raw in conn.execute("SELECT email, subscription_tier FROM accounts WHERE is_active = 1").fetchall():
                        em = str(em_raw or "").strip().lower()
                        t = _normalize_tier_label(st_raw)
                        if not em or not t:
                            continue
                        cur = tier_map.get(em)
                        if not cur or (cur in ("Free", "Starter") and t in ("Plus", "Pro", "Ultra")):
                            tier_map[em] = t
                finally:
                    conn.close()
            except Exception:
                pass

    # 3. 兜底源: Gemini2API (8007)
    try:
        api_data = _http_get_json(8007, "/api/accounts", timeout=1.8)
        api_accs = api_data.get("accounts") if isinstance(api_data, dict) else (api_data if isinstance(api_data, list) else [])
        for a in api_accs or []:
            if not isinstance(a, dict):
                continue
            em = str(a.get("email") or a.get("label") or "").strip().lower()
            t = _normalize_tier_label(a.get("tier") or a.get("benefit_tier"))
            if em and t and em not in tier_map:
                tier_map[em] = t
    except Exception:
        pass

    return tier_map


_FLOW_CONFIRMED_HIGH_PAYGATE_TIERS = {
    "PAYGATE_TIER_TWO",
    "PAYGATE_TIER_TIER1P5",
}
_FLOW_PAYGATE_RANK = {
    "PAYGATE_TIER_NOT_PAID": 0,
    "PAYGATE_TIER_ONE": 1,
    "PAYGATE_TIER_TIER1P5": 2,
    "PAYGATE_TIER_TWO": 3,
}


def _tier_to_flow_paygate(tier_label: str) -> str:
    lbl = _normalize_tier_label(tier_label)
    if lbl == "Ultra":
        return "PAYGATE_TIER_TWO"
    if lbl in ("Pro", "Plus"):
        return "PAYGATE_TIER_ONE"
    return "PAYGATE_TIER_NOT_PAID"


def sync_flow2api_paygate_tiers(workspace_dir: str, google_tiers: dict[str, str] | None = None) -> int:
    """将探测到的真实 Google 订阅等级同步写回 Flow2API tokens.user_paygate_tier，避免 Free 号误标为 Plus，同时保留已确认的 Ultra/TIER1P5 高等级。"""
    if not workspace_dir:
        return 0
    tmap = google_tiers if google_tiers is not None else _get_google_tier_map(workspace_dir)
    if not tmap:
        return 0
    db_path = gateway_path(workspace_dir, "Flow2API", "data", "flow.db")
    if not os.path.isfile(db_path):
        return 0
    changed = 0
    try:
        conn = sqlite3.connect(db_path, timeout=3.0)
        try:
            rows = conn.execute("SELECT id, email, user_paygate_tier FROM tokens").fetchall()
            updates: list[tuple[str, int]] = []
            for tid, em_raw, cur_pg in rows:
                em = str(em_raw or "").strip().lower()
                if em not in tmap:
                    continue
                cur_clean = str(cur_pg or "").strip().upper()
                target_pg = _tier_to_flow_paygate(tmap[em])
                # 对齐 Flow2API PR #221：已确认的 Ultra / TIER1P5 不被较低探测等级覆盖降级
                if cur_clean in _FLOW_CONFIRMED_HIGH_PAYGATE_TIERS and (
                    _FLOW_PAYGATE_RANK.get(target_pg, 0) < _FLOW_PAYGATE_RANK.get(cur_clean, 0)
                ):
                    continue
                if cur_clean != target_pg:
                    updates.append((target_pg, int(tid)))
            if updates:
                conn.executemany("UPDATE tokens SET user_paygate_tier = ? WHERE id = ?", updates)
                conn.commit()
                changed = len(updates)
        finally:
            conn.close()
    except Exception:
        return 0
    return changed


def get_gateway_tier_capabilities(workspace_dir: str = "", force_refresh: bool = False) -> dict[str, dict[str, Any]]:
    """返回各网关当前在线账号的订阅能力摘要（带 60s 缓存），供 v1_gateway 动态决定 requires_pro 模型可见性。"""
    global _TIER_CAPS_CACHE
    now = time.monotonic()
    with _TIER_CAPS_LOCK:
        ts, cached = _TIER_CAPS_CACHE
        if not force_refresh and cached and (now - ts) < _TIER_CAPS_TTL:
            return cached

    tmap = _get_google_tier_map(workspace_dir)
    caps: dict[str, dict[str, Any]] = {}

    def _summarize(tiers: list[str]) -> dict[str, Any]:
        norm = [_normalize_tier_label(t) for t in tiers if _normalize_tier_label(t)]
        has_ultra = "Ultra" in norm
        has_pro = has_ultra or ("Pro" in norm) or ("Plus" in norm)
        return {
            "has_paid": has_pro,
            "has_pro": has_pro,
            "has_ultra": has_ultra,
            "tiers": sorted(set(norm)),
            "account_count": len(norm),
        }

    # AIStudio2API
    try:
        ais = _http_get_json(2048, "/api/accounts", timeout=1.5)
        accs = ais.get("accounts") if isinstance(ais, dict) else (ais if isinstance(ais, list) else [])
        ais_tiers = [
            tmap.get(str(a.get("label") or a.get("email") or "").strip().lower()) or a.get("benefit_tier") or a.get("tier") or ""
            for a in (accs or [])
            if isinstance(a, dict) and a.get("enabled", True) and str(a.get("state") or "ready").lower() == "ready"
        ]
        if ais_tiers:
            caps["aistudio2api"] = _summarize(ais_tiers)
    except Exception:
        pass

    # Gemini2API
    try:
        gem = _http_get_json(8007, "/api/accounts", timeout=1.5)
        accs = gem.get("accounts") if isinstance(gem, dict) else (gem if isinstance(gem, list) else [])
        gem_tiers = [
            tmap.get(str(a.get("email") or a.get("label") or "").strip().lower()) or a.get("tier") or ""
            for a in (accs or [])
            if isinstance(a, dict) and a.get("enabled", True)
        ]
        if gem_tiers:
            caps["gemini2api"] = _summarize(gem_tiers)
    except Exception:
        pass

    # Flow2API
    if workspace_dir:
        fdb = gateway_path(workspace_dir, "Flow2API", "data", "flow.db")
        if os.path.isfile(fdb):
            try:
                conn = sqlite3.connect(fdb, timeout=2.0)
                try:
                    rows = conn.execute("SELECT email, user_paygate_tier FROM tokens WHERE is_active = 1").fetchall()
                finally:
                    conn.close()
                f_tiers = [
                    tmap.get(str(em or "").strip().lower()) or pg or ""
                    for em, pg in rows
                ]
                if f_tiers:
                    caps["flow2api"] = _summarize(f_tiers)
            except Exception:
                pass

        # FlowMusic2API
        fmdb = gateway_path(workspace_dir, "FlowMusic2API", "data", "flowmusic2api.db")
        if os.path.isfile(fmdb):
            try:
                conn = sqlite3.connect(fmdb, timeout=2.0)
                try:
                    rows = conn.execute("SELECT email, subscription_tier FROM accounts WHERE is_active = 1").fetchall()
                finally:
                    conn.close()
                fm_tiers = [
                    st or tmap.get(str(em or "").strip().lower()) or ""
                    for em, st in rows
                ]
                if fm_tiers:
                    caps["flowmusic2api"] = _summarize(fm_tiers)
            except Exception:
                pass

    with _TIER_CAPS_LOCK:
        _TIER_CAPS_CACHE = (time.monotonic(), caps)
    return caps


def _probe_flow2api(workspace_dir: str, now: float, google_tiers: dict[str, str] | None = None) -> dict[str, str]:
    db_path = gateway_path(workspace_dir, "Flow2API", "data", "flow.db")
    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT email, is_active, credits, at_expires, last_st_refresh_result, ban_reason FROM tokens"
        ).fetchall()
    finally:
        conn.close()
    act = [r for r in rows if r["is_active"]]
    inactive = [str(r["email"]).strip() for r in rows if not r["is_active"] and r["email"]]
    pts = sum(int(r["credits"] or 0) for r in act)
    banned = [str(r["email"]).strip() for r in rows if r["ban_reason"] and r["email"]]
    failed_ref = [
        str(r["email"]).strip()
        for r in act
        if r["last_st_refresh_result"]
        and str(r["last_st_refresh_result"]).lower() not in ("success", "ok", "")
        and r["email"]
    ]
    min_mins: int | None = None
    expired_at: list[str] = []
    for r in act:
        ts = parse_iso_ts(r["at_expires"])
        if ts:
            m = int((ts - now) / 60)
            if m < 0 and r["email"]:
                expired_at.append(str(r["email"]).strip())
            min_mins = m if min_mins is None else min(min_mins, m)

    bad_emails = sorted({e.lower() for e in (inactive + banned + failed_ref + expired_at) if e})
    per_account: dict[str, dict[str, str]] = {}
    for r in rows:
        em = str(r["email"] or "").strip().lower()
        if not em:
            continue
        if not r["is_active"]:
            per_account[em] = {"state": "err", "label": "离线/停用"}
        elif r["ban_reason"]:
            per_account[em] = {"state": "warn", "label": "封禁/限流"}
        elif r["last_st_refresh_result"] and str(r["last_st_refresh_result"]).lower() not in ("success", "ok", ""):
            per_account[em] = {"state": "warn", "label": "续期异常"}
        else:
            ts = parse_iso_ts(r["at_expires"])
            if ts:
                m = int((ts - now) / 60)
                if m < 0:
                    per_account[em] = {"state": "warn", "label": "AT已过期"}
                else:
                    per_account[em] = {"state": "ok", "label": f"AT剩{m}m"}
            else:
                per_account[em] = {"state": "ok", "label": "在线"}

    tmap = google_tiers or {}
    act_tiers = [tmap[str(r["email"]).strip().lower()] for r in act if r["email"] and str(r["email"]).strip().lower() in tmap]
    tier_tag = _format_tier_summary(act_tiers)
    tier_prefix = f" {tier_tag}" if tier_tag else ""

    emails = ", ".join(
        f"{r['email']}({tmap[str(r['email']).strip().lower()]})"
        if str(r["email"]).strip().lower() in tmap
        else r["email"]
        for r in act
        if r["email"]
    )
    if not act:
        state = "err"
        summary = f"0/{len(rows)} 在线 · 账号已失效"
    elif banned or failed_ref or inactive or expired_at:
        state = "warn"
        reason = "续期告警" if (banned or failed_ref or expired_at) else f"{len(inactive)}号离线"
        summary = f"{len(act)}/{len(rows)}{tier_prefix} 在线 · {pts}分 · {reason}"
    else:
        state = "ok"
        exp_tag = f"AT剩{min_mins}m" if (min_mins is not None and min_mins > 0) else "自动续期"
        summary = f"{len(act)}/{len(rows)}{tier_prefix} 在线 · {pts}分 · {exp_tag}"
    detail_parts = [emails]
    if inactive:
        detail_parts.append(f"离线/停用: {', '.join(inactive)}")
    if banned:
        detail_parts.append(f"封禁/限流: {', '.join(banned)}")
    if failed_ref:
        detail_parts.append(f"续期异常: {', '.join(failed_ref)}")
    if expired_at:
        detail_parts.append(f"AT已过期: {', '.join(expired_at)}")
    return {
        "state": state,
        "summary": summary,
        "detail": " | ".join(p for p in detail_parts if p),
        "credits": pts,
        "bad_emails": bad_emails,
        "per_account": per_account,
    }


def _probe_flowmusic2api(workspace_dir: str, now: float, google_tiers: dict[str, str] | None = None) -> dict[str, Any]:
    db_path = gateway_path(workspace_dir, "FlowMusic2API", "data", "flowmusic2api.db")
    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        cols = {c[1] for c in conn.execute("PRAGMA table_info(accounts)").fetchall()}
        ref_col = "last_refresh_result" if "last_refresh_result" in cols else "'' AS last_refresh_result"
        rows = conn.execute(
            f"SELECT email, is_active, credits, at_expires, consecutive_error_count, subscription_tier, {ref_col} FROM accounts"
        ).fetchall()
    finally:
        conn.close()
    act = [r for r in rows if r["is_active"]]
    inactive = [str(r["email"]).strip() for r in rows if not r["is_active"] and r["email"]]
    pts = sum(int(r["credits"] or 0) for r in act)
    min_mins: int | None = None
    expired_cnt = 0
    expired_emails: list[str] = []
    failed_ref: list[str] = []
    for r in act:
        em = str(r["email"] or "").strip()
        ts = parse_iso_ts(r["at_expires"])
        if ts:
            m = int((ts - now) / 60)
            if m < 0:
                expired_cnt += 1
                if em:
                    expired_emails.append(em)
            min_mins = m if min_mins is None else min(min_mins, m)
        ref_res = str(r["last_refresh_result"] or "").strip()
        if ref_res and ("success" not in ref_res.lower()) and (ref_res.lower() != "ok"):
            if em:
                failed_ref.append(em)

    bad_emails = sorted({e.lower() for e in (inactive + expired_emails + failed_ref) if e})
    per_account: dict[str, dict[str, str]] = {}
    for r in rows:
        em = str(r["email"] or "").strip().lower()
        if not em:
            continue
        if not r["is_active"]:
            per_account[em] = {"state": "err", "label": "离线/停用"}
            continue
        ts = parse_iso_ts(r["at_expires"])
        m = int((ts - now) / 60) if ts else None
        ref_res = str(r["last_refresh_result"] or "").strip()
        ref_bad = bool(ref_res and ("success" not in ref_res.lower()) and (ref_res.lower() != "ok"))
        if m is not None and m < 0:
            per_account[em] = {"state": "err", "label": "AT已过期"}
        elif ref_bad:
            per_account[em] = {"state": "warn", "label": "续期异常"}
        elif m is not None:
            per_account[em] = {"state": "ok", "label": f"AT剩{m}m"}
        else:
            per_account[em] = {"state": "ok", "label": "在线"}

    tmap = dict(google_tiers or {})
    for r in act:
        em = str(r["email"] or "").strip().lower()
        own_t = _normalize_tier_label(r["subscription_tier"])
        if em and own_t:
            tmap[em] = own_t
    act_tiers = [tmap[str(r["email"]).strip().lower()] for r in act if r["email"] and str(r["email"]).strip().lower() in tmap]
    tier_tag = _format_tier_summary(act_tiers)
    tier_prefix = f" {tier_tag}" if tier_tag else ""

    emails = ", ".join(
        f"{r['email']}({tmap[str(r['email']).strip().lower()]})"
        if str(r["email"]).strip().lower() in tmap
        else r["email"]
        for r in act
        if r["email"]
    )
    if not act or expired_cnt == len(act):
        state = "err" if not act else "warn"
        summary = f"{len(act)}/{len(rows)} · Token已过期需刷新"
    elif expired_cnt > 0 or failed_ref or inactive:
        state = "warn"
        reason = f"{expired_cnt}号过期" if expired_cnt > 0 else ("续期告警" if failed_ref else f"{len(inactive)}号离线")
        summary = f"{len(act)}/{len(rows)}{tier_prefix} 在线 · {pts}分 · {reason}"
    else:
        state = "ok"
        exp_tag = f"AT剩{min_mins}m" if (min_mins is not None and min_mins >= 0) else "自动续期"
        summary = f"{len(act)}/{len(rows)}{tier_prefix} 在线 · {pts}分 · {exp_tag}"
    detail_parts = [emails]
    if inactive:
        detail_parts.append(f"离线/停用: {', '.join(inactive)}")
    if expired_emails:
        detail_parts.append(f"AT已过期: {', '.join(expired_emails)}")
    if failed_ref:
        detail_parts.append(f"续期异常: {', '.join(failed_ref)}")
    return {
        "state": state,
        "summary": summary,
        "detail": " | ".join(p for p in detail_parts if p),
        "credits": pts,
        "bad_emails": bad_emails,
        "per_account": per_account,
    }


def _probe_muse2api(workspace_dir: str, get_api_key: Callable[[str], str]) -> dict[str, str]:
    key = get_api_key("muse2api")
    st = _http_get_json(18610, "/admin/status", headers={"Authorization": f"Bearer {key}"} if key else {}, timeout=2.5)
    accs = st.get("accounts") or []
    act = [
        a for a in accs
        if not a.get("disabled") and a.get("status") != "expired" and a.get("has_storage_state", True)
    ]
    expired = [a for a in accs if a.get("status") == "expired" or not a.get("has_storage_state", True)]
    names = ", ".join((a.get("label") or a.get("id") or "") for a in act)
    days = None
    for p in glob.glob(gateway_path(workspace_dir, "muse2api", "data", "profiles", "*", "storage_state.json")):
        d = min_cookie_days_left(p)
        if d is not None:
            days = d if days is None else min(days, d)
    if not act:
        state = "err"
        summary = f"0/{len(accs)} 就绪 · 登录已过期"
    elif expired or (days is not None and days < 1):
        state = "warn"
        summary = f"{len(act)}/{len(accs)} 就绪 · 含过期账号"
    else:
        state = "ok"
        day_tag = f" · 剩{int(days)}天" if (days is not None and days > 0) else ""
        summary = f"{len(act)}/{len(accs)} 就绪 ({names or '无'}){day_tag}"
    return {"state": state, "summary": summary, "detail": names, "min_days": days}


def _normalize_tier_label(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    low = s.lower()
    if "ultra" in low or "tier1p5" in low or "tier_two" in low:
        return "Ultra"
    if "pro" in low or "advanced" in low or "premium" in low:
        return "Pro"
    if "plus" in low:
        return "Plus"
    if "starter" in low:
        return "Starter"
    if "free" in low or "not_paid" in low:
        return "Free"
    return s[:12]


def _format_tier_summary(tiers: list[str]) -> str:
    counts: dict[str, int] = {}
    for t in tiers:
        lbl = _normalize_tier_label(t)
        if lbl:
            counts[lbl] = counts.get(lbl, 0) + 1
    if not counts:
        return ""
    if len(counts) == 1:
        return next(iter(counts.keys()))
    order = {"Ultra": 0, "Pro": 1, "Plus": 2, "Starter": 3, "Free": 4}
    parts = [f"{cnt}{lbl}" for lbl, cnt in sorted(counts.items(), key=lambda kv: (order.get(kv[0], 9), kv[0]))]
    return "/".join(parts)


def _probe_aistudio2api(workspace_dir: str, now: float, google_tiers: dict[str, str] | None = None) -> dict[str, Any]:
    auth_dir = gateway_path(workspace_dir, "AIStudio2API", "auth")
    emails: list[str] = []
    min_days = None
    active_cooldowns: list[str] = []
    tiers: list[str] = []
    tier_map: dict[str, str] = {}
    not_ready_emails: list[str] = []
    api_total = 0
    try:
        api_data = _http_get_json(2048, "/api/accounts", timeout=2.0)
        api_accs = api_data.get("accounts") if isinstance(api_data, dict) else (api_data if isinstance(api_data, list) else [])
        for a in api_accs or []:
            if isinstance(a, dict):
                api_total += 1
                em = str(a.get("label") or a.get("email") or "").strip().lower()
                t = _normalize_tier_label(a.get("benefit_tier") or a.get("tier"))
                if em and t:
                    tier_map[em] = t
                if t:
                    tiers.append(t)
                st = str(a.get("state") or "").strip().lower()
                if a.get("enabled", True) and st and st != "ready" and em:
                    not_ready_emails.append(em)
    except Exception:
        pass
    if os.path.isdir(auth_dir):
        try:
            entries = os.listdir(auth_dir)
        except OSError:
            entries = []
        for fn in entries:
            sub = os.path.join(auth_dir, fn)
            if os.path.isdir(sub) and "@" in fn:
                emails.append(fn)
                d = min_cookie_days_left(os.path.join(sub, "storage-state.json"))
                if d is not None:
                    min_days = d if min_days is None else min(min_days, d)
                rt_file = os.path.join(sub, "runtime-state.json")
                if os.path.isfile(rt_file):
                    try:
                        with open(rt_file, encoding="utf-8") as rf:
                            rtd = json.load(rf)
                        for mname, cd in (rtd.get("cooldowns") or {}).items():
                            until_ts = parse_iso_ts((cd or {}).get("until"))
                            if until_ts and until_ts > now:
                                left_m = max(1, int((until_ts - now) / 60))
                                active_cooldowns.append(f"{fn.split('@')[0]}:{mname}({left_m}m)")
                    except Exception as exc:
                        active_cooldowns.append(f"{fn.split('@')[0]}:状态异常({type(exc).__name__})")
    tier_tag = _format_tier_summary(tiers)
    tier_prefix = f" {tier_tag}" if tier_tag else ""
    ready_cnt = max(0, (api_total or len(emails)) - len(not_ready_emails))
    if not emails:
        state = "err"
        summary = "0 账号 · 未导入"
    elif min_days is not None and min_days <= 0:
        state = "err"
        summary = f"{len(emails)} 账号 · Cookie已过期"
    elif not_ready_emails and ready_cnt == 0:
        state = "err"
        summary = f"0/{len(emails)} 可用 · 需重新登录"
    elif not_ready_emails:
        state = "warn"
        summary = f"{ready_cnt}/{len(emails)}{tier_prefix} 就绪 · {len(not_ready_emails)}号掉线"
    elif active_cooldowns:
        state = "ok"
        day_tag = f" · 剩{int(min_days)}天" if (min_days is not None and min_days > 0) else ""
        summary = f"{len(emails)}/{len(emails)}{tier_prefix} 正常{day_tag} · {len(active_cooldowns)}模型429"
    else:
        state = "ok"
        day_tag = f" · 剩{int(min_days)}天" if (min_days is not None and min_days > 0) else ""
        summary = f"{len(emails)}/{len(emails)}{tier_prefix} 正常{day_tag}"
    gmap = google_tiers or {}
    has_plus_as_free = False
    detail_items: list[str] = []
    for e in emails:
        el = e.lower()
        t = tier_map.get(el)
        gt = gmap.get(el)
        if t == "Free" and gt and gt != "Free":
            has_plus_as_free = True
            detail_items.append(f"{e}(AIStudio:Free/订阅{gt})")
        elif t:
            detail_items.append(f"{e}({t})")
        else:
            detail_items.append(e)
    detail = ", ".join(detail_items)
    if not_ready_emails:
        detail += f" | 需重新登录: {', '.join(not_ready_emails)}"
    if has_plus_as_free:
        detail += " | 注: Plus 账号在 AI Studio 按 Free 权益计"
    if active_cooldowns:
        detail += f" | 冷却: {', '.join(active_cooldowns)}"
    per_account: dict[str, dict[str, str]] = {}
    not_ready_set = set(not_ready_emails)
    for e in emails:
        el = e.lower()
        d_acc = min_cookie_days_left(os.path.join(auth_dir, e, "storage-state.json"))
        if el in not_ready_set:
            per_account[el] = {"state": "err", "label": "需重新登录"}
        elif d_acc is not None and d_acc <= 0:
            per_account[el] = {"state": "err", "label": "Cookie已过期"}
        elif d_acc is not None and d_acc <= 7:
            per_account[el] = {"state": "warn", "label": f"剩{int(d_acc)}天"}
        elif d_acc is not None:
            per_account[el] = {"state": "ok", "label": f"剩{int(d_acc)}天"}
        else:
            per_account[el] = {"state": "ok", "label": "正常"}
    for el in not_ready_set:
        if el not in per_account:
            per_account[el] = {"state": "err", "label": "需重新登录"}
    return {
        "state": state,
        "summary": summary,
        "detail": detail,
        "min_days": min_days,
        "bad_emails": sorted(not_ready_set),
        "per_account": per_account,
    }


def _probe_vids2api(workspace_dir: str) -> dict[str, Any]:
    """探测内置 Vids2API（:8687）账号池与图片/视频/语音剩余配额。"""
    db_path = gateway_path(workspace_dir, "Vids2API", "data", "vids2api.db")
    if not os.path.isfile(db_path):
        return {"state": "warn", "summary": "未导入账号", "detail": "请在 Vids2API 后台（:8687/manage）导入 Google Cookie 或使用扩展同步", "total": 0}
    try:
        conn = sqlite3.connect(db_path, timeout=2)
        try:
            rows = conn.execute(
                "SELECT email, is_active, status, quota_image_available, quota_video_available, quota_speech_available, last_error FROM accounts"
            ).fetchall()
        finally:
            conn.close()
    except Exception as e:
        return {"state": "warn", "summary": "数据库读取异常", "detail": str(e)[:100], "total": 0}
    if not rows:
        return {"state": "warn", "summary": "0 个账号（待导入）", "detail": "请打开 Vids2API 后台导入 Google 账号 Cookie", "total": 0}
    total = len(rows)
    active = sum(1 for r in rows if int(r[1] or 0) == 1 and str(r[2] or "").lower() not in ("banned", "error", "expired"))
    bad_emails = [
        str(r[0]).strip().lower()
        for r in rows
        if r[0] and (int(r[1] or 0) == 0 or str(r[2] or "").lower() in ("banned", "error", "expired"))
    ]
    q_img = sum(int(r[3]) for r in rows if r[3] is not None)
    q_vid = sum(int(r[4]) for r in rows if r[4] is not None)
    q_tts = sum(int(r[5]) for r in rows if r[5] is not None)
    quota_note = f" · 图{q_img}/视{q_vid}/音{q_tts}" if (q_img or q_vid or q_tts) else ""
    state = "ok" if active > 0 else "err"
    summary = f"{active}/{total} 在线{quota_note}" if active > 0 else f"0/{total} 可用"
    per_account: dict[str, dict[str, str]] = {}
    for r in rows:
        em = str(r[0] or "").strip().lower()
        if not em:
            continue
        is_ok = int(r[1] or 0) == 1 and str(r[2] or "").lower() not in ("banned", "error", "expired")
        per_account[em] = {
            "state": "ok" if is_ok else "err",
            "label": "正常" if is_ok else (str(r[2] or "异常")),
        }
    detail_lines = [f"{r[0] or 'account'}: {r[2] or 'active'}" + (f" ({r[6][:40]})" if r[6] else "") for r in rows[:6]]
    return {"state": state, "summary": summary, "detail": "\n".join(detail_lines), "total": total, "active": active, "bad_emails": bad_emails, "per_account": per_account}


def _probe_gemini2api(workspace_dir: str) -> dict[str, str]:
    avail = 0
    total_acc = 0
    try:
        rz = _http_get_json(8007, "/readyz", timeout=2.0)
        avail = int(rz.get("available") or 0)
        total_acc = int(rz.get("accounts") or 0)
    except Exception:
        avail = 0

    emails: list[str] = []
    tiers: list[str] = []
    tier_map: dict[str, str] = {}
    not_ready_emails: list[str] = []
    try:
        api_data = _http_get_json(8007, "/api/accounts", timeout=2.0)
        api_accs = api_data.get("accounts") if isinstance(api_data, dict) else (api_data if isinstance(api_data, list) else [])
        for a in api_accs or []:
            if isinstance(a, dict):
                em = str(a.get("email") or "").strip()
                t = _normalize_tier_label(a.get("tier") or a.get("plan"))
                if em and em not in emails:
                    emails.append(em)
                if em and t:
                    tier_map[em.lower()] = t
                if t:
                    tiers.append(t)
                st = str(a.get("state") or "").strip().lower()
                if a.get("enabled", True) and st and st != "ready" and em:
                    not_ready_emails.append(em.lower())
    except Exception:
        pass

    if not emails:
        log_path = gateway_path(workspace_dir, "Gemini2API", "service.stderr.log")
        if os.path.isfile(log_path):
            try:
                with open(log_path, encoding="utf-8", errors="ignore") as f:
                    for m in re.finditer(r"邮箱=([^\s|]+)", f.read()):
                        if m.group(1) not in emails:
                            emails.append(m.group(1))
            except OSError:
                emails = []
    if not total_acc:
        total_acc = len(emails)
        avail = len(emails)

    min_days = None
    for p in glob.glob(gateway_path(workspace_dir, "Gemini2API", "auth", "*", "storage-state.json")):
        d = min_cookie_days_left(p)
        if d is not None:
            min_days = d if min_days is None else min(min_days, d)

    tier_tag = _format_tier_summary(tiers)
    tier_prefix = f" {tier_tag}" if tier_tag else ""
    if total_acc == 0 or avail == 0:
        state = "err"
        summary = f"0/{total_acc} 可用 · 需重新登录"
    elif avail < total_acc or (min_days is not None and min_days <= 3):
        state = "warn"
        summary = f"{avail}/{total_acc}{tier_prefix} 可用 · 含异常"
    else:
        state = "ok"
        day_tag = f" · 剩{int(min_days)}天" if (min_days is not None and min_days > 0) else ""
        summary = f"{avail}/{total_acc}{tier_prefix} 正常{day_tag}"
    per_account: dict[str, dict[str, str]] = {}
    not_ready_set = set(not_ready_emails)
    gm_days_map: dict[str, float] = {}
    for p in glob.glob(gateway_path(workspace_dir, "Gemini2API", "auth", "*", "storage-state.json")):
        folder_name = os.path.basename(os.path.dirname(p)).strip().lower()
        d_acc = min_cookie_days_left(p)
        if d_acc is not None:
            gm_days_map[folder_name] = d_acc
    for e in emails:
        el = e.lower()
        d_acc = gm_days_map.get(el)
        if d_acc is None:
            alt = re.sub(r"[^a-z0-9]+", "-", el).strip("-")
            d_acc = gm_days_map.get(alt, min_days)
        if el in not_ready_set:
            per_account[el] = {"state": "err", "label": "需重新登录"}
        elif d_acc is not None and d_acc <= 0:
            per_account[el] = {"state": "err", "label": "Cookie已过期"}
        elif d_acc is not None and d_acc <= 3:
            per_account[el] = {"state": "warn", "label": f"剩{int(d_acc)}天"}
        elif d_acc is not None:
            per_account[el] = {"state": "ok", "label": f"剩{int(d_acc)}天"}
        else:
            per_account[el] = {"state": "ok", "label": "正常"}
    detail = ", ".join(f"{e}({tier_map[e.lower()]})" if e.lower() in tier_map else e for e in emails)
    return {
        "state": state,
        "summary": summary,
        "detail": detail,
        "min_days": min_days,
        "bad_emails": sorted(not_ready_set),
        "per_account": per_account,
    }


def refresh_accounts_once(
    services: list[dict[str, Any]],
    workspace_dir: str,
    runtime_cache: dict[str, dict[str, Any]],
    account_cache: dict[str, dict[str, Any]],
    last_alert_state: dict[str, str],
    get_api_key: Callable[[str], str],
    notify_tray: Callable[[str, str], Any],
    low_credit_warn: int = 0,
    cookie_expire_warn_days: float = 0.0,
) -> None:
    now = time.time()
    google_tiers = _get_google_tier_map(workspace_dir)
    if google_tiers:
        sync_flow2api_paygate_tiers(workspace_dir, google_tiers)
        get_gateway_tier_capabilities(workspace_dir, force_refresh=True)
    for svc in services:
        sid = svc["id"]
        rt = runtime_cache.get(sid) or {}
        if not rt.get("running"):
            account_cache[sid] = {"state": "offline", "summary": "未运行", "detail": ""}
            continue
        try:
            if sid == "flow2api":
                account_cache[sid] = _probe_flow2api(workspace_dir, now, google_tiers=google_tiers)
            elif sid == "flowmusic2api":
                account_cache[sid] = _probe_flowmusic2api(workspace_dir, now, google_tiers=google_tiers)
            elif sid == "muse2api":
                account_cache[sid] = _probe_muse2api(workspace_dir, get_api_key)
            elif sid == "aistudio2api":
                account_cache[sid] = _probe_aistudio2api(workspace_dir, now, google_tiers=google_tiers)
            elif sid == "vids2api":
                account_cache[sid] = _probe_vids2api(workspace_dir)
            elif sid == "gemini2api":
                account_cache[sid] = _probe_gemini2api(workspace_dir)
        except Exception as e:
            account_cache[sid] = {"state": "warn", "summary": "读取异常", "detail": str(e)[:80]}

        acc = account_cache.get(sid) or {}
        cur_state = acc.get("state", "ok")
        prev_state = last_alert_state.get(sid, "ok")
        last_alert_state[sid] = cur_state
        if cur_state == "err" and prev_state != "err":
            notify_tray(
                f"⚠ {svc['name']} 登录态异常",
                f"{acc.get('summary', '')}，请及时打开后台续登。",
            )

        # 低额度预警（去重，避免每次轮询重复弹窗）
        if low_credit_warn > 0 and sid in ("flow2api", "flowmusic2api") and isinstance(acc.get("credits"), (int, float)):
            pts = int(acc["credits"])
            ckey = f"low_credit:{sid}"
            is_low = pts < low_credit_warn
            prev_low = last_alert_state.get(ckey) == "low"
            last_alert_state[ckey] = "low" if is_low else "ok"
            if is_low and not prev_low:
                notify_tray(
                    f"⚠ {svc['name']} 剩余积分偏低",
                    f"当前仅剩 {pts} 分（低于预警阈值 {low_credit_warn} 分）。",
                )

        # Cookie 临期预警
        if cookie_expire_warn_days > 0 and isinstance(acc.get("min_days"), (int, float)):
            mdays = float(acc["min_days"])
            ekey = f"cookie_exp:{sid}"
            is_exp = 0 < mdays <= cookie_expire_warn_days
            prev_exp = last_alert_state.get(ekey) == "exp"
            last_alert_state[ekey] = "exp" if is_exp else "ok"
            if is_exp and not prev_exp:
                notify_tray(
                    f"⚠ {svc['name']} Cookie 即将过期",
                    f"最短有效 Cookie 仅剩 {mdays:.1f} 天（预警阈值 {cookie_expire_warn_days:g} 天），请及时续登。",
                )


def deep_inspect_accounts(
    services: list[dict[str, Any]],
    workspace_dir: str,
    runtime_cache: dict[str, dict[str, Any]],
    account_cache: dict[str, dict[str, Any]],
    last_alert_state: dict[str, str],
    get_api_key: Callable[[str], str],
    notify_tray: Callable[[str, str], Any],
    bump_seq: Callable[[], int],
    low_credit_warn: int = 0,
    cookie_expire_warn_days: float = 0.0,
) -> tuple[bool, str]:
    notes: list[str] = []
    try:
        ais = _http_get_json(2048, "/api/accounts", timeout=3.0)
        ais_accs = ais.get("accounts") if isinstance(ais, dict) else (ais if isinstance(ais, list) else [])
        ais_ok = sum(1 for a in (ais_accs or []) if isinstance(a, dict) and a.get("enabled", True) and a.get("state") == "ready")
        notes.append(f"AIStudio({ais_ok}/{len(ais_accs or [])}就绪)")
    except Exception as exc:
        notes.append(f"AIStudio(离线:{type(exc).__name__})")

    try:
        gz = _http_get_json(8007, "/readyz", timeout=3.0)
        notes.append(f"Gemini({gz.get('available', 0)}/{gz.get('accounts', 0)}就绪)")
    except Exception as exc:
        notes.append(f"Gemini(离线:{type(exc).__name__})")

    try:
        fm = _probe_flowmusic2api(workspace_dir, time.time())
        notes.append(f"FlowMusic({fm.get('credits', 0)}分)")
    except Exception as exc:
        notes.append(f"FlowMusic(异常:{type(exc).__name__})")

    try:
        fh = _http_get_json(8009, "/health", timeout=3.0)
        exp = int(fh.get("tokens_expired") or 0)
        act = int(fh.get("active_tokens") or 0)
        notes.append(f"Flow({act}在线/{exp}过期)")
    except Exception as exc:
        notes.append(f"Flow(离线:{type(exc).__name__})")

    try:
        key = get_api_key("muse2api")
        st = _http_get_json(18610, "/admin/status", headers={"Authorization": f"Bearer {key}"} if key else {}, timeout=3.0)
        accs = st.get("accounts") or []
        ok_cnt = sum(
            1 for a in accs
            if not a.get("disabled") and a.get("status") != "expired" and a.get("has_storage_state", True)
        )
        notes.append(f"Muse({ok_cnt}/{len(accs)}就绪)")
    except Exception as exc:
        notes.append(f"Muse(离线:{type(exc).__name__})")

    refresh_accounts_once(
        services,
        workspace_dir,
        runtime_cache,
        account_cache,
        last_alert_state,
        get_api_key,
        notify_tray,
        low_credit_warn=low_credit_warn,
        cookie_expire_warn_days=cookie_expire_warn_days,
    )
    bump_seq()
    summary = " · ".join(notes) if notes else "已完成全量过期与冷却扫描"
    return True, f"深度巡检完成：{summary}"
