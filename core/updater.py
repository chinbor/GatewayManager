from __future__ import annotations

import os
import shutil
import string
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any


def find_llvm_mingw_bin() -> str | None:
    winget_root = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    if not os.path.isdir(winget_root):
        return None
    try:
        entries = os.listdir(winget_root)
    except OSError:
        return None
    for entry in entries:
        if "llvm-mingw" in entry.lower():
            pkg_dir = os.path.join(winget_root, entry)
            try:
                subs = os.listdir(pkg_dir)
            except OSError:
                continue
            for sub in subs:
                bin_dir = os.path.join(pkg_dir, sub, "bin")
                if os.path.isfile(os.path.join(bin_dir, "x86_64-w64-mingw32-clang.exe")):
                    return bin_dir
    return None


def _find_frontend_dir(repo_dir: str) -> tuple[str, str] | None:
    for folder in ("frontend", "web"):
        fe_dir = os.path.join(repo_dir, folder)
        if os.path.isdir(fe_dir) and os.path.isfile(os.path.join(fe_dir, "package.json")):
            return folder, fe_dir
    return None


def needs_frontend_rebuild(repo_dir: str, prev_head: str, cur_head: str) -> bool:
    found = _find_frontend_dir(repo_dir)
    if not found:
        return False
    folder, _ = found
    dist_dir = os.path.join(repo_dir, "internal", "webui", "dist")
    try:
        has_dist = os.path.isdir(dist_dir) and bool(os.listdir(dist_dir))
    except OSError:
        has_dist = False
    if not has_dist:
        return True
    if not prev_head or not cur_head or prev_head == cur_head:
        return False
    res = subprocess.run(
        ["git", "-C", repo_dir, "diff", "--name-only", prev_head, cur_head, "--", f"{folder}/"],
        capture_output=True,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return bool((res.stdout or "").strip())


def check_single_remote_update(
    svc: dict[str, Any],
    cur: dict[str, Any],
    workspace_dir: str,
    proxy_url: str,
) -> dict[str, Any]:
    vs = svc.get("version_source") or {}
    vtype = vs.get("type")
    repo = vs.get("repo")
    updated = dict(cur)
    if vtype != "git" or not repo:
        return updated

    repo_dir = os.path.join(workspace_dir, vs["dir_rel"])
    env = os.environ.copy()
    env["HTTP_PROXY"] = proxy_url
    env["HTTPS_PROXY"] = proxy_url
    target_branch = vs.get("upstream_branch") or vs.get("branch") or "HEAD"
    ref_spec = "HEAD" if target_branch == "HEAD" else f"refs/heads/{target_branch}"
    try:
        ls_out = subprocess.check_output(
            ["git", "-C", repo_dir, "ls-remote", "origin", ref_spec],
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            timeout=12,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).strip()
        full_remote_sha = ls_out.split()[0] if ls_out else ""
        remote_sha = full_remote_sha[:7]
        local_sha = updated.get("local_commit") or ""
        if full_remote_sha and vs.get("upstream_branch"):
            anc = subprocess.run(
                ["git", "-C", repo_dir, "merge-base", "--is-ancestor", full_remote_sha, "HEAD"],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            has_upd = anc.returncode != 0
        else:
            has_upd = bool(
                remote_sha
                and local_sha
                and not remote_sha.startswith(local_sha)
                and not local_sha.startswith(remote_sha)
            )
        updated.update(
            {
                "has_update": has_upd,
                "remote_version": remote_sha,
                "update_message": f"可更新 ({remote_sha})" if has_upd else "最新",
            }
        )
    except Exception:
        updated.update({"update_message": "超时"})
    return updated


def check_remote_updates_parallel(
    targets: list[dict[str, Any]],
    version_cache: dict[str, dict[str, Any]],
    workspace_dir: str,
    proxy_url: str,
) -> dict[str, dict[str, Any]]:
    if not targets:
        return {}
    results: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(len(targets), 5)) as pool:
        futures = {
            svc["id"]: pool.submit(
                check_single_remote_update,
                svc,
                version_cache.get(svc["id"]) or {},
                workspace_dir,
                proxy_url,
            )
            for svc in targets
        }
        for sid, fut in futures.items():
            results[sid] = fut.result()
    return results


def build_go_gateway(
    svc: dict[str, Any],
    vs: dict[str, Any],
    repo_dir: str,
    workspace_dir: str,
    env: dict[str, str],
    was_running: bool,
    control_fn: Callable[[str, str], Any],
    prev_head: str = "",
    cur_head: str = "",
) -> tuple[bool, str]:
    build_kind = vs.get("build_kind")
    exe_rel = vs.get("exe_rel") or ""
    target_exe = os.path.join(workspace_dir, exe_rel) if exe_rel else ""
    if not target_exe:
        return False, "缺少 exe_rel 配置"

    go_bin = r"C:\Program Files\Go\bin\go.exe"
    if not os.path.isfile(go_bin):
        go_bin = shutil.which("go") or "go"

    build_env = env.copy()
    build_env["PATH"] = r"C:\Program Files\Go\bin;" + build_env.get("PATH", "")
    build_env["GOPROXY"] = "https://goproxy.cn,direct"
    build_env["GOTOOLCHAIN"] = "local"

    if needs_frontend_rebuild(repo_dir, prev_head, cur_head):
        found_fe = _find_frontend_dir(repo_dir)
        fe_dir = found_fe[1] if found_fe else ""
        pkg_mgr = shutil.which("pnpm") if build_kind == "go_gemini" else shutil.which("npm")
        if not pkg_mgr:
            pkg_mgr = shutil.which("npm")
        if pkg_mgr and fe_dir:
            fe_res = subprocess.run(
                [pkg_mgr, "run", "build"],
                cwd=fe_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=build_env,
                timeout=180,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if fe_res.returncode != 0:
                return False, f"前端构建失败: {(fe_res.stderr or fe_res.stdout)[-200:]}"

    if was_running:
        control_fn(svc["id"], "stop")
        time.sleep(2.0)

    if os.path.exists(target_exe):
        shutil.copy2(target_exe, target_exe + ".bak")

    temp_drive: str | None = None
    try:
        if build_kind == "go_aistudio":
            deps_sm = os.path.join(repo_dir, ".deps", "spidermonkey", "windows-amd64", "lib")
            deps_wp = os.path.join(repo_dir, ".deps", "libwebp", "windows-amd64", "lib")
            if not (os.path.isdir(deps_sm) and os.path.isdir(deps_wp)):
                return False, "缺少 .deps 预编译静态库（spidermonkey / libwebp）"
            llvm_bin = find_llvm_mingw_bin()
            if not llvm_bin:
                return False, "未找到 LLVM-MinGW 工具链"
            build_env["PATH"] = llvm_bin + ";" + build_env["PATH"]
            for letter in reversed(string.ascii_uppercase[19:]):  # Z..T
                if not os.path.exists(f"{letter}:\\"):
                    temp_drive = letter
                    break
            if not temp_drive:
                return False, "无可用临时盘符用于 subst"
            subprocess.check_call(
                ["subst", f"{temp_drive}:", repo_dir],
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            build_env["CGO_ENABLED"] = "1"
            build_env["CC"] = "x86_64-w64-mingw32-clang"
            build_env["CXX"] = "x86_64-w64-mingw32-clang++"
            build_env["CGO_CPPFLAGS"] = (
                f"-I{temp_drive}:/.deps/spidermonkey/windows-amd64/include "
                f"-I{temp_drive}:/.deps/libwebp/windows-amd64/include"
            )
            build_env["CGO_LDFLAGS"] = (
                f"-L{temp_drive}:/.deps/spidermonkey/windows-amd64/lib "
                f"-L{temp_drive}:/.deps/libwebp/windows-amd64/lib"
            )
            cmd = [
                go_bin,
                "build",
                "-mod=readonly",
                "-trimpath",
                "-tags",
                "desktop,production",
                "-ldflags=-s -w -H windowsgui -extldflags '-Wl,--gc-sections -Wl,--icf=safe'",
                "-o",
                target_exe,
                "./cmd/aistudio2api",
            ]
        else:
            build_env["CGO_ENABLED"] = "0"
            cmd = [
                go_bin,
                "build",
                "-mod=readonly",
                "-tags",
                "desktop,production,nomsgpack",
                "-trimpath",
                "-ldflags=-s -w -H windowsgui",
                "-o",
                target_exe,
                "./cmd/gemini-web2api",
            ]

        res = subprocess.run(
            cmd,
            cwd=repo_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=build_env,
            timeout=300,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if res.returncode != 0:
            if os.path.exists(target_exe + ".bak"):
                shutil.copy2(target_exe + ".bak", target_exe)
            return False, f"Go 编译失败: {(res.stderr or res.stdout)[-240:]}"
    finally:
        if temp_drive:
            subprocess.run(
                ["subst", f"{temp_drive}:", "/D"],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )

    if was_running:
        control_fn(svc["id"], "start")
    return True, "编译并重启完成"
