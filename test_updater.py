import os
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
