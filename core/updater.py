from __future__ import annotations

import json
import os
import re
import shutil
import string
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any


def get_built_commit(repo_dir: str) -> str:
    marker = os.path.join(repo_dir, ".git", "gateway_built_commit")
    if os.path.isfile(marker):
        try:
            with open(marker, "r", encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            pass
    return ""


def record_built_commit(repo_dir: str, commit_sha: str) -> None:
    git_dir = os.path.join(repo_dir, ".git")
    if os.path.isdir(git_dir) and commit_sha:
        try:
            with open(os.path.join(git_dir, "gateway_built_commit"), "w", encoding="utf-8") as f:
                f.write(commit_sha.strip() + "\n")
        except OSError:
            pass


def commits_match(sha_a: str, sha_b: str) -> bool:
    a = (sha_a or "").strip()
    b = (sha_b or "").strip()
    return bool(a and b and (a.startswith(b) or b.startswith(a)))


def _wait_exe_unlocked(exe_path: str, timeout_sec: float = 10.0) -> None:
    if not os.path.isfile(exe_path):
        return
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with open(exe_path, "ab"):
                return
        except OSError:
            time.sleep(0.4)


def ensure_aistudio_static_deps(repo_dir: str, proxy_url: str = "") -> tuple[bool, str]:
    action_yml = os.path.join(repo_dir, ".github", "actions", "static-libraries", "action.yml")
    if not os.path.isfile(action_yml):
        return True, ""
    try:
        with open(action_yml, "r", encoding="utf-8") as f:
            raw = f.read()
    except OSError as e:
        return False, f"读取静态库配置失败: {e}"

    m_sm = re.search(r"SPIDERMONKEY:\s*(\S+)", raw)
    m_wp = re.search(r"LIBWEBP:\s*(\S+)", raw)
    if not (m_sm and m_wp):
        return True, ""

    required = {
        "spidermonkey": (
            m_sm.group(1),
            f"https://github.com/Mag1cFall/firefox/releases/download/{m_sm.group(1)}/spidermonkey-{m_sm.group(1)}-windows-amd64.tar.gz",
        ),
        "libwebp": (
            m_wp.group(1),
            f"https://github.com/Mag1cFall/libwebp/releases/download/{m_wp.group(1)}/libwebp-{m_wp.group(1)}-windows-amd64.tar.gz",
        ),
    }

    deps_root = os.path.join(repo_dir, ".deps")
    ver_file = os.path.join(deps_root, "versions.json")
    recorded: dict[str, str] = {}
    if os.path.isfile(ver_file):
        try:
            with open(ver_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                recorded = {str(k): str(v) for k, v in data.items()}
        except Exception:
            recorded = {}

    handlers = [urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})] if proxy_url else []
    opener = urllib.request.build_opener(*handlers)

    for name, (ver, url) in required.items():
        target_dir = os.path.join(deps_root, name, "windows-amd64")
        lib_dir = os.path.join(target_dir, "lib")
        if recorded.get(name) == ver and os.path.isdir(lib_dir):
            continue
        try:
            os.makedirs(deps_root, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=deps_root, suffix=".tar.gz", delete=False) as tf:
                tmp_archive = tf.name
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "GatewayManager/1.0"})
                with opener.open(req, timeout=180) as resp, open(tmp_archive, "wb") as out_f:
                    shutil.copyfileobj(resp, out_f)
                staging_dir = target_dir + ".tmp"
                if os.path.exists(staging_dir):
                    shutil.rmtree(staging_dir)
                os.makedirs(staging_dir, exist_ok=True)
                with tarfile.open(tmp_archive, "r:gz") as tar:
                    try:
                        tar.extractall(staging_dir, filter="data")
                    except TypeError:
                        tar.extractall(staging_dir)
                if os.path.exists(target_dir):
                    shutil.rmtree(target_dir)
                os.makedirs(os.path.dirname(target_dir), exist_ok=True)
                os.replace(staging_dir, target_dir)
                recorded[name] = ver
            finally:
                if os.path.exists(tmp_archive):
                    try:
                        os.remove(tmp_archive)
                    except OSError:
                        pass
        except Exception as e:
            return False, f"同步静态库 {name} ({ver}) 失败: {e}"

    try:
        with open(ver_file, "w", encoding="utf-8") as f:
            json.dump(recorded, f, indent=2)
    except OSError:
        pass
    return True, ""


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


