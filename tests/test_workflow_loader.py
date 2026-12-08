"""Workflow loader/source checks without user profiles, Desktop or model access."""

import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1] / "Skills" / "pbi-dev-workflow"


class WorkflowLoaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.checkout = self.root / "L'Oréal 工作目录" / "Skills" / "pbi-dev-workflow"
        self.checkout.mkdir(parents=True)
        for name in ("install_loader.py", "SKILL.md"):
            shutil.copy2(SKILL_DIR / name, self.checkout / name)
        spec = importlib.util.spec_from_file_location(
            "workflow_loader", self.checkout / "install_loader.py")
        self.loader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.loader)

    def test_install_points_to_this_checkout_and_does_not_copy_workflow(self):
        target = self.root / "profile" / "skills" / "pbi-dev-workflow" / "SKILL.md"
        result = subprocess.run(
            [sys.executable, "-I", "-X", "utf8",
             str(self.checkout / "install_loader.py"), str(target)],
            cwd=self.root, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = target.read_text(encoding="utf-8")
        source = (self.checkout / "SKILL.md").resolve()
        self.assertIn(f"`{source.as_posix()}`", installed)
        self.assertIn("用 Read 工具完整读取", installed)
        self.assertIn("停止并说明加载失败", installed)
        self.assertEqual(installed, self.loader.render_loader(source))
        self.assertNotIn("### Stage", installed)
        self.assertNotIn("apply-plan", installed)
        self.assertNotIn("复杂度分级", installed)
        self.assertNotIn("Old duplicate workflow", installed)

    def test_reinstall_keeps_source_unchanged_and_replaces_stale_copy(self):
        source = self.checkout / "SKILL.md"
        original = source.read_bytes()
        target = self.root / "installed" / "SKILL.md"
        target.parent.mkdir()
        target.write_text("Old duplicate workflow", encoding="utf-8")
        self.loader.install_loader(target)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(target.read_text(encoding="utf-8"),
                         self.loader.render_loader(source))

    def test_installer_refuses_to_replace_authoritative_source(self):
        source = self.checkout / "SKILL.md"
        original = source.read_bytes()
        with self.assertRaisesRegex(ValueError, "must not overwrite"):
            self.loader.install_loader(source)
        self.assertEqual(source.read_bytes(), original)

    def test_missing_authoritative_source_fails_before_writing_loader(self):
        (self.checkout / "SKILL.md").unlink()
        target = self.root / "installed" / "SKILL.md"
        with self.assertRaises(FileNotFoundError):
            self.loader.install_loader(target)
        self.assertFalse(target.exists())

    def test_final_contract_command_is_manual_not_a_second_model_apply(self):
        workflow = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        final_stage = workflow.split("### Stage 4：", 1)[1]
        commands = [line for line in final_stage.splitlines()
                    if line.lstrip().startswith("python -X utf8 pbi_workbench.py apply-plan ")]
        self.assertEqual(len(commands), 1)
        self.assertIn("--model-engine manual", commands[0])
        self.assertNotIn("--model-engine te2", commands[0])
        self.assertNotIn("--model-engine auto", commands[0])


if __name__ == "__main__":
    unittest.main()
