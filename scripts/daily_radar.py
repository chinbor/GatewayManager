#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""插件化多源巡检雷达（零第三方依赖）。

采集三类信号并生成标准化的 Markdown 看板 + 机读 JSON 摘要，供 GitHub Actions
自动更新固定看板 Issue，并供 T3 Code / Claude Code / Codex / Cursor 等任意 ADE 客户端消费：
1. upstream_repos : 各底层 *2api 上游仓库的新 commits / Releases；
2. self_repo      : 本仓库新增与活跃的 Open Issues / Open PRs；
3. social_feeds   : 社交媒体与社区反馈源（支持 RSS/Atom 与标准 JSON Feed，如 X/Twitter RSSHub、Reddit 等）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

USER_AGENT = "GatewayManager-DailyRadar/1.1"
MAX_ISSUE_BODY_CHARS = 62000
RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}
BREAKING_KEYWORDS = (
    "breaking",
    "deprecated",
    "remove",
    "removed",
    "model",
    "auth",
    "cookie",
    "token",
    "tier",
    "paygate",
    "as29s",
    "ogiz0b",
    "rpc",
    "403",
    "404",
    "下架",
    "废弃",
    "鉴权",
    "模型",
)


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _parse_iso(ts: str) -> dt.datetime | None:
    if not ts:
        return None
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def _parse_rfc2822_or_iso(ts: str) -> dt.datetime | None:
    parsed = _parse_iso(ts)
    if parsed is not None:
        return parsed
    try:
        parsed = email.utils.parsedate_to_datetime(ts)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        return None


def _http_get(url: str, headers: dict[str, str] | None = None, timeout: float = 20.0, retries: int = 2) -> bytes:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code not in RETRYABLE_HTTP_CODES or attempt >= retries:
                raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt >= retries:
                raise
        time.sleep(float(attempt + 1))
    assert last_exc is not None
    raise last_exc


def _gh_api_get(path: str, token: str = "") -> Any:
    url = f"https://api.github.com{path}"
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    raw = _http_get(url, headers=headers)
    return json.loads(raw.decode("utf-8", "replace"))


def _gh_api_request(method: str, path: str, payload: dict[str, Any], token: str, retries: int = 2) -> Any:
    url = f"https://api.github.com{path}"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                body = resp.read().decode("utf-8", "replace")
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code not in RETRYABLE_HTTP_CODES or attempt >= retries:
                raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt >= retries:
                raise
        time.sleep(float(attempt + 1))
    assert last_exc is not None
    raise last_exc


def _is_high_signal_commit(message: str) -> bool:
    low = (message or "").lower()
    return any(k in low for k in BREAKING_KEYWORDS)


