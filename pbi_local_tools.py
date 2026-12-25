from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_MEASURE_TARGET_RE = re.compile(r"^\s*('(?:[^']|'')+'|[^'\[\]]+?)\s*\[([^\]]+)\]\s*$")

def _unquote_tmdl(name: str) -> str:
    text = (name or "").strip()
    if len(text) >= 2 and text.startswith("'") and text.endswith("'"):
        return text[1:-1].replace("''", "'")
    return text

def _quote_dax_table(name: str) -> str:
    return "'" + _unquote_tmdl(name).replace("'", "''") + "'"

def find_te2_executable(cfg=None) -> Path | None:
    cfg = cfg or {}
    candidates = []
    if cfg.get("te2_path"):
        candidates.append(Path(cfg["te2_path"]).expanduser())
    if os.environ.get("PBI_TE2_PATH"):
        candidates.append(Path(os.environ["PBI_TE2_PATH"]).expanduser())
    local_app = os.environ.get("LOCALAPPDATA", "")
    candidates.extend([
        Path(r"C:\Program Files (x86)\Tabular Editor\TabularEditor.exe"),
        Path(r"C:\Program Files\Tabular Editor\TabularEditor.exe"),
    ])
    if local_app:
        candidates.extend([
            Path(local_app) / "Programs" / "TabularEditor2" / "TabularEditor.exe",
            Path(local_app) / "TabularEditor" / "TabularEditor.exe",
            Path(local_app) / "Tabular Editor" / "TabularEditor.exe",
        ])
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    found = shutil.which("TabularEditor.exe")
    return Path(found).resolve() if found else None

def find_dscmd_executable(cfg=None) -> Path | None:
    cfg = cfg or {}
    candidates = []
    if cfg.get("dscmd_path"):
        candidates.append(Path(cfg["dscmd_path"]).expanduser())
    if os.environ.get("PBI_DSCMD_PATH"):
        candidates.append(Path(os.environ["PBI_DSCMD_PATH"]).expanduser())
    local_app = os.environ.get("LOCALAPPDATA", "")
    candidates.extend([
        Path(r"C:\Program Files\DAX Studio\dscmd.exe"),
        Path(r"C:\Program Files (x86)\DAX Studio\dscmd.exe"),
    ])
    if local_app:
        candidates.append(Path(local_app) / "DAX Studio" / "dscmd.exe")
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    found = shutil.which("dscmd.exe")
    return Path(found).resolve() if found else None

def resolve_definition_dir(cfg: dict) -> Path:
    project = Path(cfg["project"]).resolve()
    pbip_name = cfg.get("pbip")
    if not pbip_name:
        raise ValueError("workspace.json is missing 'pbip'.")
    pbip_file = project / pbip_name
    if not pbip_file.is_file():
        raise ValueError(f"PBIP file not found: {pbip_file}")
    pbip_data = json.loads(pbip_file.read_text(encoding="utf-8-sig"))
    for artifact in pbip_data.get("artifacts") or []:
        rel = (artifact.get("report") or {}).get("path")
        if not rel:
            continue
        report_dir = (project / rel).resolve()
        pbir = report_dir / "definition.pbir"
        if not pbir.is_file():
            continue
        pbir_data = json.loads(pbir.read_text(encoding="utf-8-sig"))
        model_ref = ((pbir_data.get("datasetReference") or {}).get("byPath") or {}).get("path")
        if model_ref:
            definition_dir = (report_dir / model_ref).resolve() / "definition"
            if definition_dir.is_dir():
                return definition_dir
    for cand in sorted(project.glob("*.SemanticModel/definition")):
        if cand.is_dir():
            return cand.resolve()
    raise ValueError("Cannot locate local SemanticModel 'definition' directory from PBIP.")

def parse_measure_target(change: dict) -> tuple[str, str]:
    table = (change.get("table") or "").strip()
    raw_target = (change.get("target") or change.get("name") or "").strip()
    match = _MEASURE_TARGET_RE.match(raw_target)
    if match:
        parsed_table = _unquote_tmdl(match.group(1))
        parsed_measure = match.group(2).strip()
        return (table or parsed_table), parsed_measure
    if table and raw_target:
        return _unquote_tmdl(table), raw_target
    raise ValueError(
        f"Measure change {change.get('id') or raw_target!r} must specify 'table' or use 'Table[Measure]' format."
    )

def _is_non_measure_change(change: dict) -> bool:
    kind = str(change.get("kind") or change.get("type") or "").strip().lower()
    if kind and kind != "measure":
        return True
    target = str(change.get("target") or "").strip()
    if change.get("action") in {"add", "modify", "remove"} and target and "[" not in target and not change.get("table"):
        return True
    return False

