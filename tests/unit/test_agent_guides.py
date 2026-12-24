"""校验仓库内的 Agent 入口，不能替代客户端运行验证。"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]


class AgentGuideTests(unittest.TestCase):
    def test_direct_imports(self):
        self.assertTrue((ROOT / "AGENTS.md").is_file())
        for name in ("CLAUDE.md", "GEMINI.md"):
            with self.subTest(name=name):
                self.assertIn("@AGENTS.md", (ROOT / name).read_text(encoding="utf8").splitlines())
        self.assertIn("read: [AGENTS.md]", (ROOT / ".aider.conf.yml").read_text(encoding="utf8"))

    def test_project_rules_resolve_to_root_guide(self):
        for name in (".github/copilot-instructions.md", ".junie/AGENTS.md",
                     ".continue/rules/prismgate.md", ".trae/rules/project_rules.md"):
            with self.subTest(name=name):
                path = ROOT / name
                links = re.findall(r"\[AGENTS\.md\]\(([^)]+)\)", path.read_text(encoding="utf8"))
                self.assertEqual([(path.parent / link).resolve() for link in links], [ROOT / "AGENTS.md"])