def collect_upstream_repo(
    item: dict[str, Any],
    since: dt.datetime,
    token: str = "",
) -> dict[str, Any]:
    repo = item["repo"]
    branch = item.get("branch") or "main"
    synced_sha = str(item.get("synced_sha") or "").strip()
    watch_paths = [str(p).strip().lower() for p in (item.get("watch_paths") or []) if str(p).strip()]
    since_iso = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    result: dict[str, Any] = {
        "id": item.get("id") or repo,
        "name": item.get("name") or repo,
        "repo": repo,
        "branch": branch,
        "synced_sha": synced_sha,
        "mode": "compare" if synced_sha else "since",
        "ahead_by": 0,
        "truncated_commits": 0,
        "commits": [],
        "changed_files": [],
        "watched_files": [],
        "releases": [],
        "latest_release": None,
        "error": "",
    }

    def _parse_commit(c: dict[str, Any]) -> dict[str, Any]:
        sha = str(c.get("sha") or "")[:7]
        commit_obj = c.get("commit") or {}
        msg_first = str(commit_obj.get("message") or "").splitlines()[0].strip()
        author = str(((commit_obj.get("author") or {}).get("name")) or "")
        date = str(((commit_obj.get("author") or {}).get("date")) or "")
        html_url = str(c.get("html_url") or f"https://github.com/{repo}/commit/{sha}")
        return {
            "sha": sha,
            "title": msg_first,
            "author": author,
            "date": date,
            "url": html_url,
            "high_signal": _is_high_signal_commit(msg_first),
        }

    used_compare = False
    base_commit_dt: dt.datetime | None = None
    if synced_sha:
        try:
            cmp_data = _gh_api_get(f"/repos/{repo}/compare/{synced_sha}...{branch}", token=token)
            if isinstance(cmp_data, dict) and "commits" in cmp_data:
                if cmp_data.get("status") in ("behind", "diverged"):
                    raise ValueError("baseline is not an ancestor")
                raw_commits = list(cmp_data.get("commits") or [])
                ahead_by = int(cmp_data.get("ahead_by") or len(raw_commits))
                result["ahead_by"] = ahead_by
                result["truncated_commits"] = max(0, ahead_by - len(raw_commits))
                raw_commits.reverse()  # 最新提交排前，保留 Compare API 返回的全部提交（最多 250 条）
                result["commits"] = [_parse_commit(c) for c in raw_commits]
                files = [str(f.get("filename") or "") for f in (cmp_data.get("files") or []) if isinstance(f, dict) and f.get("filename")]
                result["changed_files"] = files
                if watch_paths:
                    result["watched_files"] = [fn for fn in files if any(wp in fn.lower() for wp in watch_paths)]
                base_commit = cmp_data.get("base_commit") or {}
                base_meta = base_commit.get("commit") or {}
                base_ts = str(((base_meta.get("committer") or {}).get("date")) or ((base_meta.get("author") or {}).get("date")) or "")
                base_commit_dt = _parse_iso(base_ts)
                used_compare = True
            else:
                raise ValueError("invalid compare response")
        except Exception as exc:
            result["mode"] = "since_fallback"
            result["error"] = f"compare({synced_sha}...{branch}) failed, fallback to time window: {exc}"

    if not used_compare:
        try:
            q = urllib.parse.urlencode({"sha": branch, "since": since_iso, "per_page": 100})
            commits = _gh_api_get(f"/repos/{repo}/commits?{q}", token=token)
            if isinstance(commits, list):
                result["commits"] = [_parse_commit(c) for c in commits]
                result["ahead_by"] = len(result["commits"])
        except Exception as exc:
            result["error"] = (result["error"] + f" commits fetch failed: {exc}").strip()

    release_cutoff = base_commit_dt if base_commit_dt is not None else since
    try:
        rels = _gh_api_get(f"/repos/{repo}/releases?per_page=5", token=token)
        if not isinstance(rels, list):
            raise ValueError("invalid releases response")
        if rels:
            top = rels[0]
            result["latest_release"] = {
                "tag": str(top.get("tag_name") or ""),
                "name": str(top.get("name") or top.get("tag_name") or ""),
                "url": str(top.get("html_url") or ""),
                "published_at": str(top.get("published_at") or top.get("created_at") or ""),
            }
            for r in rels:
                pub = _parse_iso(str(r.get("published_at") or r.get("created_at") or ""))
                if pub and pub > release_cutoff:
                    result["releases"].append({
                        "tag": str(r.get("tag_name") or ""),
                        "name": str(r.get("name") or r.get("tag_name") or ""),
                        "url": str(r.get("html_url") or ""),
                        "published_at": str(r.get("published_at") or r.get("created_at") or ""),
                    })
    except Exception as exc:
        result["error"] = (result["error"] + f" releases fetch failed: {exc}").strip()
    return result


