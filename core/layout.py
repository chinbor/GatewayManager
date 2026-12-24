"""PrismGate 的离线目录升级。只移动白名单内的文件，不覆盖用户已有的目标。"""
from pathlib import Path
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import sys
import time
import uuid

FILES = {
    "settings.json": "data/settings.json",
    "account-profiles.json": "data/accounts/account-profiles.json",
    "colab-accounts": "data/accounts/colab-accounts",
    "profiles": "data/accounts/profiles",
    ".app-profile": "data/cache/app-profile",
    "browser-profiles": "data/cache/browser-profiles",
    "model-health.json": "data/cache/model-health.json",
    "model-lifecycle.json": "data/cache/model-lifecycle.json",
    "v1-tasks.db": "data/databases/v1-tasks.db",
    "_start_out.log": "logs/_start_out.log",
    "_start_err.log": "logs/_start_err.log",
}


def location(root, name):
    root = Path(root)
    legacy = root / name
    return str(legacy if legacy.exists() else root / FILES[name])


def _validate(root, target):
    if not target.resolve().is_relative_to(root.resolve()) or target.is_symlink():
        raise ValueError("数据路径超出程序目录")
    if target.exists() and getattr(target.stat(), "st_file_attributes", 0) & 1024:
        raise ValueError("不能迁移目录连接")


def _extended(path):
    # 快照目录前缀可能让 Chromium 扩展资源路径超过 MAX_PATH。
    path = path.absolute()
    value = str(path)
    if os.name != "nt" or value.startswith("\\\\?\\"):
        return path
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


def _digest(root, path):
    _validate(root, path)
    return _digest_tree(_extended(path))


def _digest_tree(path):
    if path.is_symlink() or getattr(path.stat(), "st_file_attributes", 0) & 1024:
        raise ValueError("不能备份链接或重解析点")
    digest = hashlib.sha256()
    if path.is_dir():
        for item in sorted(path.iterdir()):
            digest.update(item.name.encode() + b"\0" + _digest_tree(item).encode())
    else:
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
    return digest.hexdigest()


def _copy(root, src, dst):
    _validate(root, dst)
    before = _digest(root, src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(_extended(src), _extended(dst))
    else:
        shutil.copy2(_extended(src), _extended(dst))
    if _digest(root, dst) != before:
        raise OSError("备份校验失败")
    return before


def _snapshot(root, source):
    backup = root / "data/backups" / (time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8])
    _validate(root, backup)
    backup.mkdir(parents=True, mode=0o700)
    try:
        manifest = {name: _copy(root, path, backup / name) for name, path in source.items()}
    except OSError as exc:
        raise OSError(f"备份未完成，原始数据保留，检查空间和文件占用 ({type(exc).__name__})") from None
    (backup / "manifest.json").write_text(json.dumps(manifest), encoding="utf8")
    return backup