def _b64(text: str | None) -> str:
    return base64.b64encode((text or "").encode("utf-8")).decode("ascii")

def build_te2_script(changes: list[dict], result_path: Path) -> str:
    """Generate a TE2 C# script using UTF-8 Base64 literals to avoid escaping issues."""
    lines = [
        "using System;",
        "using System.IO;",
        "using System.Text;",
        "using System.Collections.Generic;",
        "",
        "Func<string, string> D = (s) => string.IsNullOrEmpty(s) ? \"\" : Encoding.UTF8.GetString(Convert.FromBase64String(s));",
        "Func<string, string> J = (s) => {",
        "    if (s == null) return \"null\";",
        "    var sb = new StringBuilder(\"\\\"\");",
        "    foreach (char c in s) {",
        "        switch (c) {",
        "            case '\\\\': sb.Append(\"\\\\\\\\\"); break;",
        "            case '\\\"': sb.Append(\"\\\\\\\"\"); break;",
        "            case '\\n': sb.Append(\"\\\\n\"); break;",
        "            case '\\r': sb.Append(\"\\\\r\"); break;",
        "            case '\\t': sb.Append(\"\\\\t\"); break;",
        "            default:",
        "                if (c < ' ') sb.AppendFormat(\"\\\\u{0:X4}\", (int)c);",
        "                else sb.Append(c);",
        "                break;",
        "        }",
        "    }",
        "    sb.Append(\"\\\"\");",
        "    return sb.ToString();",
        "};",
        "",
        "var results = new List<string>();",
    ]

    for change in changes:
        table_name, measure_name = parse_measure_target(change)
        action = change["action"]
        step_id = str(change.get("id") or measure_name)
        folder = str(change.get("folder") or "")
        dax = str(change.get("dax") or "")
        fmt = str(change.get("format_string") or change.get("formatString") or "")
        desc = str(change.get("description") or "")

        lines.extend([
            "{",
            f"    string stepId = D(\"{_b64(step_id)}\");",
            f"    string tblName = D(\"{_b64(table_name)}\");",
            f"    string mName = D(\"{_b64(measure_name)}\");",
            f"    string folderName = D(\"{_b64(folder)}\");",
            f"    string action = D(\"{_b64(action)}\");",
            f"    string dax = D(\"{_b64(dax)}\");",
            f"    string fmt = D(\"{_b64(fmt)}\");",
            f"    string desc = D(\"{_b64(desc)}\");",
            "    string status = \"success\";",
            "    string msg = \"\";",
            "    try {",
            "        if (!Model.Tables.Contains(tblName)) {",
            "            throw new Exception(\"Table not found: \" + tblName);",
            "        }",
            "        var tbl = Model.Tables[tblName];",
            "        if (action == \"remove\") {",
            "            if (!tbl.Measures.Contains(mName)) {",
            "                throw new Exception(\"Measure not found for removal: \" + mName);",
            "            }",
            "            tbl.Measures[mName].Delete();",
            "        } else {",
            "            var m = tbl.Measures.Contains(mName) ? tbl.Measures[mName] : tbl.AddMeasure(mName, dax, folderName);",
            "            if (!string.IsNullOrEmpty(dax)) m.Expression = dax;",
            "            if (!string.IsNullOrEmpty(folderName)) m.DisplayFolder = folderName;",
            "            if (!string.IsNullOrEmpty(fmt)) m.FormatString = fmt;",
            "            if (!string.IsNullOrEmpty(desc)) m.Description = desc;",
            "        }",
            "    } catch (Exception ex) {",
            "        status = \"error\";",
            "        msg = ex.Message;",
            "    }",
            "    results.Add(\"{\" +",
            "        \"\\\"id\\\":\" + J(stepId) + \",\" +",
            "        \"\\\"table\\\":\" + J(tblName) + \",\" +",
            "        \"\\\"name\\\":\" + J(mName) + \",\" +",
            "        \"\\\"display_folder\\\":\" + J(folderName) + \",\" +",
            "        \"\\\"action\\\":\" + J(action) + \",\" +",
            "        \"\\\"status\\\":\" + J(status) + \",\" +",
            "        \"\\\"message\\\":\" + J(msg) + \"}\");",
            "}",
        ])

    lines.extend([
        f"string outPath = D(\"{_b64(str(result_path))}\");",
        "string jsonOut = \"[\\n  \" + string.Join(\",\\n  \", results) + \"\\n]\";",
        "File.WriteAllText(outPath, jsonOut, new UTF8Encoding(false));",
    ])
    return "\n".join(lines) + "\n"