def collect_self_issues(repo: str, board_label: str, since: dt.datetime, token: str = "",
                        max_pages: int = 10) -> dict[str, Any]:
    """独立读取 PR，按仓库分页拉取讨论与代码行评论，保留部分成功结果。"""
    out = {"repo": repo, "issues": [], "prs": [], "error": "", "errors": {}}
    if not repo:
        out["error"] = "missing self_repo"
        return out
    entries = {}
    excluded = set()

    def pages(endpoint, params):
        try:
            for page in range(1, max_pages + 1):
                query = urllib.parse.urlencode({**params, "per_page": 100, "page": page})
                rows = _gh_api_get(f"/repos/{repo}/{endpoint}?{query}", token=token)
                if not isinstance(rows, list):
                    raise ValueError("invalid response")
                yield from rows
                if len(rows) < 100:
                    return
            out["errors"][endpoint] = "page limit reached"
        except Exception as exc:
            out["errors"][endpoint] = f"{type(exc).__name__}: {exc}"

    for endpoint in ("issues", "pulls"):
        for item in pages(endpoint, {"state": "open", "sort": "updated", "direction": "desc"}):
            number = item["number"]
            labels = [x["name"] for x in item.get("labels", []) if isinstance(x, dict)]
            if board_label in labels:
                excluded.add(number)
                entries.pop(number, None)
            if number in excluded:
                continue
            updated = _parse_iso(item.get("updated_at") or "")
            previous = entries.get(number, {})
            entries[number] = {
                "kind": "prs" if endpoint == "pulls" or "pull_request" in item else "issues",
                "number": number, "labels": labels, "title": item.get("title", ""),
                "url": item.get("html_url", ""), "author": (item.get("user") or {}).get("login", ""),
                "created_at": item.get("created_at"), "updated_at": item.get("updated_at"),
                "recent": bool(updated and updated >= since),
                "comments": item.get("comments", previous.get("comments")),
                "latest_comments": [],
                "body_preview": " ".join((item.get("body") or "").split())[:200],
            }
    for endpoint, field in (("issues/comments", "issue_url"), ("pulls/comments", "pull_request_url")):
        for cm in pages(endpoint, {"since": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                   "sort": "updated", "direction": "desc"}):
            number = cm.get(field, "").rsplit("/", 1)[-1]
            if number.isdigit() and int(number) in entries:
                entries[int(number)]["latest_comments"].append({
                    "kind": endpoint, "author": (cm.get("user") or {}).get("login", ""),
                    "created_at": cm.get("created_at"), "updated_at": cm.get("updated_at"),
                    "body_preview": " ".join((cm.get("body") or "").split())[:180],
                })
    for entry in entries.values():
        entry["latest_comments"].sort(key=lambda c: c["updated_at"] or c["created_at"] or "")
        out[entry.pop("kind")].append(entry)
    out["error"] = " | ".join(f"{key}: {value}" for key, value in out["errors"].items())
    return out


def parse_rss_items(xml_bytes: bytes, since: dt.datetime, keywords: list[str] | None = None) -> list[dict[str, Any]]:
    """解析标准 RSS 2.0 / Atom XML（可用于 RSSHub 抓取 X/Twitter、Reddit、论坛帖子等）。"""
    kw_low = [k.strip().lower() for k in (keywords or []) if k and k.strip()]
    root = ET.fromstring(xml_bytes)
    items: list[dict[str, Any]] = []

    def _strip_ns(tag: str) -> str:
        return tag.split("}", 1)[-1] if "}" in tag else tag

    # RSS 2.0 <item> 或 Atom <entry>
    nodes = [el for el in root.iter() if _strip_ns(el.tag) in ("item", "entry")]
    for node in nodes:
        title = ""
        link = ""
        pub_raw = ""
        summary = ""
        author = ""
        for child in list(node):
            ctag = _strip_ns(child.tag)
            text = (child.text or "").strip()
            if ctag == "title" and not title:
                title = text
            elif ctag == "link" and not link:
                link = (child.attrib.get("href") or text).strip()
            elif ctag in ("pubDate", "published", "updated") and not pub_raw:
                pub_raw = text
            elif ctag in ("description", "summary", "content") and not summary:
                summary = re.sub(r"<[^>]+>", " ", text)
                summary = re.sub(r"\s+", " ", summary).strip()
            elif ctag in ("author", "creator") and not author:
                author = text or "".join(child.itertext()).strip()
        pub_dt = _parse_rfc2822_or_iso(pub_raw) if pub_raw else None
        if pub_dt and pub_dt < since:
            continue
        haystack = f"{title} {summary}".lower()
        if kw_low and not any(k in haystack for k in kw_low):
            continue
        items.append({
            "title": title[:160] or "(无标题)",
            "url": link,
            "author": author[:60],
            "published_at": pub_dt.isoformat() if pub_dt else pub_raw,
            "summary": summary[:220],
        })
    return items[:25]