def _resolve_frontend_runner(fe_dir: str, build_kind: str | None) -> tuple[list[str], bool] | None:
    uses_pnpm = os.path.isfile(os.path.join(fe_dir, "pnpm-lock.yaml")) or build_kind == "go_gemini"
    if uses_pnpm:
        pnpm_bin = shutil.which("pnpm")
        if pnpm_bin:
            return [pnpm_bin], True
        corepack_bin = shutil.which("corepack")
        if not corepack_bin and os.path.isfile(r"C:\Program Files\nodejs\corepack.cmd"):
            corepack_bin = r"C:\Program Files\nodejs\corepack.cmd"
        if corepack_bin:
            return [corepack_bin, "pnpm"], True

    npm_bin = shutil.which("npm")
    if not npm_bin and os.path.isfile(r"C:\Program Files\nodejs\npm.cmd"):
        npm_bin = r"C:\Program Files\nodejs\npm.cmd"
    if npm_bin:
        return [npm_bin], False
    return None


def needs_frontend_install(
    repo_dir: str,
    folder: str,
    fe_dir: str,
    prev_head: str,
    cur_head: str,
) -> bool:
    node_modules = os.path.join(fe_dir, "node_modules")
    if not os.path.isdir(node_modules):
        return True

    pkg_json_path = os.path.join(fe_dir, "package.json")
    try:
        with open(pkg_json_path, "r", encoding="utf-8") as f:
            pkg_data = json.load(f)
        for section in ("dependencies", "devDependencies"):
            deps = pkg_data.get(section)
            if isinstance(deps, dict):
                for pkg_name in deps:
                    pkg_dir = os.path.join(node_modules, *pkg_name.split("/"))
                    if not os.path.exists(pkg_dir):
                        return True
    except Exception:
        return True

    if not prev_head or not cur_head or prev_head == cur_head:
        return False
    res = subprocess.run(
        [
            "git",
            "-C",
            repo_dir,
            "diff",
            "--name-only",
            prev_head,
            cur_head,
            "--",
            f"{folder}/package.json",
            f"{folder}/pnpm-lock.yaml",
            f"{folder}/package-lock.json",
        ],
        capture_output=True,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return bool((res.stdout or "").strip())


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
        if has_upd:
            msg = f"可更新 ({remote_sha})"
        elif updated.get("needs_rebuild"):
            has_upd = True
            msg = f"待编译 ({local_sha})"
        else:
            msg = "最新"
        updated.update(
            {
                "has_update": has_upd,
                "remote_version": remote_sha,
                "update_message": msg,
            }
        )
    except subprocess.TimeoutExpired:
        updated.update({"update_message": "检查超时（网络或代理慢）"})
    except subprocess.CalledProcessError as e:
        tail = tail_of_output(e, limit=120).splitlines()
        detail = tail[-1] if tail else "git 失败"
        updated.update({"update_message": f"检查失败: {detail}"})
    except Exception as e:
        updated.update({"update_message": f"检查失败: {str(e)[:80]}"})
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


# ==================== 更新前诊断（preflight） ====================
# 三分类：
#   fastforward —— 本地无独有提交，merge --ff-only 可安全到达远端
#   diverged   —— 本地有独有提交，需要人工决策（merge 会造合并提交）
#   unrelated  —— 本地与远端无共同祖先（上游重置过历史），pull 必定报 128

def _git(repo_dir: str, *args: str, timeout: float = 30.0) -> tuple[int, str]:
    res = subprocess.run(
        ["git", "-C", repo_dir, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    tail = ((res.stderr or "") + "\n" + (res.stdout or "")).strip()
    return res.returncode, tail[-400:]


def tail_of_output(exc: BaseException, limit: int = 200) -> str:
    """从 subprocess 异常里提取 git 真正的报错尾部，避免只给退出码。"""
    parts: list[str] = []
    for attr in ("stderr", "output", "stdout"):
        val = getattr(exc, attr, None)
        if isinstance(val, bytes):
            try:
                val = val.decode("utf-8", errors="replace")
            except Exception:
                val = ""
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    msg = "\n".join(parts).strip() or str(exc)
    return msg[-limit:]


def diagnose_update(repo_dir: str, remote_ref: str = "origin/main") -> dict[str, Any]:
    """fetch 后调用：判断本地能否安全到达远端，返回 kind 与必要信息。

    返回字段：
      kind: fastforward | diverged | unrelated | error
      ahead: 本地独有提交数
      behind: 远端独有提交数
      base_found: 是否存在共同祖先
      detail: 给用户看的说明
    """
    info: dict[str, Any] = {
        "kind": "error",
        "ahead": 0,
        "behind": 0,
        "base_found": False,
        "detail": "",
        "remote_head": "",
    }
    code, out = _git(repo_dir, "rev-parse", "--verify", remote_ref)
    if code != 0:
        info["detail"] = f"远端引用不存在: {out[-160:]}"
        return info
    info["remote_head"] = out.splitlines()[0].strip() if out else ""
    code, out = _git(repo_dir, "merge-base", "HEAD", remote_ref)
    if code != 0:
        info["kind"] = "unrelated"
        info["detail"] = "本地与远端没有共同历史（上游可能重置过仓库），git pull 会报 refusing to merge unrelated histories"
        return info
    info["base_found"] = True
    ahead_out = _git(repo_dir, "rev-list", "--count", f"{remote_ref}..HEAD")[1]
    behind_out = _git(repo_dir, "rev-list", "--count", f"HEAD..{remote_ref}")[1]
    try:
        info["ahead"] = int(ahead_out.splitlines()[0])
    except (ValueError, IndexError):
        info["ahead"] = 0
    try:
        info["behind"] = int(behind_out.splitlines()[0])
    except (ValueError, IndexError):
        info["behind"] = 0
    if info["ahead"] == 0:
        info["kind"] = "fastforward"
        info["detail"] = (
            f"可安全快进：本地无独有提交，落后远端 {info['behind']} 个提交"
            if info["behind"] > 0
            else "已是最新"
        )
    else:
        info["kind"] = "diverged"
        info["detail"] = f"本地有 {info['ahead']} 个独有提交（落后远端 {info['behind']} 个），直接 pull 会产生合并提交或冲突，需人工决策"
    return info


def local_tree_matches_remote_history(repo_dir: str, remote_ref: str = "origin/main") -> tuple[bool, str]:
    """判断本地 HEAD 的内容是否与远端历史里某个提交完全相同（历史重写但内容一致的场景）。"""
    code, local_tree = _git(repo_dir, "rev-parse", "HEAD^{tree}")
    if code != 0:
        return False, local_tree
    local_tree = local_tree.splitlines()[0].strip()
    code, out = _git(repo_dir, "log", "--format=%H %T", "-200", remote_ref, timeout=60.0)
    if code != 0:
        return False, out
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == local_tree:
            return True, parts[0]
    return False, ""


def backup_branch(repo_dir: str, label: str = "auto") -> tuple[bool, str]:
    """为当前 HEAD 建备份分支，已存在时追加序号。返回 (成功, 分支名)。"""
    import datetime

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"backup/{label}-{stamp}"
    code, out = _git(repo_dir, "branch", name, "HEAD")
    if code == 0:
        return True, name
    # 撞名（同秒）时退化为带序号重试
    for i in range(1, 10):
        name = f"backup/{label}-{stamp}-{i}"
        code, out = _git(repo_dir, "branch", name, "HEAD")
        if code == 0:
            return True, name
    return False, out[-200:]


def align_to_remote(repo_dir: str, remote_ref: str = "origin/main") -> tuple[bool, str]:
    """一键对齐远端：先自动备份，再把本地指到远端。

    仅在本地树内容已包含于远端历史（内容无独有改动）时安全；
    否则拒绝并说明，避免静默丢弃真实本地修改。
    """
    ok, match = local_tree_matches_remote_history(repo_dir, remote_ref)
    if ok:
        note = f"本地内容与远端 {match[:7]} 完全一致（历史重写场景），可安全对齐"
    else:
        return False, "本地 HEAD 的内容在远端历史中找不到完全相同的版本，可能包含真实本地修改，已拒绝自动对齐；请先人工检查或手动建备份分支"
    ok_bk, bk = backup_branch(repo_dir, label="pre-align")
    if not ok_bk:
        return False, f"备份分支创建失败: {bk}"
    code, out = _git(repo_dir, "checkout", "-B", remote_ref.split("/")[-1], remote_ref)
    if code != 0:
        return False, f"对齐失败: {out}"
    return True, f"{note}；已备份到 {bk} 并对齐到 {remote_ref}"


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
    force_frontend: bool = False,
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
    build_env["PATH"] = r"C:\Program Files\Go\bin;C:\Program Files\nodejs;" + build_env.get("PATH", "")
    build_env["GOPROXY"] = "https://goproxy.cn,direct"
    build_env["GOTOOLCHAIN"] = "local"
    build_env["COREPACK_ENABLE_DOWNLOAD_PROMPT"] = "0"
    build_env["CI"] = "true"

    if force_frontend or needs_frontend_rebuild(repo_dir, prev_head, cur_head):
        found_fe = _find_frontend_dir(repo_dir)
        runner_info = _resolve_frontend_runner(found_fe[1], build_kind) if found_fe else None
        if found_fe and runner_info:
            folder, fe_dir = found_fe
            runner_cmd, is_pnpm = runner_info
            if force_frontend or needs_frontend_install(repo_dir, folder, fe_dir, prev_head, cur_head):
                if is_pnpm:
                    install_cmd = [*runner_cmd, "install", "--frozen-lockfile"]
                elif os.path.isfile(os.path.join(fe_dir, "package-lock.json")):
                    install_cmd = [*runner_cmd, "install"]
                else:
                    install_cmd = [*runner_cmd, "install", "--no-package-lock"]
                inst_res = subprocess.run(
                    install_cmd,
                    cwd=fe_dir,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=build_env,
                    timeout=300,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                if inst_res.returncode != 0 and is_pnpm:
                    inst_res = subprocess.run(
                        [*runner_cmd, "install"],
                        cwd=fe_dir,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        env=build_env,
                        timeout=300,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                if inst_res.returncode != 0:
                    return False, f"前端依赖安装失败: {(inst_res.stderr or inst_res.stdout)[-200:]}"

            fe_res = subprocess.run(
                [*runner_cmd, "run", "build"],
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

    if build_kind == "go_aistudio":
        proxy_url = build_env.get("HTTPS_PROXY") or build_env.get("HTTP_PROXY") or ""
        ok_deps, msg_deps = ensure_aistudio_static_deps(repo_dir, proxy_url)
        if not ok_deps:
            return False, msg_deps

    if was_running:
        control_fn(svc["id"], "stop")
        time.sleep(1.5)
        _wait_exe_unlocked(target_exe, timeout_sec=10.0)

    if os.path.exists(target_exe):
        shutil.copy2(target_exe, target_exe + ".bak")

    temp_drive: str | None = None
    try:
        if build_kind == "go_aistudio":
            deps_sm = os.path.join(repo_dir, ".deps", "spidermonkey", "windows-amd64", "lib")
            deps_wp = os.path.join(repo_dir, ".deps", "libwebp", "windows-amd64", "lib")
            if not (os.path.isdir(deps_sm) and os.path.isdir(deps_wp)):
                if was_running:
                    control_fn(svc["id"], "start")
                return False, "缺少 .deps 预编译静态库（spidermonkey / libwebp）"
            llvm_bin = find_llvm_mingw_bin()
            if not llvm_bin:
                if was_running:
                    control_fn(svc["id"], "start")
                return False, "未找到 LLVM-MinGW 工具链"
            build_env["PATH"] = llvm_bin + ";" + build_env["PATH"]
            for letter in reversed(string.ascii_uppercase[19:]):  # Z..T
                if not os.path.exists(f"{letter}:\\"):
                    temp_drive = letter
                    break
            if not temp_drive:
                if was_running:
                    control_fn(svc["id"], "start")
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
                "production",
                "-ldflags=-s -w -H windowsgui -extldflags '-Wl,--gc-sections -Wl,--icf=safe'",
                "-o",
                target_exe,
                "./cmd/aistudio2api",
            ]
        elif build_kind == "go_flowmusic":
            build_env["CGO_ENABLED"] = "0"
            cmd = [
                go_bin,
                "build",
                "-trimpath",
                "-ldflags=-s -w",
                "-o",
                target_exe,
                "./cmd/server",
            ]
        else:
            build_env["CGO_ENABLED"] = "0"
            cmd = [
                go_bin,
                "build",
                "-mod=readonly",
                "-tags",
                "production,nomsgpack",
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
            if was_running:
                control_fn(svc["id"], "start")
            return False, f"Go 编译失败: {(res.stderr or res.stdout)[-240:]}"
    finally:
        if temp_drive:
            subprocess.run(
                ["subst", f"{temp_drive}:", "/D"],
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )

    if cur_head:
        record_built_commit(repo_dir, cur_head)
    if was_running:
        control_fn(svc["id"], "start")
    return True, "编译并重启完成"