def _parse_bpa_output(stdout_text: str, stderr_text: str) -> dict:
    combined = "\n".join([stdout_text or "", stderr_text or ""]).splitlines()
    violations = []
    for line in combined:
        stripped = line.strip()
        if not stripped:
            continue
        if "violates rule" in stripped.lower() or "best practice" in stripped.lower():
            violations.append(stripped)
    return {
        "violation_count": len(violations),
        "violations": violations[:200],
        "stdout_tail": (stdout_text or "").splitlines()[-40:],
        "stderr_tail": (stderr_text or "").splitlines()[-20:],
    }

def apply_plan_with_te2(
    cfg: dict,
    work_dir: Path,
    changes: list[dict],
    live: bool = False,
    bpa_rules: str | None = None,
) -> dict:
    te2 = find_te2_executable(cfg)
    if te2 is None:
        raise ValueError(
            "TabularEditor.exe not found. Set 'te2_path' in workspace.json or install Tabular Editor 2."
        )

    non_measures = [c for c in changes if _is_non_measure_change(c)]
    if non_measures:
        kinds = sorted({str(c.get("kind") or c.get("type") or "non_measure") for c in non_measures})
        raise ValueError(
            "TE2 计划执行目前只支持度量，不支持这些对象类型: "
            + ", ".join(kinds)
            + "。请通过对应的模型或 PBIR 工具执行，再向胶囊登记结果。"
        )

    script_path = work_dir / "apply_plan.cs"
    result_path = work_dir / "te_result.json"
    bpa_report_path = work_dir / "te_bpa_report.json"
    if result_path.exists():
        result_path.unlink()

    script_text = build_te2_script(changes, result_path)
    script_path.write_text(script_text, encoding="utf-8")

    bpa_arg = bpa_rules or cfg.get("bpa_rules_path")
    analyze_args = ["-A", str(bpa_arg)] if bpa_arg and Path(bpa_arg).is_file() else ["-A"]

    snapshot_dir = None
    definition_dir = None
    if live:
        pbip_stem = Path(cfg.get("pbip") or "").stem
        cmd = [str(te2), "-L"]
        if pbip_stem:
            cmd.append(pbip_stem)
        cmd.extend(["-S", str(script_path), *analyze_args])
    else:
        definition_dir = resolve_definition_dir(cfg)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        snapshot_dir = work_dir / "snapshots" / f"pre_apply_{stamp}"
        snapshot_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(definition_dir, snapshot_dir)

        canonical_snap = work_dir / "model-snapshot"
        if not canonical_snap.exists():
            shutil.copytree(definition_dir, canonical_snap)

        cmd = [
            str(te2),
            str(definition_dir),
            "-S",
            str(script_path),
            *analyze_args,
            "-TMDL",
            str(definition_dir),
        ]

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
        check=False,
    )

    bpa_report = _parse_bpa_output(proc.stdout, proc.stderr)
    bpa_report_path.write_text(json.dumps(bpa_report, ensure_ascii=False, indent=2), encoding="utf-8")

    items = []
    if result_path.is_file():
        items = json.loads(result_path.read_text(encoding="utf-8"))

    item_errors = [entry for entry in items if entry.get("status") != "success"]
    ok = proc.returncode == 0 and bool(items) and not item_errors

    rolled_back = False
    if not ok and not live and snapshot_dir and definition_dir and snapshot_dir.is_dir():
        if definition_dir.exists():
            shutil.rmtree(definition_dir)
        shutil.copytree(snapshot_dir, definition_dir)
        rolled_back = True

    return {
        "ok": ok,
        "engine": "te2",
        "mode": "live" if live else "offline_tmdl",
        "te2_executable": str(te2),
        "returncode": proc.returncode,
        "rolled_back": rolled_back,
        "snapshot": str(snapshot_dir) if snapshot_dir else None,
        "script": str(script_path),
        "result_file": str(result_path) if result_path.is_file() else None,
        "bpa_report": str(bpa_report_path),
        "bpa_violations": bpa_report["violation_count"],
        "applied_count": sum(1 for entry in items if entry.get("status") == "success"),
        "error_count": len(item_errors),
        "items": items,
        "stderr_tail": bpa_report["stderr_tail"],
    }

def _find_desktop_database_for_server(target_server: str) -> str | None:
    """Resolve the Analysis Services database ID for a local Power BI Desktop port."""
    text = (target_server or "").strip().lower()
    if not (text.startswith("localhost:") or text.startswith("127.0.0.1:")):
        return None
    port = text.split(":", 1)[1].strip()
    if not port.isdigit():
        return None
    local_app = os.environ.get("LOCALAPPDATA", "")
    if not local_app:
        return None
    as_root = Path(local_app) / "Microsoft" / "Power BI Desktop" / "AnalysisServicesWorkspaces"
    if not as_root.is_dir():
        return None
    for ws_dir in as_root.iterdir():
        data_dir = ws_dir / "Data"
        port_file = data_dir / "msmdsrv.port.txt"
        if not port_file.is_file():
            continue
        raw_port = port_file.read_bytes().replace(b"\x00", b"").decode("utf-8", errors="ignore").strip()
        if raw_port == port:
            db_files = sorted(data_dir.glob("*.db.xml"))
            if db_files:
                stem = db_files[0].name[:-len(".db.xml")]
                return stem.rsplit(".", 1)[0] if "." in stem else stem
    return None


