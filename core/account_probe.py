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


def _get_google_tier_map() -> dict[str, str]:
    """聚合 AIStudio2API / Gemini2API 中各 Google 账号的真实订阅等级。"""
    tier_map: dict[str, str] = {}
    for port, email_key, tier_key in (
        (8007, "email", "tier"),
        (2048, "label", "benefit_tier"),
    ):
        try:
            api_data = _http_get_json(port, "/api/accounts", timeout=1.8)
            api_accs = api_data.get("accounts") if isinstance(api_data, dict) else (api_data if isinstance(api_data, list) else [])
            for a in api_accs or []:
                if not isinstance(a, dict):
                    continue
                em = str(a.get(email_key) or a.get("email") or "").strip().lower()
                t = _normalize_tier_label(a.get(tier_key) or a.get("tier"))
                if em and t and (em not in tier_map or tier_map[em] == "Free"):
                    tier_map[em] = t
        except Exception:
            pass
    return tier_map


def _probe_flow2api(workspace_dir: str, now: float, google_tiers: dict[str, str] | None = None) -> dict[str, str]:
    db_path = os.path.join(workspace_dir, r"Gateway\Flow2API\data\flow.db")
    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT email, is_active, credits, at_expires, last_st_refresh_result, ban_reason FROM tokens"
        ).fetchall()
    finally:
        conn.close()
    act = [r for r in rows if r["is_active"]]
    pts = sum(int(r["credits"] or 0) for r in act)
    banned = [r["email"] for r in rows if r["ban_reason"]]
    failed_ref = [
        r["email"]
        for r in act
        if r["last_st_refresh_result"]
        and str(r["last_st_refresh_result"]).lower() not in ("success", "ok", "")
    ]
    min_mins: int | None = None
    for r in act:
        ts = parse_iso_ts(r["at_expires"])
        if ts:
            m = int((ts - now) / 60)
            min_mins = m if min_mins is None else min(min_mins, m)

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
    elif banned or failed_ref:
        state = "warn"
        summary = f"{len(act)}/{len(rows)}{tier_prefix} 在线 · {pts}分 · 续期告警"
    else:
        state = "ok"
        exp_tag = f"AT剩{min_mins}m" if (min_mins is not None and min_mins > 0) else "自动续期"
        summary = f"{len(act)}/{len(rows)}{tier_prefix} 在线 · {pts}分 · {exp_tag}"
    detail_parts = [emails]
    if banned:
        detail_parts.append(f"封禁/限流: {', '.join(banned)}")
    if failed_ref:
        detail_parts.append(f"续期异常: {', '.join(failed_ref)}")
    return {"state": state, "summary": summary, "detail": " | ".join(p for p in detail_parts if p), "credits": pts}


def _probe_flowmusic2api(workspace_dir: str, now: float, google_tiers: dict[str, str] | None = None) -> dict[str, str]:
    db_path = os.path.join(workspace_dir, r"Gateway\FlowMusic2API\data\flowmusic2api.db")
    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT email, is_active, credits, at_expires, consecutive_error_count, subscription_tier FROM accounts"
        ).fetchall()
    finally:
        conn.close()
    act = [r for r in rows if r["is_active"]]
    pts = sum(int(r["credits"] or 0) for r in act)
    min_mins: int | None = None
    expired_cnt = 0
    for r in act:
        ts = parse_iso_ts(r["at_expires"])
        if ts:
            m = int((ts - now) / 60)
            if m < 0:
                expired_cnt += 1
            min_mins = m if min_mins is None else min(min_mins, m)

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
    else:
        state = "ok"
        exp_tag = f"AT剩{min_mins}m" if (min_mins is not None and min_mins >= 0) else "自动续期"
        summary = f"{len(act)}/{len(rows)}{tier_prefix} 在线 · {pts}分 · {exp_tag}"
    return {"state": state, "summary": summary, "detail": emails, "credits": pts}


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
    for p in glob.glob(os.path.join(workspace_dir, r"Gateway\muse2api\data\profiles\*\storage_state.json")):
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
    auth_dir = os.path.join(workspace_dir, r"Gateway\AIStudio2API\auth")
    emails: list[str] = []
    min_days = None
    active_cooldowns: list[str] = []
    tiers: list[str] = []
    tier_map: dict[str, str] = {}
    try:
        api_data = _http_get_json(2048, "/api/accounts", timeout=2.0)
        api_accs = api_data.get("accounts") if isinstance(api_data, dict) else (api_data if isinstance(api_data, list) else [])
        for a in api_accs or []:
            if isinstance(a, dict):
                em = str(a.get("label") or a.get("email") or "").strip().lower()
                t = _normalize_tier_label(a.get("benefit_tier") or a.get("tier"))
                if em and t:
                    tier_map[em] = t
                if t:
                    tiers.append(t)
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
    if not emails:
        state = "err"
        summary = "0 账号 · 未导入"
    elif min_days is not None and min_days <= 0:
        state = "err"
        summary = f"{len(emails)} 账号 · Cookie已过期"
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
    if has_plus_as_free:
        detail += " | 注: Plus 账号在 AI Studio 按 Free 权益计"
    if active_cooldowns:
        detail += f" | 冷却: {', '.join(active_cooldowns)}"
    return {"state": state, "summary": summary, "detail": detail, "min_days": min_days}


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
    except Exception:
        pass

    if not emails:
        log_path = os.path.join(workspace_dir, r"Gateway\Gemini2API\service.stderr.log")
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
    for p in glob.glob(os.path.join(workspace_dir, r"Gateway\Gemini2API\auth\*\storage-state.json")):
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
    detail = ", ".join(f"{e}({tier_map[e.lower()]})" if e.lower() in tier_map else e for e in emails)
    return {"state": state, "summary": summary, "detail": detail, "min_days": min_days}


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
    google_tiers = _get_google_tier_map()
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
