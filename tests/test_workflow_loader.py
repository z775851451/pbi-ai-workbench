"""Single-source workflow and reference documentation checks."""

from pathlib import Path
import re
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]


class WorkflowSingleSourceTests(unittest.TestCase):
    def test_root_skill_frontmatter_and_reference_links_exist(self):
        root_skill = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(
            root_skill.startswith("---\n") or root_skill.startswith("---\r\n"),
            "SKILL.md frontmatter must start on line 1 without leading blank lines",
        )
        self.assertIn("name: pbi-dev-workflow", root_skill)

        referenced = sorted(set(re.findall(r"references/[a-z0-9-]+\.md", root_skill)))
        self.assertGreaterEqual(len(referenced), 6)
        for rel_path in referenced:
            self.assertTrue((REPO_ROOT / rel_path).is_file(), f"Missing referenced doc: {rel_path}")

    def test_docs_and_root_do_not_reference_removed_skills_dir(self):
        targets = [REPO_ROOT / "SKILL.md", REPO_ROOT / "README.md"]
        targets.extend(sorted((REPO_ROOT / "docs").glob("*.md")))
        for path in targets:
            content = path.read_text(encoding="utf-8")
            self.assertNotIn("Skills/pbi-dev-workflow", content, f"Stale link in {path}")
            self.assertNotIn("Skills\\pbi-dev-workflow", content, f"Stale link in {path}")

    def test_final_contract_command_is_manual_not_a_second_model_apply(self):
        stages_md = (REPO_ROOT / "references" / "stages.md").read_text(encoding="utf-8")
        final_stage = stages_md.split("## Stage 4：", 1)[1]
        commands = [
            line for line in final_stage.splitlines()
            if line.lstrip().startswith("python -X utf8 pbi_workbench.py apply-plan ")
        ]
        self.assertEqual(len(commands), 1)
        self.assertIn("--model-engine manual", commands[0])
        self.assertNotIn("--model-engine te2", commands[0])
        self.assertNotIn("--model-engine auto", commands[0])


if __name__ == "__main__":
    unittest.main()