def collect_social_feed(feed: dict[str, Any], since: dt.datetime) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": feed.get("id") or "social",
        "name": feed.get("name") or feed.get("id") or "Social Feed",
        "type": feed.get("type") or "rss",
        "enabled": bool(feed.get("enabled", False)),
        "items": [],
        "error": "",
    }
    url = str(feed.get("url") or "").strip()
    if out["enabled"] and not url:
        out["error"] = "missing feed URL"
    if not out["enabled"] or not url:
        return out
    keywords = list(feed.get("keywords") or [])
    try:
        raw = _http_get(url, timeout=20.0)
        if out["type"] == "json_feed":
            data = json.loads(raw.decode("utf-8", "replace"))
            raw_items = data.get("items") if isinstance(data, dict) else data
            if not isinstance(raw_items, list):
                raise ValueError("missing feed items")
            kw_low = [k.strip().lower() for k in keywords if k and k.strip()]
            for it in raw_items or []:
                if not isinstance(it, dict):
                    continue
                pub_raw = str(it.get("date_published") or it.get("created_at") or "")
                pub_dt = _parse_rfc2822_or_iso(pub_raw) if pub_raw else None
                if pub_dt and pub_dt < since:
                    continue
                title = str(it.get("title") or "").strip()
                summary = re.sub(r"\s+", " ", str(it.get("summary") or it.get("content_text") or "")).strip()
                if kw_low and not any(k in f"{title} {summary}".lower() for k in kw_low):
                    continue
                out["items"].append({
                    "title": title[:160] or "(无标题)",
                    "url": str(it.get("url") or ""),
                    "author": str((it.get("author") or {}).get("name") if isinstance(it.get("author"), dict) else it.get("author") or "")[:60],
                    "published_at": pub_dt.isoformat() if pub_dt else pub_raw,
                    "summary": summary[:220],
                })
            out["items"] = out["items"][:25]
        else:
            out["items"] = parse_rss_items(raw, since, keywords=keywords)
    except Exception as exc:
        out["error"] = f"feed fetch failed: {exc}"
    return out


