"""Shared helpers for the v1 CLI contract-freeze snapshots (M0).

Snapshots are stored as plain text under ``tests/baseline/snapshots`` and are
recorded from the *current* v1 code by running pytest with
``PBIWB_RECORD_SNAPSHOTS=1``.  The recorded golden files are committed; any
later refactor (notably M1's ``core/`` extraction) must produce byte-identical
stdout/stderr/exit codes after normalisation.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI = REPO_ROOT / "pbi_workbench.py"
SNAPSHOT_DIR = Path(__file__).resolve().parent / "snapshots"
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "mini_pbip"

TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?[+-]\d{2}:\d{2}")
RUN_ID_RE = re.compile(r"RUN-[0-9a-f]{8,}")
ELAPSED_RE = re.compile(r'"elapsed_seconds": [0-9.]+')


def make_project(root: Path):
    """Build a project/materials pair without creating a workspace."""
    project = root / "project"
    materials = root / "materials"
    project.mkdir(parents=True, exist_ok=True)
    materials.mkdir(parents=True, exist_ok=True)
    shutil.copytree(FIXTURES / "Mini.Report", project / "Mini.Report")
    shutil.copytree(FIXTURES / "Mini.SemanticModel", project / "Mini.SemanticModel")
    (project / "Mini.pbip").write_text(
        json.dumps({"artifacts": [{"report": {"path": "Mini.Report"}}]}, indent=2),
        encoding="utf-8",
    )
    return project, materials


def write_csv(path: Path, rows):
    import csv
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        csv.writer(stream).writerows(rows)
    return path


def invoke(args, cwd=None):
    """Run the v1 CLI in a subprocess and return (rc, stdout, stderr)."""
    proc = subprocess.run(
        [sys.executable, str(CLI)] + [str(arg) for arg in args],
        capture_output=True, text=True, cwd=str(cwd or REPO_ROOT),
    )
    return proc.returncode, proc.stdout, proc.stderr


def normalize(text: str, paths=()) -> str:
    """Mask volatile values so snapshots stay stable across runs/machines."""
    candidates = set()
    for item in paths:
        candidates.add(str(item))
        try:
            candidates.add(str(Path(item).resolve()))
        except OSError:
            pass
    for value in sorted(candidates, key=len, reverse=True):
        if value:
            text = text.replace(value, "<PATH>")
    repo_candidates = {str(REPO_ROOT), str(REPO_ROOT.resolve())}
    for value in sorted(repo_candidates, key=len, reverse=True):
        if value:
            text = text.replace(value.replace("\\", "\\\\"), "<REPO>")
            text = text.replace(value, "<REPO>")
    text = TIMESTAMP_RE.sub("<TS>", text)
    text = RUN_ID_RE.sub("RUN-<ID>", text)
    text = ELAPSED_RE.sub('"elapsed_seconds": <ELAPSED>', text)
    return text


def assert_snapshot(name: str, payload: dict):
    """Compare a normalised result against its committed golden file."""
    path = SNAPSHOT_DIR / (name + ".txt")
    body = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if os.environ.get("PBIWB_RECORD_SNAPSHOTS") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    assert path.is_file(), (
        "missing snapshot %s; run with PBIWB_RECORD_SNAPSHOTS=1 first" % path
    )
    assert path.read_text(encoding="utf-8") == body, (
        "snapshot drift in %s" % path
    )