def run_dscmd_query(
    cfg: dict,
    dax_query: str,
    server: str | None = None,
    timeout: int = 60,
    database: str | None = None,
) -> dict:
    dscmd = find_dscmd_executable(cfg)
    if dscmd is None:
        raise ValueError(
            "dscmd.exe not found. Set 'dscmd_path' in workspace.json or install DAX Studio."
        )

    target_server = server or cfg.get("pbip")
    if not target_server:
        raise ValueError("No server specified and 'pbip' is missing in workspace.json.")
    resolved_db = database or _find_desktop_database_for_server(str(target_server))

    with tempfile.TemporaryDirectory(prefix="pbiwb-dax-") as tmp_dir:
        tmp = Path(tmp_dir)
        query_file = tmp / "query.dax"
        out_file = tmp / "result.json"
        query_file.write_text(dax_query, encoding="utf-8")

        cmd = [
            str(dscmd),
            "csv",
            str(out_file),
            "--server",
            str(target_server),
        ]
        if resolved_db:
            cmd.extend(["-d", str(resolved_db)])
        cmd.extend([
            "-f",
            str(query_file),
            "-t",
            "JSON",
        ])
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
        if proc.returncode != 0 or not out_file.is_file():
            detail = (proc.stderr or proc.stdout or "").strip()
            raise ValueError(
                f"DAX Studio CLI failed for server {target_server!r}. "
                f"Ensure Power BI Desktop has the target .pbip open (or pass --server localhost:<port>). "
                f"Detail: {detail[:300]}"
            )
        rows = json.loads(out_file.read_text(encoding="utf-8-sig"))
        return {"ok": True, "server": str(target_server), "rows": rows}

def probe_values(
    cfg: dict,
    columns: list[str],
    limit: int = 30,
    server: str | None = None,
) -> dict:
    if not columns:
        raise ValueError("Provide at least one column such as \"'Table'[Column]\".")
    results = []
    target_server = server or cfg.get("pbip")
    for raw_col in columns:
        match = _MEASURE_TARGET_RE.match(raw_col)
        if not match:
            raise ValueError(f"Invalid column reference {raw_col!r}. Expected 'Table'[Column].")
        table_name = _unquote_tmdl(match.group(1))
        col_name = match.group(2).strip()
        col_ref = f"{_quote_dax_table(table_name)}[{col_name}]"

        count_res = run_dscmd_query(
            cfg,
            f'EVALUATE ROW("DistinctCount", COUNTROWS(VALUES({col_ref})))',
            server=target_server,
        )
        distinct_count = 0
        if count_res["rows"]:
            first_row = count_res["rows"][0]
            distinct_count = next(iter(first_row.values()), 0)

        sample_res = run_dscmd_query(
            cfg,
            f"EVALUATE TOPN({int(limit)}, VALUES({col_ref}))",
            server=target_server,
        )
        samples = [
            next(iter(row.values()), None)
            for row in (sample_res["rows"] or [])
            if isinstance(row, dict)
        ]
        results.append({
            "table": table_name,
            "column": col_name,
            "distinct_count": distinct_count,
            "is_truncated": isinstance(distinct_count, int) and distinct_count > limit,
            "sample_values": samples,
        })

    return {
        "ok": True,
        "server": str(target_server),
        "limit": limit,
        "columns": results,
    }


def format_dax_local(dax: str) -> str:
    """Pure local offline DAX formatter (never calls external web services)."""
    text = (dax or "").strip()
    if not text:
        return ""
    if "\n" in text or len(text) <= 72:
        return text

    out = []
    indent = 0
    in_single = False
    in_double = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "'" and not in_double:
            in_single = not in_single
            out.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            out.append(ch)
        elif not in_single and not in_double:
            if ch == "(":
                indent += 1
                out.append("(\n" + "    " * indent)
                while i + 1 < n and text[i + 1] == " ":
                    i += 1
            elif ch == ")":
                indent = max(0, indent - 1)
                out.append("\n" + "    " * indent + ")")
            elif ch == ",":
                out.append(",\n" + "    " * indent)
                while i + 1 < n and text[i + 1] == " ":
                    i += 1
            else:
                out.append(ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out)
