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
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

USER_AGENT = "GatewayManager-DailyRadar/1.0"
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


def _http_get(url: str, headers: dict[str, str] | None = None, timeout: float = 20.0) -> bytes:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _gh_api_get(path: str, token: str = "") -> Any:
    url = f"https://api.github.com{path}"
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    raw = _http_get(url, headers=headers)
    return json.loads(raw.decode("utf-8", "replace"))


def _gh_api_request(method: str, path: str, payload: dict[str, Any], token: str) -> Any:
    url = f"https://api.github.com{path}"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20.0) as resp:
        body = resp.read().decode("utf-8", "replace")
        return json.loads(body) if body else {}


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
        "commits": [],
        "changed_files": [],
        "watched_files": [],
        "releases": [],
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
    if synced_sha:
        try:
            cmp_data = _gh_api_get(f"/repos/{repo}/compare/{synced_sha}...{branch}", token=token)
            if isinstance(cmp_data, dict) and "commits" in cmp_data:
                used_compare = True
                result["ahead_by"] = int(cmp_data.get("ahead_by") or 0)
                raw_commits = list(cmp_data.get("commits") or [])
                raw_commits.reverse()  # 最新提交排前
                result["commits"] = [_parse_commit(c) for c in raw_commits[:30]]
                files = [str(f.get("filename") or "") for f in (cmp_data.get("files") or []) if isinstance(f, dict) and f.get("filename")]
                result["changed_files"] = files[:40]
                if watch_paths:
                    result["watched_files"] = [fn for fn in files if any(wp in fn.lower() for wp in watch_paths)][:20]
        except Exception as exc:
            result["mode"] = "since_fallback"
            result["error"] = f"compare({synced_sha}...{branch}) failed, fallback to time window: {exc}"

    if not used_compare:
        try:
            q = urllib.parse.urlencode({"sha": branch, "since": since_iso, "per_page": 30})
            commits = _gh_api_get(f"/repos/{repo}/commits?{q}", token=token)
            if isinstance(commits, list):
                result["commits"] = [_parse_commit(c) for c in commits]
                result["ahead_by"] = len(result["commits"])
        except Exception as exc:
            result["error"] = f"commits fetch failed: {exc}"

    try:
        rels = _gh_api_get(f"/repos/{repo}/releases?per_page=5", token=token)
        if isinstance(rels, list):
            for r in rels:
                pub = _parse_iso(str(r.get("published_at") or r.get("created_at") or ""))
                if pub and pub >= since:
                    result["releases"].append({
                        "tag": str(r.get("tag_name") or ""),
                        "name": str(r.get("name") or r.get("tag_name") or ""),
                        "url": str(r.get("html_url") or ""),
                        "published_at": str(r.get("published_at") or ""),
                    })
    except Exception:
        pass
    return result


