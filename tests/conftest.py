"""Shared pytest fixtures for pbi-ai-workbench tests."""
import importlib.util
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

# Set before imports and inherit into subprocesses. Tests never discover the
# user's live hub or write their persistent state. Real GUI smoke is separate.
_TEST_STATE = tempfile.TemporaryDirectory(prefix="pbiwb-tests-")
os.environ["PBI_WORKBENCH_STATE_DIR"] = _TEST_STATE.name
os.environ["PBI_WORKBENCH_HUB_NAME"] = "pbiwb-test-" + uuid.uuid4().hex
os.environ["PBI_WORKBENCH_NO_UI"] = "1"
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["PYTHONUTF8"] = "1"

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
SCRIPT = REPO_ROOT / "pbi_workbench.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _load_module():
    spec = importlib.util.spec_from_file_location("pbi_workbench", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["pbi_workbench"] = module
    spec.loader.exec_module(module)
    return module


pbi = _load_module()


def write_json(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def write_csv(path: Path, rows) -> Path:
    """rows: list of lists; first row is the header. Written with utf-8-sig like DAX exports."""
    import csv

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        csv.writer(stream).writerows(rows)
    return path


def build_workspace(tmp_path: Path) -> Path:
    """Create a real workspace via init() around a copy of the mini PBIP fixture."""
    import shutil

    project = tmp_path / "project"
    materials = tmp_path / "materials"
    workspace = tmp_path / "workspace"
    project.mkdir()
    materials.mkdir()

    shutil.copytree(FIXTURES / "mini_pbip" / "Mini.Report", project / "Mini.Report",
                    dirs_exist_ok=False)
    shutil.copytree(FIXTURES / "mini_pbip" / "Mini.SemanticModel",
                    project / "Mini.SemanticModel", dirs_exist_ok=False)
    (project / "Mini.pbip").write_text(
        json.dumps({"artifacts": [{"report": {"path": "Mini.Report"}}]}, indent=2),
        encoding="utf-8",
    )
    pbi.init(project, materials, workspace, "Mini.pbip")
    return workspace


@pytest.fixture()
def workspace(tmp_path):
    return build_workspace(tmp_path)
