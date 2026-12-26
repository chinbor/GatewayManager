"""Webhook 与本机定时任务共用的日报入口。生成报告后用 --finish 确认。"""
import argparse
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import uuid

from scripts.radar_triage import ROOT, command

TAIPEI = dt.timezone(dt.timedelta(hours=8))
LEASE = 1800


def reserve(db, now):
    day = dt.datetime.fromtimestamp(now, TAIPEI).date().isoformat()
    with closing(sqlite3.connect(db, timeout=10)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS runs(day TEXT PRIMARY KEY, owner TEXT UNIQUE, "
                     "started REAL, done INTEGER DEFAULT 0)")
        row = conn.execute("SELECT started,done FROM runs WHERE day=?", (day,)).fetchone()
        if row and (row[1] or now - row[0] < LEASE):
            return {"day": day, "status": "done" if row[1] else "busy"}
        owner = uuid.uuid4().hex
        conn.execute("INSERT OR REPLACE INTO runs(day,owner,started) VALUES(?,?,?)", (day, owner, now))
        return {"day": day, "status": "ready", "owner": owner, "recovery": bool(row)}


def complete(db, owner, success):
    with closing(sqlite3.connect(db, timeout=10)) as conn, conn:
        query = "UPDATE runs SET done=1" if success else "UPDATE runs SET started=0"
        if not conn.execute(query + " WHERE owner=? AND done=0", (owner,)).rowcount:
            raise ValueError("本次执行已过期或已完成，请勿重复发送")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--finish")
    parser.add_argument("--snapshot", type=Path, help="离线测试，须指定独立目录")
    parser.add_argument("--test-dir", type=Path)
    args = parser.parse_args()
    if args.snapshot and not args.test_dir:
        parser.error("--snapshot requires --test-dir")
    directory = args.test_dir or ROOT / command("git", "rev-parse", "--git-common-dir")
    db = directory / "radar-daily.sqlite3"
    if args.finish:
        complete(db, args.finish, True)
        print("done")
        return
    ticket = reserve(db, time.time())
    if ticket["status"] == "ready":
        cmd = [sys.executable, "-m", "scripts.radar_triage", "--record"]
        if args.test_dir:
            cmd.extend(["--state", str(directory / "radar-history.json")])
        if args.snapshot:
            cmd.extend(["--snapshot", str(args.snapshot)])
        if ticket["recovery"]:
            cmd.append("--all")
        try:
            raw = subprocess.check_output(cmd, cwd=ROOT, timeout=600, encoding="utf-8")
            ticket["report"] = json.loads(raw)
        except BaseException:
            complete(db, ticket["owner"], False)
            raise
    print(json.dumps(ticket, ensure_ascii=False))


if __name__ == "__main__":
    main()