def render_markdown_report(snapshot: dict[str, Any]) -> str:
    now_str = snapshot["generated_at"]
    hours = snapshot["lookback_hours"]
    lines: list[str] = [
        f"# Daily Radar 每日多源巡检看板",
        "",
        f"> 更新时间（UTC）：`{now_str}` · 回溯窗口：过去 **{hours} 小时**",
        "> 本文档由 GitHub Actions 自动采集并标准化，供 **T3 Code / Claude Code / Codex / Cursor** 等任意 ADE 客户端直接读取并生成《每日开发迭代清单》（参考 `docs/daily-triage-prompt.md`）。",
        "",
        "---",
        "",
        "## 一、底层 `*2api` 上游仓库更新",
        "",
    ]

    total_commits = 0
    high_signal_commits = 0
    for up in snapshot.get("upstreams") or []:
        commits = up.get("commits") or []
        ahead_by = int(up.get("ahead_by") if up.get("ahead_by") is not None else len(commits))
        truncated = int(up.get("truncated_commits") or 0)
        rels = up.get("releases") or []
        watched = up.get("watched_files") or []
        changed = up.get("changed_files") or []
        synced = up.get("synced_sha") or ""
        total_commits += ahead_by
        hs = sum(1 for c in commits if c.get("high_signal"))
        high_signal_commits += hs
        base_tag = f" · 基线 `{synced}...{up.get('branch', 'main')}`" if synced else ""
        badge = f"🔴 高信号 {hs} / 未同步 {ahead_by} 提交" if hs else (f"🟢 未同步 {ahead_by} 提交" if ahead_by else "✅ 与 main 同步")
        if up.get("error") or up.get("mode") in ("since", "since_fallback"):
            badge = "⚠️ 数据不完整"
        lines.append(f"### {up['name']} (`{up['repo']}`{base_tag}) — {badge}")
        if up.get("error"):
            lines.append(f"- ⚠️ 抓取异常：`{up['error']}`")
        if truncated > 0:
            lines.append(f"- ⚠️ 上游领先已超过 GitHub Compare API 250 条上限（总计领先 {ahead_by} 条，当前展示最新 {len(commits)} 条），建议尽快同步并推进 `synced_sha`。")
        if watched:
            lines.append(f"- 📂 命中关键源码路径（{len(watched)}/{len(changed)} 个变动文件）：`{'`, `'.join(watched[:8])}`" + (f" ... (+{len(watched) - 8})" if len(watched) > 8 else ""))
        for r in rels:
            lines.append(f"- 🚀 新 Release：[{r['name']}]({r['url']}) (`{r['tag']}`)")
        for c in commits[:15]:
            flag = "🔴 " if c.get("high_signal") else ""
            lines.append(f"- {flag}[`{c['sha']}`]({c['url']}) {c['title']} *(by {c['author']})*")
        if len(commits) > 15:
            lines.append(f"- ... 其余 {len(commits) - 15} 个提交见下方 JSON 快照或 Actions Artifact")
        lines.append("")

    lines.extend([
        "---",
        "",
        f"## 二、本仓 Open Issues & PRs (`{snapshot.get('self_repo', '')}`)",
        "",
    ])
    self_data = snapshot.get("self") or {}
    if self_data.get("error"):
        lines.append(f"- ⚠️ 抓取异常：`{self_data['error']}`")
    issues = self_data.get("issues") or []
    prs = self_data.get("prs") or []
    if not issues and not self_data.get("error"):
        lines.append("- 暂无开放中的用户 Issue。")
    else:
        for iss in issues[:25]:
            tag = "🆕 " if iss.get("recent") else ""
            lbls = f" `{'` `'.join(iss['labels'])}`" if iss.get("labels") else ""
            lines.append(f"- {tag}[#{iss['number']} {iss['title']}]({iss['url']}){lbls}（评论 {iss['comments']} · @{iss['author']}）")
            if iss.get("body_preview"):
                lines.append(f"  > {iss['body_preview']}")
            for cm in (iss.get("latest_comments") or [])[-2:]:
                lines.append(f"  - 💬 @{cm.get('author', '')}：{cm.get('body_preview', '')}")
        if len(issues) > 25:
            lines.append(f"- ... 其余 {len(issues) - 25} 个 Open Issue 见下方 JSON 快照与 Actions Artifact")
    if prs:
        lines.append("")
        lines.append("**开放中的 Pull Requests：**")
        for pr in prs[:15]:
            lines.append(f"- [#{pr['number']} {pr['title']}]({pr['url']})（@{pr['author']}）")
            for cm in pr.get("latest_comments", [])[-2:]:
                lines.append(f"  - 💬 {cm['body_preview']}")
        if len(prs) > 15:
            lines.append(f"- ... 其余 {len(prs) - 15} 个 Open PR 见下方 JSON 快照与 Actions Artifact")

    lines.extend([
        "",
        "---",
        "",
        "## 三、社交媒体与外部社区反馈（X / Reddit / 社区）",
        "",
    ])
    socials = snapshot.get("social") or []
    enabled_socials = [s for s in socials if s.get("enabled")]
    if not enabled_socials:
        lines.append("- 暂未启用外部社媒源（在 `config/radar-sources.json` 的 `social_feeds` 中填入 RSSHub / JSON Feed 地址并将 `enabled` 设为 `true` 即可自动纳入每日巡检）。")
    else:
        for s in enabled_socials:
            items = s.get("items") or []
            lines.append(f"### {s['name']}（{len(items)} 条新反馈）")
            if s.get("error"):
                lines.append(f"- ⚠️ 抓取异常：`{s['error']}`")
            for it in items[:15]:
                who = f" · {it['author']}" if it.get("author") else ""
                lines.append(f"- [{it['title']}]({it['url']}){who}")
                if it.get("summary"):
                    lines.append(f"  > {it['summary']}")
            lines.append("")

    header_md = "\n".join(lines + [
        "",
        "---",
        "",
        f"**汇总统计**：上游未同步提交 `{total_commits}`（高信号 `{high_signal_commits}`）· 本仓 Open Issues `{len(issues)}` · Open PRs `{len(prs)}` · 已启用社媒源 `{len(enabled_socials)}`",
        "",
        "<details>",
        "<summary>机器可读 JSON 快照（供 T3 Code / ADE 客户端解析）</summary>",
        "",
        "```json",
    ])
    footer_md = "\n```\n</details>\n"

    summary_json = json.dumps(snapshot, ensure_ascii=False, indent=2)
    full_md = f"{header_md}\n{summary_json}{footer_md}"
    if len(full_md) <= MAX_ISSUE_BODY_CHARS:
        return full_md

    # 第 1 级降级：去缩进紧凑 JSON
    compact_json = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    full_md = f"{header_md}\n{compact_json}{footer_md}"
    if len(full_md) <= MAX_ISSUE_BODY_CHARS:
        return full_md

    # 第 2 级降级：保留全部高信号提交与索引摘要，避免触发 GitHub Issue 65,536 字符 422 报错
    trimmed_upstreams = []
    for up in snapshot.get("upstreams") or []:
        c_list = up.get("commits") or []
        hs_list = [c for c in c_list if c.get("high_signal")]
        kept = list(hs_list)
        seen_shas = {c.get("sha") for c in kept}
        for c in c_list:
            if len(kept) >= 30:
                break
            if c.get("sha") not in seen_shas:
                kept.append(c)
                seen_shas.add(c.get("sha"))
        trimmed_upstreams.append({
            "id": up.get("id"),
            "name": up.get("name"),
            "repo": up.get("repo"),
            "branch": up.get("branch"),
            "synced_sha": up.get("synced_sha"),
            "ahead_by": up.get("ahead_by"),
            "commits_omitted_in_issue": max(0, len(c_list) - len(kept)),
            "commits": kept,
            "watched_files": (up.get("watched_files") or [])[:20],
            "releases": up.get("releases") or [],
            "error": up.get("error") or "",
        })
    trimmed_snap = {
        "generated_at": snapshot.get("generated_at"),
        "lookback_hours": snapshot.get("lookback_hours"),
        "self_repo": snapshot.get("self_repo"),
        "json_truncated": True,
        "note": "为避免超过 GitHub Issue 65536 字符上限已精简嵌入 JSON；完整无截断快照请下载对应 GitHub Actions Run 的 radar-snapshot Artifact。",
        "upstreams": trimmed_upstreams,
        "self": {
            "repo": self_data.get("repo"),
            "issues": [
                {k: v for k, v in iss.items() if k != "body_preview"}
                for iss in issues[:80]
            ],
            "prs": [
                {k: v for k, v in pr.items() if k != "body_preview"}
                for pr in prs[:30]
            ],
            "error": self_data.get("error") or "",
        },
        "social": snapshot.get("social") or [],
    }
    trimmed_json = json.dumps(trimmed_snap, ensure_ascii=False, separators=(",", ":"))
    full_md = f"{header_md}\n{trimmed_json}{footer_md}"
    if len(full_md) <= MAX_ISSUE_BODY_CHARS:
        return full_md

    # 超大看板仍保留合法 JSON，禁止截断到字符串中间。
    notice = json.dumps({"json_truncated": True, "generated_at": now_str})
    tail = f"\n请下载 radar-snapshot.json Artifact。\n```json\n{notice}{footer_md}"
    return header_md.split("<details>")[0][:MAX_ISSUE_BODY_CHARS - len(tail)] + tail