def collect_self_issues(
    repo: str,
    board_label: str,
    since: dt.datetime,
    token: str = "",
) -> dict[str, Any]:
    out: dict[str, Any] = {"repo": repo, "issues": [], "prs": [], "error": ""}
    if not repo:
        return out
    try:
        items = _gh_api_get(f"/repos/{repo}/issues?state=open&sort=updated&direction=desc&per_page=50", token=token)
        if not isinstance(items, list):
            return out
        for it in items:
            labels = [str(lb.get("name") or "") for lb in (it.get("labels") or []) if isinstance(lb, dict)]
            if board_label and board_label in labels:
                continue
            updated_at = str(it.get("updated_at") or "")
            created_at = str(it.get("created_at") or "")
            upd_dt = _parse_iso(updated_at)
            entry = {
                "number": it.get("number"),
                "title": str(it.get("title") or "").strip(),
                "url": str(it.get("html_url") or ""),
                "author": str(((it.get("user") or {}).get("login")) or ""),
                "labels": labels,
                "comments": int(it.get("comments") or 0),
                "created_at": created_at,
                "updated_at": updated_at,
                "recent": bool(upd_dt and upd_dt >= since),
                "body_preview": re.sub(r"\s+", " ", str(it.get("body") or "")).strip()[:200],
            }
            if "pull_request" in it:
                out["prs"].append(entry)
            else:
                out["issues"].append(entry)
    except Exception as exc:
        out["error"] = f"issues fetch failed: {exc}"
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
    if not out["enabled"] or not url:
        return out
    keywords = list(feed.get("keywords") or [])
    try:
        raw = _http_get(url, timeout=20.0)
        if out["type"] == "json_feed":
            data = json.loads(raw.decode("utf-8", "replace"))
            raw_items = data.get("items") if isinstance(data, dict) else (data if isinstance(data, list) else [])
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
        rels = up.get("releases") or []
        watched = up.get("watched_files") or []
        changed = up.get("changed_files") or []
        synced = up.get("synced_sha") or ""
        total_commits += len(commits)
        hs = sum(1 for c in commits if c.get("high_signal"))
        high_signal_commits += hs
        base_tag = f" · 基线 `{synced}...{up.get('branch', 'main')}`" if synced else ""
        badge = f"🔴 高信号 {hs} / 未同步 {len(commits)} 提交" if hs else (f"🟢 未同步 {len(commits)} 提交" if commits else "✅ 与 main 同步")
        lines.append(f"### {up['name']} (`{up['repo']}`{base_tag}) — {badge}")
        if up.get("error"):
            lines.append(f"- ⚠️ 抓取异常：`{up['error']}`")
        if watched:
            lines.append(f"- 📂 命中关键源码路径（{len(watched)}/{len(changed)} 个变动文件）：`{'`, `'.join(watched[:8])}`" + (" ..." if len(watched) > 8 else ""))
        for r in rels:
            lines.append(f"- 🚀 新 Release：[{r['name']}]({r['url']}) (`{r['tag']}`)")
        for c in commits[:15]:
            flag = "🔴 " if c.get("high_signal") else ""
            lines.append(f"- {flag}[`{c['sha']}`]({c['url']}) {c['title']} *(by {c['author']})*")
        if len(commits) > 15:
            lines.append(f"- ... 其余 {len(commits) - 15} 个提交见下方 JSON 摘要")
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
    if not issues:
        lines.append("- 暂无开放中的用户 Issue。")
    else:
        for iss in issues[:25]:
            tag = "🆕 " if iss.get("recent") else ""
            lbls = f" `{'` `'.join(iss['labels'])}`" if iss.get("labels") else ""
            lines.append(f"- {tag}[#{iss['number']} {iss['title']}]({iss['url']}){lbls}（评论 {iss['comments']} · @{iss['author']}）")
            if iss.get("body_preview"):
                lines.append(f"  > {iss['body_preview']}")
    if prs:
        lines.append("")
        lines.append("**开放中的 Pull Requests：**")
        for pr in prs[:10]:
            lines.append(f"- [#{pr['number']} {pr['title']}]({pr['url']})（@{pr['author']}）")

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
        lines.append("- 暂未启用外部社媒源（在 `radar-sources.json` 的 `social_feeds` 中填入 RSSHub / JSON Feed 地址并将 `enabled` 设为 `true` 即可自动纳入每日巡检）。")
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

    summary_json = json.dumps(snapshot, ensure_ascii=False, indent=2)
    lines.extend([
        "",
        "---",
        "",
        f"**汇总统计**：上游新提交 `{total_commits}`（高信号 `{high_signal_commits}`）· 本仓 Open Issues `{len(issues)}` · Open PRs `{len(prs)}` · 已启用社媒源 `{len(enabled_socials)}`",
        "",
        "<details>",
        "<summary>机器可读 JSON 快照（供 T3 Code / ADE 客户端解析）</summary>",
        "",
        "```json",
        summary_json,
        "```",
        "</details>",
        "",
    ])
    return "\n".join(lines)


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


def main() -> int:
    parser = argparse.ArgumentParser(description="GatewayManager 每日多源巡检雷达")
    parser.add_argument("--config", default="radar-sources.json", help="信号源配置文件路径")
    parser.add_argument("--hours", type=int, default=None, help="覆盖回溯小时数")
    parser.add_argument("--out-md", default="", help="输出 Markdown 文件路径")
    parser.add_argument("--out-json", default="", help="输出 JSON 快照路径")
    parser.add_argument("--upsert-issue", action="store_true", help="将看板更新到 GitHub 固定 Issue")
    args = parser.parse_args()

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