def _offline(root):
    with socket.socket() as sock:
        sock.settimeout(0.5)
        if sock.connect_ex(("127.0.0.1", 18999)) == 0:
            raise RuntimeError("请先退出管理器，再离线迁移")
    for db in (root / "v1-tasks.db", root / FILES["v1-tasks.db"]):
        if any(Path(str(db) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            raise RuntimeError("数据库存在事务文件，请先正常关闭数据库")


def prepare(root, *, offline=True):
    root = Path(root).resolve()
    for folder in ("data", "data/accounts", "data/cache", "data/databases", "data/backups", "logs"):
        _validate(root, root / folder)
        (root / folder).mkdir(mode=0o700, exist_ok=True)
    old = {name: root / name for name in FILES if (root / name).exists()}
    if not old:
        return None
    if offline:
        _offline(root)
    for name in old:
        dst = root / FILES[name]
        _validate(root, dst)
        if dst.exists():
            raise FileExistsError("新旧目录存在同名数据，停止迁移：" + name)
    backup = _snapshot(root, old)
    moved = []
    try:
        for name, src in old.items():
            dst = root / FILES[name]
            src.rename(dst)
            moved.append((src, dst))
    except Exception:
        for src, dst in reversed(moved):
            dst.rename(src)
        raise
    return backup


def backup_current(root):
    root = Path(root).resolve()
    _offline(root)
    return _snapshot(root, {n: root / p for n, p in FILES.items() if (root / p).exists()})


def restore(root, snapshot, *, legacy=False):
    """恢复前校验快照，现有文件移入独立保留目录，恢复失败时原路撤回。"""
    root = Path(root).resolve()
    _offline(root)
    folder = root / "data/backups" / snapshot
    if folder.parent != root / "data/backups" or folder.name != snapshot:
        raise ValueError("快照名称无效")
    _validate(root, folder)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
    if not manifest or not set(manifest).issubset(FILES):
        raise ValueError("备份清单无效")
    temp = root / "data/backups" / ("restore-" + uuid.uuid4().hex)
    for name, checksum in manifest.items():
        if _copy(root, folder / name, temp / "staged" / name) != checksum:
            raise ValueError("备份校验失败")
    moves = []
    try:
        for name in manifest:
            dst = root / FILES[name]
            _validate(root, dst)
            if (root / name).exists():
                raise FileExistsError(name)
            if dst.exists():
                previous = temp / "previous" / name
                previous.parent.mkdir(exist_ok=True)
                dst.rename(previous)
                moves.append((dst, previous))
            target = root / name if legacy else dst
            target.parent.mkdir(parents=True, exist_ok=True)
            staged = temp / "staged" / name
            staged.rename(target)
            moves.append((staged, target))
    except Exception:
        for src, dst in reversed(moves):
            dst.rename(src)
        raise


def daily_db_backup(db_path):
    db = Path(db_path)
    if not db.is_file() or db.parent.name != "databases":
        return
    dest = db.parent.parent / "backups" / time.strftime("tasks-%Y%m%d.db")
    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = dest.with_suffix(".tmp")
    src = sqlite3.connect(db, timeout=3)
    try:
        out = sqlite3.connect(staging)
        try:
            src.backup(out)
            if out.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("任务库校验失败")
        finally:
            out.close()
    finally:
        src.close()
    os.replace(staging, dest)
    # 只清理由本程序创建且具有标记的每日副本，完整迁移快照永久保留。
    dest.with_suffix(".auto").touch()
    copies = sorted(dest.parent.glob("tasks-????????.auto"))
    for marker in copies[:-7]:
        if marker.stem[6:].isdigit():
            marker.with_suffix(".db").unlink(missing_ok=True)
            marker.unlink()


def main():
    import argparse
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="停服后迁移、备份或恢复 PrismGate 本地数据")
    parser.add_argument("action", choices=("migrate", "backup", "restore", "rollback", "restore-db"))
    parser.add_argument("snapshot", nargs="?")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if args.action == "migrate":
        result = prepare(root)
        print(result.name if result else "无需迁移")
    elif args.action == "backup":
        print(backup_current(root).name)
    elif not args.snapshot:
        parser.error("必须指定快照名")
    elif args.action == "restore-db":
        import re
        if not re.fullmatch(r"tasks-[0-9]{8}\.db", args.snapshot):
            parser.error("请输入 tasks-YYYYMMDD.db")
        _offline(root)
        source = root / "data/backups" / args.snapshot
        _validate(root, source)
        db = root / FILES["v1-tasks.db"]
        _validate(root, db)
        conn = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
        try:
            conn.execute("SELECT id FROM v1_tasks LIMIT 1")
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("任务库校验失败")
        finally:
            conn.close()
        if db.exists():
            _snapshot(root, {"v1-tasks.db": db})
        staged = db.with_suffix("." + uuid.uuid4().hex + ".tmp")
        _copy(root, source, staged)
        os.replace(staged, db)
    else:
        restore(root, args.snapshot, legacy=args.action == "rollback")
        print("恢复完成")


if __name__ == "__main__":
    main()