def upsert_board_issue(repo: str, title: str, label: str, body: str, token: str) -> str:
    """更新（或首次创建）带 board_label 的固定看板 Issue，避免每天刷屏建新 Issue。"""
    # 确保标签存在（若不存在则静默尝试创建）
    try:
        _gh_api_request(
            "POST",
            f"/repos/{repo}/labels",
            {"name": label, "color": "0E8A16", "description": "Automated daily upstream & feedback radar"},
            token,
        )
    except Exception:
        pass

    q = urllib.parse.urlencode({"state": "open", "labels": label, "per_page": 5})
    existing = _gh_api_get(f"/repos/{repo}/issues?{q}", token=token)
    if isinstance(existing, list) and existing:
        num = existing[0]["number"]
        updated = _gh_api_request("PATCH", f"/repos/{repo}/issues/{num}", {"title": title, "body": body}, token)
        return str(updated.get("html_url") or existing[0].get("html_url") or "")

    created = _gh_api_request(
        "POST",
        f"/repos/{repo}/issues",
        {"title": title, "body": body, "labels": [label]},
        token,
    )
    return str(created.get("html_url") or "")


def run_radar(config_path: str, token: str = "", lookback_override: int | None = None) -> tuple[dict[str, Any], str]:
    with open(config_path, encoding="utf-8") as f:
        cfg = json.load(f)
    hours = int(lookback_override if lookback_override is not None else cfg.get("lookback_hours", 48))
    now = _utc_now()
    since = now - dt.timedelta(hours=hours)

    upstreams = [collect_upstream_repo(item, since, token=token) for item in (cfg.get("upstream_repos") or [])]
    self_repo = str(cfg.get("self_repo") or "")
    board_label = str(cfg.get("board_label") or "radar/daily")
    self_data = collect_self_issues(self_repo, board_label, since, token=token)
    socials = [collect_social_feed(feed, since) for feed in (cfg.get("social_feeds") or [])]

    snapshot = {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "lookback_hours": hours,
        "self_repo": self_repo,
        "upstreams": upstreams,
        "self": self_data,
        "social": socials,
    }
    markdown = render_markdown_report(snapshot)
    return snapshot, markdown


