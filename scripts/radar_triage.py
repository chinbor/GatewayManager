"""从本机工作树生成每日候选，处理记录仅保存在 Git 公共目录。"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from scripts import daily_radar as radar

ROOT = Path(__file__).resolve().parents[1]
STATES = ("pending", "urgent", "verify", "deferred", "ignored", "done")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def command(*args):
    return subprocess.check_output(args, cwd=ROOT, encoding="utf-8", stderr=subprocess.PIPE).strip()


def save(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(f.name, path)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def evidence(folder):
    info = {"folder": folder.is_dir()}
    if (folder / "version.json").exists():
        info["source_version"] = read(folder / "version.json").get("version")
    build = folder / "build.ps1"
    if build.exists():
        match = re.search(r"\$revision\s*=\s*['\"]([a-f0-9]{40})", build.read_text(encoding="utf-8-sig"))
        tag = re.search(r"--branch (v[\w.-]+)", build.read_text(encoding="utf-8-sig"))
        if tag:
            info["build_tag"] = tag[1]
        if match:
            info["build_pin"] = match[1]
    for binary in sorted(folder.glob("*.exe")):
        try:
            meta = command("go", "version", "-m", str(binary))
        except (OSError, subprocess.CalledProcessError):
            info["binary_unknown"] = True
            continue
        for key, pattern in (("binary_version", r"\bmod\s+\S+\s+(v[\w.+-]+)"),
                             ("revision", r"vcs.revision=(\w+)"), ("modified", r"vcs.modified=(true|false)")):
            match = re.search(pattern, meta)
            if match:
                info[key] = match[1]
    return info


def docs_only(up):
    files = up.get("changed_files", [])
    return (0 < len(files) < 300 and not up.get("truncated_commits")
            and not any(c.get("high_signal") for c in up.get("commits", []))
            and all(re.fullmatch(r"(?:.*/)?README(?:[_.][\w-]+)?\.md|frontend/public/spon(?:ner|sor)/[^/]+\.(?:png|jpg|webp)",
                                 name, re.I) for name in files))


def board_checks(board, live, now):
    warnings = []
    stamp = radar._parse_iso(board.get("generated_at"))
    if not stamp or not dt.timedelta(0) <= now - stamp <= dt.timedelta(hours=36):
        warnings.append("看板缺失、时间异常或超过 36 小时")
    if board.get("json_truncated"):
        warnings.append("看板快照截断")
    if board.get("self_repo") != live["self_repo"]:
        warnings.append("看板仓库不符")
    remote = {u["id"]: u for u in board.get("upstreams", [])}
    for up in live["upstreams"]:
        old = remote.pop(up["id"], {})
        for field in ("repo", "synced_sha", "branch"):
            if old.get(field) != up.get(field):
                warnings.append(f"{up['id']} 看板缺项或 {field} 不一致")
                break
        if old.get("error"):
            warnings.append(f"{up['id']} 看板采集异常")
    warnings.extend(f"看板多出 {key}" for key in remote)
    previous = board.get("self", {})
    if previous.get("error") or previous.get("comment_errors"):
        warnings.append("看板本仓采集不完整")
    for kind in ("issues", "prs"):
        a, b = ({x["number"] for x in source.get(kind, [])} for source in (previous, live["self"]))
        if a != b:
            warnings.append(f"{kind} 看板 {len(a)}，实时 {len(b)}，差异 {sorted(a ^ b)}")
    for feed in board.get("social", []):
        if feed.get("error"):
            warnings.append(f"{feed['id']} 看板采集异常")
    return warnings


def triage(snapshot, services, history, root=ROOT, show_all=False):
    report = {"warnings": [], "gateways": {}, "feeds": {}, "items": [], "hidden": 0, "filtered": []}
    warnings = report["warnings"]
    records = history.setdefault("records", {})

    def add(key, signal, category, details, urgent=False, comments=()):
        old = records.get(key, {})
        # 评论滑出回溯窗口时沿用水位，避免把旧决定重新打开。
        watermark = max([old.get("comment_at", "")] + [
            c.get("updated_at") or c.get("created_at") or "" for c in comments])
        fingerprint = digest([signal, watermark])
        changed = old.get("fingerprint") != fingerprint
        state = "pending" if changed else old["state"]
        if changed:
            records[key] = {"fingerprint": fingerprint, "comment_at": watermark,
                            "state": state, "decisions": old.get("decisions", [])}
        if show_all or changed or old.get("notify") or state in ("urgent", "verify") or (urgent and state == "pending"):
            report["items"].append({"id": key, "state": state, "category": category,
                                    "change": "new" if not old else "changed" if changed else
                                    "decision" if old.get("notify") else "ongoing", "details": details})
            records[key].pop("notify", None)
        else:
            report["hidden"] += 1

    folders = {s["id"]: root / s["folder"].replace("\\", "/") for s in services}
    for up in snapshot["upstreams"]:
        key = up["id"]
        if key not in folders:
            warnings.append(f"{key} 未注册或重复")
            continue
        local = evidence(folders.pop(key))
        base = up.get("synced_sha")
        report["gateways"][key] = {**local, "baseline": base, "ahead": up["ahead_by"],
                                    "latest": (up.get("latest_release") or {}).get("tag")}
        if not local["folder"] or not base or up.get("error") or up.get("mode") != "compare":
            warnings.append(f"{key} 目录、基线或采集异常 {up.get('error', '')}")
        if local.get("build_pin", base) != base:
            warnings.append(f"{key} 构建锁与基线不符")
        if up.get("truncated_commits") or len(up.get("changed_files", [])) >= 300:
            warnings.append(f"{key} 提交或文件清单可能截断")
        releases = [r["tag"] for r in up.get("releases", [])
                    if r["tag"].lstrip("v") not in (str(local.get("source_version", "")).lstrip("v"),
                                                    local.get("binary_version", "").lstrip("v"),
                                                    local.get("build_tag", "").lstrip("v"))]
        commits = up["commits"]
        if docs_only(up):
            report["filtered"].append(key)
            commits = []
        if commits or releases:
            urgent = any(c["high_signal"] for c in commits)
            add("upstream/" + key, [base, [c["sha"] for c in commits], releases, local],
                "风险待核实" if urgent else "上游待评估",
                {"commits": commits[:15], "releases": releases, "files": up["changed_files"][:25]}, urgent)
    warnings.extend(f"{key} 巡检源缺失" for key in folders)
    own = snapshot["self"]
    if own.get("error"):
        warnings.append(own["error"])
    for kind in ("issues", "prs"):
        for row in own[kind]:
            bot = row["author"].startswith("dependabot")
            urgent = any(label.lower() in ("critical", "security", "p0", "urgent") for label in row["labels"])
            add(f"{kind}/{row['number']}", [row["updated_at"], row["title"], row["labels"]],
                "依赖更新" if bot else "用户反馈" if kind == "issues" else "代码变更", row, urgent,
                row.get("latest_comments", []))
    for feed in snapshot["social"]:
        report["feeds"][feed["id"]] = ("未启用" if not feed["enabled"] else
                                       "失败" if feed["error"] else len(feed["items"]))
        if feed["error"]:
            warnings.append(f"{feed['id']} 采集失败")
        for item in feed["items"]:
            add("social/" + digest(item["url"] or item["title"]), item, "社区反馈", item)
    return report


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--board", type=Path)
    parser.add_argument("--all", action="store_true")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--record", action="store_true")
    action.add_argument("--set", nargs=2, metavar=("ID", "STATE"))
    action.add_argument("--list", action="store_true")
    args = parser.parse_args()
    path = args.state or ROOT / command("git", "rev-parse", "--git-common-dir") / "radar-history.json"
    history = read(path) if path.exists() else {"records": {}}
    if args.list:
        print(json.dumps(history, ensure_ascii=False))
        return
    if args.set:
        key, state = args.set
        if key not in history["records"] or state not in STATES:
            parser.error(f"未知条目或状态，可用状态 {STATES}")
        entry = history["records"][key]
        if entry["state"] != state:
            entry.update(state=state, notify=True)
            entry.setdefault("decisions", []).append([radar._utc_now().isoformat(), state, entry["fingerprint"]])
            save(path, history)
        return
    cfg = ROOT / "config/radar-sources.json"
    if args.snapshot:
        snapshot = read(args.snapshot)
        board = read(args.board) if args.board else snapshot
    else:
        settings = read(cfg)
        try:
            issues = json.loads(command("gh", "issue", "list", "--repo", settings["self_repo"],
                                        "--label", settings["board_label"], "--state", "open",
                                        "--limit", "1", "--json", "number,title,updatedAt,body"))
            board = json.loads(issues[0]["body"].rsplit("```json\n", 1)[1].split("\n```", 1)[0])
        except (IndexError, ValueError, subprocess.CalledProcessError):
            board = {}
        token = os.getenv("GITHUB_TOKEN") or command("gh", "auth", "token")
        snapshot, _ = radar.run_radar(str(cfg), token=token)
    report = triage(snapshot, read(ROOT / "config/services.json"), history, show_all=args.all)
    dirty = command("git", "status", "--porcelain", "--", "gateways", "config/radar-sources.json")
    for service in read(ROOT / "config/services.json"):
        folder = service["folder"].replace("\\", "/")
        if folder + "/" in dirty:
            report["gateways"].setdefault(service["id"], {})["uncommitted"] = True
    if "config/radar-sources.json" in dirty:
        report["warnings"].append("本地巡检配置有未提交修改，核实基线是否已验收")
    report["warnings"] += board_checks(board, snapshot, radar._utc_now())
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    if args.record:
        save(path, history)


if __name__ == "__main__":
    main()
