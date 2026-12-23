from pathlib import Path
import pbi_workbench as wb


def test_material_files_iter_skips_raw_and_design_when_curated_exists(tmp_path: Path):
    mat = tmp_path / "01.项目调研"
    (mat / "00_原始材料").mkdir(parents=True)
    (mat / "01_设计素材").mkdir(parents=True)

    curated = mat / "POE - Report Spec (Clean).xlsx"
    raw_old = mat / "00_原始材料" / "old_spec.xlsx"
    design_bg = mat / "01_设计素材" / "bg.png"
    design_html = mat / "01_设计素材" / "prototype.html"

    curated.write_text("clean", encoding="utf-8")
    raw_old.write_text("old", encoding="utf-8")
    design_bg.write_bytes(b"png")
    design_html.write_text("<html></html>", encoding="utf-8")

    found = [p.relative_to(mat).as_posix() for p in wb.material_files_iter(mat)]
    assert found == ["POE - Report Spec (Clean).xlsx"]


def test_material_files_iter_falls_back_to_raw_when_no_curated_in_root(tmp_path: Path):
    mat = tmp_path / "01.项目调研"
    (mat / "00_原始材料").mkdir(parents=True)
    (mat / "01_设计素材").mkdir(parents=True)

    raw_doc = mat / "00_原始材料" / "draft.md"
    design_bg = mat / "01_设计素材" / "logo.png"
    raw_doc.write_text("# draft", encoding="utf-8")
    design_bg.write_bytes(b"png")

    found = [p.relative_to(mat).as_posix() for p in wb.material_files_iter(mat)]
    assert found == ["00_原始材料/draft.md"]
