import os
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from core import updater


class UpdaterTests(unittest.TestCase):
    def test_upstream_branch_ancestor_means_no_update(self):
        svc = {
            "id": "gemini2api",
            "version_source": {
                "type": "git",
                "repo": "Mag1cFall/Gemini-Web2API",
                "branch": "fix/video-semaphore-panic",
                "upstream_branch": "main",
                "dir_rel": "Gemini2API",
            },
        }
        with (
            patch.object(updater.subprocess, "check_output", return_value="abcdef1234567890\trefs/heads/main\n"),
            patch.object(updater.subprocess, "run", return_value=MagicMock(returncode=0)),
        ):
            res = updater.check_single_remote_update(svc, {"local_commit": "d82d5c1"}, ".", "http://127.0.0.1:7897")
        self.assertFalse(res["has_update"])
        self.assertEqual(res["remote_version"], "abcdef1")
        self.assertEqual(res["update_message"], "最新")

    def test_upstream_branch_not_ancestor_means_has_update(self):
        svc = {
            "id": "gemini2api",
            "version_source": {
                "type": "git",
                "repo": "Mag1cFall/Gemini-Web2API",
                "branch": "fix/video-semaphore-panic",
                "upstream_branch": "main",
                "dir_rel": "Gemini2API",
            },
        }
        with (
            patch.object(updater.subprocess, "check_output", return_value="9999999000000000\trefs/heads/main\n"),
            patch.object(updater.subprocess, "run", return_value=MagicMock(returncode=1)),
        ):
            res = updater.check_single_remote_update(svc, {"local_commit": "d82d5c1"}, ".", "http://127.0.0.1:7897")
        self.assertTrue(res["has_update"])
        self.assertEqual(res["remote_version"], "9999999")

    def test_needs_rebuild_keeps_has_update_when_head_matches_remote(self):
        svc = {
            "id": "gemini2api",
            "version_source": {
                "type": "git",
                "repo": "Mag1cFall/Gemini-Web2API",
                "branch": "main",
                "dir_rel": "Gemini2API",
                "build_kind": "go_gemini",
            },
        }
        with patch.object(updater.subprocess, "check_output", return_value="8694e63ff176959\trefs/heads/main\n"):
            res = updater.check_single_remote_update(
                svc,
                {"local_commit": "8694e63", "needs_rebuild": True},
                ".",
                "http://127.0.0.1:7897",
            )
        self.assertTrue(res["has_update"])
        self.assertEqual(res["update_message"], "待编译 (8694e63)")

    def test_built_commit_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, ".git"), exist_ok=True)
            self.assertEqual(updater.get_built_commit(tmp), "")
            updater.record_built_commit(tmp, "51a98a11bf74")
            self.assertTrue(updater.commits_match(updater.get_built_commit(tmp), "51a98a1"))

    def test_needs_frontend_rebuild_skips_when_dist_present_and_no_frontend_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "frontend"), exist_ok=True)
            with open(os.path.join(tmp, "frontend", "package.json"), "w", encoding="utf-8") as f:
                f.write("{}")
            dist = os.path.join(tmp, "internal", "webui", "dist")
            os.makedirs(dist, exist_ok=True)
            with open(os.path.join(dist, "index.html"), "w", encoding="utf-8") as f:
                f.write("ok")

            with patch.object(updater.subprocess, "run", return_value=MagicMock(stdout="")):
                self.assertFalse(updater.needs_frontend_rebuild(tmp, "aaa", "bbb"))
            with patch.object(updater.subprocess, "run", return_value=MagicMock(stdout="frontend/src/App.tsx\n")):
                self.assertTrue(updater.needs_frontend_rebuild(tmp, "aaa", "bbb"))

    def test_needs_frontend_rebuild_supports_web_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "web"), exist_ok=True)
            with open(os.path.join(tmp, "web", "package.json"), "w", encoding="utf-8") as f:
                f.write("{}")
            dist = os.path.join(tmp, "internal", "webui", "dist")
            os.makedirs(dist, exist_ok=True)
            with open(os.path.join(dist, "index.html"), "w", encoding="utf-8") as f:
                f.write("ok")
            with patch.object(updater.subprocess, "run", return_value=MagicMock(stdout="web/src/App.vue\n")):
                self.assertTrue(updater.needs_frontend_rebuild(tmp, "aaa", "bbb"))

    def test_needs_frontend_install_detects_missing_dep_and_lockfile_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            fe_dir = os.path.join(tmp, "web")
            os.makedirs(os.path.join(fe_dir, "node_modules", "react"), exist_ok=True)
            with open(os.path.join(fe_dir, "package.json"), "w", encoding="utf-8") as f:
                f.write('{"dependencies": {"react": "19.0.0", "@tanstack/react-virtual": "3.14.13"}}')

            self.assertTrue(updater.needs_frontend_install(tmp, "web", fe_dir, "aaa", "bbb"))

            os.makedirs(os.path.join(fe_dir, "node_modules", "@tanstack", "react-virtual"), exist_ok=True)
            with patch.object(updater.subprocess, "run", return_value=MagicMock(stdout="")):
                self.assertFalse(updater.needs_frontend_install(tmp, "web", fe_dir, "aaa", "bbb"))
            with patch.object(updater.subprocess, "run", return_value=MagicMock(stdout="web/pnpm-lock.yaml\n")):
                self.assertTrue(updater.needs_frontend_install(tmp, "web", fe_dir, "aaa", "bbb"))

    def test_build_go_gateway_installs_frontend_deps_before_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = os.path.join(tmp, "Gemini2API")
            fe_dir = os.path.join(repo_dir, "web")
            os.makedirs(fe_dir, exist_ok=True)
            with open(os.path.join(fe_dir, "package.json"), "w", encoding="utf-8") as f:
                f.write('{"dependencies": {"@tanstack/react-virtual": "3.14.13"}}')
            with open(os.path.join(fe_dir, "pnpm-lock.yaml"), "w", encoding="utf-8") as f:
                f.write("lockfileVersion: '9.0'\n")
            svc = {"id": "gemini2api"}
            vs = {"build_kind": "go_gemini", "exe_rel": os.path.join("Gemini2API", "gemini-web2api.exe")}

            calls = []

            def fake_run(cmd, **_kwargs):
                calls.append(cmd)
                return MagicMock(returncode=0, stderr="", stdout="")

            with (
                patch.object(updater, "needs_frontend_rebuild", return_value=True),
                patch.object(updater, "_resolve_frontend_runner", return_value=(["corepack", "pnpm"], True)),
                patch.object(updater.subprocess, "run", side_effect=fake_run),
            ):
                ok, _ = updater.build_go_gateway(
                    svc, vs, repo_dir, tmp, {}, False, lambda *_a: None, prev_head="aaa", cur_head="bbb"
                )

            self.assertTrue(ok)
            self.assertEqual(calls[0], ["corepack", "pnpm", "install", "--frozen-lockfile"])
            self.assertEqual(calls[1], ["corepack", "pnpm", "run", "build"])

    def test_build_go_gateway_aistudio_unmounts_subst_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = os.path.join(tmp, "AIStudio2API")
            os.makedirs(repo_dir, exist_ok=True)
            os.makedirs(os.path.join(repo_dir, ".deps", "spidermonkey", "windows-amd64", "lib"), exist_ok=True)
            os.makedirs(os.path.join(repo_dir, ".deps", "libwebp", "windows-amd64", "lib"), exist_ok=True)
            exe_path = os.path.join(repo_dir, "aistudio2api.exe")
            with open(exe_path, "wb") as f:
                f.write(b"old_exe")
            svc = {"id": "aistudio2api"}
            vs = {"build_kind": "go_aistudio", "exe_rel": os.path.join("AIStudio2API", "aistudio2api.exe")}

            calls = []

            def fake_run(cmd, **_kwargs):
                calls.append(cmd)
                if cmd[0] == "subst":
                    return MagicMock(returncode=0)
                return MagicMock(returncode=1, stderr="compile error", stdout="")

            with (
                patch.object(updater, "find_llvm_mingw_bin", return_value=r"C:\llvm\bin"),
                patch.object(updater, "needs_frontend_rebuild", return_value=False),
                patch.object(updater.subprocess, "check_call", side_effect=lambda cmd, **kw: calls.append(cmd)),
                patch.object(updater.subprocess, "run", side_effect=fake_run),
            ):
                ok, msg = updater.build_go_gateway(svc, vs, repo_dir, tmp, {}, False, lambda *_a: None)

            self.assertFalse(ok)
            self.assertIn("Go 编译失败", msg)
            self.assertTrue(any(c[0] == "subst" and "/D" in c for c in calls))

    def test_build_go_gateway_aistudio_missing_deps_fails_early(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = os.path.join(tmp, "AIStudio2API")
            os.makedirs(repo_dir, exist_ok=True)
            svc = {"id": "aistudio2api"}
            vs = {"build_kind": "go_aistudio", "exe_rel": os.path.join("AIStudio2API", "aistudio2api.exe")}
            with patch.object(updater, "needs_frontend_rebuild", return_value=False):
                ok, msg = updater.build_go_gateway(svc, vs, repo_dir, tmp, {}, False, lambda *_a: None)
            self.assertFalse(ok)
            self.assertIn(".deps", msg)


if __name__ == "__main__":
    unittest.main()


class DiagnoseUpdateTests(unittest.TestCase):
    """preflight 三分类 + 备份 + 一键对齐，用真实临时 git 仓库验证。"""

    def _init_repo(self, repo_dir: str) -> None:
        os.makedirs(repo_dir, exist_ok=True)
        updater._git(repo_dir, "init", "-b", "main")
        updater._git(repo_dir, "config", "user.email", "t@t")
        updater._git(repo_dir, "config", "user.name", "t")

    def _commit(self, repo_dir: str, fname: str, content: str, msg: str) -> None:
        with open(os.path.join(repo_dir, fname), "w", encoding="utf-8") as f:
            f.write(content)
        updater._git(repo_dir, "add", ".")
        updater._git(repo_dir, "commit", "-m", msg)

    def _clone_as_remote(self, src: str, dst: str) -> None:
        self._init_repo(dst)
        updater._git(dst, "remote", "add", "origin", src)
        updater._git(dst, "fetch", "origin", "main")
        updater._git(dst, "checkout", "-B", "main", "origin/main")

    def test_fastforward_when_no_local_commits(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            self._init_repo(src)
            self._commit(src, "a.txt", "1", "c1")
            repo = os.path.join(tmp, "repo")
            self._clone_as_remote(src, repo)
            self._commit(src, "a.txt", "2", "c2")
            updater._git(repo, "fetch", "origin", "main")
            diag = updater.diagnose_update(repo, "origin/main")
            self.assertEqual(diag["kind"], "fastforward")
            self.assertEqual(diag["ahead"], 0)
            self.assertEqual(diag["behind"], 1)

    def test_diverged_when_local_has_own_commits(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            self._init_repo(src)
            self._commit(src, "a.txt", "1", "c1")
            repo = os.path.join(tmp, "repo")
            self._clone_as_remote(src, repo)
            self._commit(repo, "local.txt", "x", "local-only")
            self._commit(src, "a.txt", "2", "c2")
            updater._git(repo, "fetch", "origin", "main")
            diag = updater.diagnose_update(repo, "origin/main")
            self.assertEqual(diag["kind"], "diverged")
            self.assertEqual(diag["ahead"], 1)

    def test_unrelated_histories_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            self._init_repo(src)
            self._commit(src, "a.txt", "1", "c1")
            repo = os.path.join(tmp, "repo")
            self._init_repo(repo)
            self._commit(repo, "b.txt", "old", "old-history")
            updater._git(repo, "remote", "add", "origin", src)
            updater._git(repo, "fetch", "origin", "main")
            diag = updater.diagnose_update(repo, "origin/main")
            self.assertEqual(diag["kind"], "unrelated")
            self.assertFalse(diag["base_found"])

    def test_backup_branch_creates_named_ref(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            self._init_repo(repo)
            self._commit(repo, "a.txt", "1", "c1")
            ok, name = updater.backup_branch(repo, label="pre-update")
            self.assertTrue(ok)
            self.assertTrue(name.startswith("backup/pre-update-"))
            code, _ = updater._git(repo, "rev-parse", "--verify", name)
            self.assertEqual(code, 0)

    def test_align_rejected_when_local_content_not_in_remote_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            self._init_repo(src)
            self._commit(src, "a.txt", "1", "c1")
            repo = os.path.join(tmp, "repo")
            self._init_repo(repo)
            self._commit(repo, "b.txt", "unique-local-work", "real local change")
            updater._git(repo, "remote", "add", "origin", src)
            updater._git(repo, "fetch", "origin", "main")
            ok, msg = updater.align_to_remote(repo, "origin/main")
            self.assertFalse(ok)
            self.assertIn("拒绝", msg)

    def test_align_allowed_when_tree_matches_remote_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            self._init_repo(src)
            self._commit(src, "a.txt", "same-content", "c1")
            self._commit(src, "a.txt", "v2", "c2")
            repo = os.path.join(tmp, "repo")
            self._init_repo(repo)
            self._commit(repo, "a.txt", "v2", "rewritten-history-same-content")
            updater._git(repo, "remote", "add", "origin", src)
            updater._git(repo, "fetch", "origin", "main")
            ok, msg = updater.align_to_remote(repo, "origin/main")
            self.assertTrue(ok, msg)
            self.assertIn("备份", msg)
            code, head = updater._git(repo, "rev-parse", "HEAD")
            self.assertEqual(code, 0)
            self.assertEqual(head.strip(), updater.diagnose_update(repo, "origin/main")["remote_head"])

    def test_tail_of_output_extracts_git_error(self):
        err = subprocess.CalledProcessError(128, "git pull")
        err.output = "FAILED: git pull\nfatal: refusing to merge unrelated histories"
        tail = updater.tail_of_output(err)
        self.assertIn("refusing to merge unrelated histories", tail)


if __name__ == "__main__":
    unittest.main()


class AlignBuildIntegrationTests(unittest.TestCase):
    """对齐后应触发重编译：验证 commits_match 门控逻辑。"""

    def test_commits_match_gate_for_align_rebuild(self):
        # 对齐后 HEAD 与 built_commit 不同 → 需要编译
        self.assertFalse(updater.commits_match("abc1234", "def5678"))
        self.assertTrue(updater.commits_match("abc1234", "abc"))
        # built_commit 为空（从未编译过）→ commits_match 为 False → 需要编译
        self.assertFalse(updater.commits_match("", "def5678"))

    def test_check_message_distinguishes_failure_from_timeout(self):
        # 网络断开时 update_message 应含具体错误而非统一「超时」
        svc = {
            "id": "test",
            "version_source": {"type": "git", "repo": "x/y", "branch": "main", "dir_rel": "nonexistent"},
        }
        with patch.object(
            updater.subprocess,
            "check_output",
            side_effect=subprocess.CalledProcessError(128, "git ls-remote", output="fatal: unable to access 'https://github.com/': Could not resolve host"),
        ):
            res = updater.check_single_remote_update(svc, {}, ".", "")
        self.assertIn("检查失败", res["update_message"])
        self.assertIn("Could not resolve host", res["update_message"])