def mark_repo_synced(config_path: str, repo_id: str, new_sha: str) -> tuple[str, str]:
    """将 config/radar-sources.json 中指定上游仓库的 synced_sha 推进到新基线。"""
    sha_clean = new_sha.strip()
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha_clean):
        raise ValueError(f"Invalid commit SHA: {new_sha!r} (expected 7-40 hex chars)")
    with open(config_path, encoding="utf-8") as f:
        cfg = json.load(f)
    for item in cfg.get("upstream_repos") or []:
        if str(item.get("id") or "").lower() == repo_id.strip().lower():
            old_sha = str(item.get("synced_sha") or "")
            item["synced_sha"] = sha_clean[:7]
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
                f.write("\n")
            return old_sha, sha_clean[:7]
    raise KeyError(f"Unknown upstream repo id: {repo_id!r}")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="PrismGate 每日多源巡检雷达")
    parser.add_argument("--config", default="config/radar-sources.json", help="信号源配置文件路径")
    parser.add_argument("--hours", type=int, default=None, help="覆盖回溯小时数")
    parser.add_argument("--out-md", default="", help="输出 Markdown 文件路径")
    parser.add_argument("--out-json", default="", help="输出 JSON 快照路径")
    parser.add_argument("--upsert-issue", action="store_true", help="将看板更新到 GitHub 固定 Issue")
    parser.add_argument(
        "--mark-synced",
        nargs=2,
        metavar=("REPO_ID", "SHA"),
        help="更新 config/radar-sources.json 中指定上游仓库的 synced_sha 基线",
    )
    args = parser.parse_args()

    if args.mark_synced:
        repo_id, new_sha = args.mark_synced
        old_sha, updated_sha = mark_repo_synced(args.config, repo_id, new_sha)
        print(f"Updated {repo_id} synced_sha: {old_sha or '(none)'} -> {updated_sha}")
        return 0

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    snapshot, markdown = run_radar(args.config, token=token, lookback_override=args.hours)

    if args.out_md:
        with open(args.out_md, "w", encoding="utf-8") as f:
            f.write(markdown)
    if args.out_json:
        with open(args.out_json, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, ensure_ascii=False, indent=2)

    if args.upsert_issue:
        if not token:
            print("ERROR: --upsert-issue requires GITHUB_TOKEN", file=sys.stderr)
            return 2
        with open(args.config, encoding="utf-8") as f:
            cfg = json.load(f)
        url = upsert_board_issue(
            repo=str(cfg["self_repo"]),
            title=str(cfg.get("board_title") or "[Daily Radar] 每日巡检看板"),
            label=str(cfg.get("board_label") or "radar/daily"),
            body=markdown,
            token=token,
        )
        print(f"Updated radar board issue: {url}")
    elif not args.out_md:
        print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
