"""M3 evidence collection and structured persistence for the L3 core.

Collects auditable, human-reviewable evidence artifacts under
``<work-item>/evidence/``:
- ``query-results.json``: structured query / reconciliation execution results
- ``refresh-log.json``: workspace and/or dataset refresh execution logs
- ``row-count-reconcile.json``: source table vs model table row-count checks
- ``manifest.json``: integrity index with SHA-256 digests and completeness state

Pure stdlib + L3 core only; never imports UI libraries or parses PBIP files.
"""
import csv
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

from .fs import atomic_write, read_json
from .schema import SCHEMA_VERSION

EVIDENCE_DIR_NAME = "evidence"
MANIFEST_FILENAME = "manifest.json"
GATE_REPORT_FILENAME = "gate-report.json"

EVIDENCE_KINDS = ("query_results", "refresh_log", "row_count_reconcile")
EVIDENCE_FILES = {
    "query_results": "query-results.json",
    "refresh_log": "refresh-log.json",
    "row_count_reconcile": "row-count-reconcile.json",
}

MANIFEST_SCHEMA = "pbi-workbench.evidence.manifest/v1"
QUERY_RESULTS_SCHEMA = "pbi-workbench.evidence.query_results/v1"
REFRESH_LOG_SCHEMA = "pbi-workbench.evidence.refresh_log/v1"
ROW_COUNT_SCHEMA = "pbi-workbench.evidence.row_count_reconcile/v1"

MAX_SAMPLE_ROWS = 50


def _now():
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path):
    """Return hex SHA-256 digest of a file on disk."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def redact_payload(data, patterns=None):
    """Recursively mask sensitive keys or regex matches before writing evidence.

    Pattern forms:
    - ``key:<name>``: replaces any mapping value whose key matches ``<name>``
      case-insensitively with ``"[REDACTED]"``.
    - Any other string: compiled as a regular expression and substituted with
      ``"[REDACTED]"`` inside string values.
    """
    if not patterns:
        return data
    key_names = set()
    regexes = []
    for raw in patterns:
        if not isinstance(raw, str) or not raw:
            continue
        if raw.lower().startswith("key:"):
            key_names.add(raw[4:].strip().casefold())
        else:
            try:
                regexes.append(re.compile(raw))
            except re.error as exc:
                raise ValueError("Invalid redaction regex %r: %s" % (raw, exc)) from exc

    def _walk(value):
        if isinstance(value, dict):
            cleaned = {}
            for k, v in value.items():
                if str(k).casefold() in key_names:
                    cleaned[k] = "[REDACTED]"
                else:
                    cleaned[k] = _walk(v)
            return cleaned
        if isinstance(value, list):
            return [_walk(item) for item in value]
        if isinstance(value, str):
            text = value
            for pattern in regexes:
                text = pattern.sub("[REDACTED]", text)
            return text
        return value

    return _walk(data)


def _parse_non_negative_int(value, field_name):
    if value is None or isinstance(value, bool):
        return None, "%s is missing" % field_name
    if isinstance(value, int):
        if value < 0:
            return None, "%s must be non-negative (got %d)" % (field_name, value)
        return value, None
    if isinstance(value, float):
        if value.is_integer() and value >= 0:
            return int(value), None
        return None, "%s must be a non-negative integer (got %r)" % (field_name, value)
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if re.fullmatch(r"\d+", text):
            return int(text), None
        return None, "%s is not a valid non-negative integer: %r" % (field_name, value)
    return None, "%s has unsupported type %s" % (field_name, type(value).__name__)


def load_row_count_records(source):
    """Load source-vs-model table row-count entries from a path, list, or dict.

    Supported formats:
    - ``list[dict]``: ``[{"table": "Sales", "source_rows": 100, "model_rows": 100}]``
    - ``dict`` with ``"tables"`` list
    - ``dict`` mapping table name -> ``{"source_rows": ..., "model_rows": ...}``
    - JSON file containing any of the above
    - CSV file with columns ``table,source_rows,model_rows`` (plus optional
      ``source_table``, ``model_table``, ``tolerance``)
    """
    if source is None:
        return None
    if isinstance(source, (str, Path)):
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError("Row-count input file not found: %s" % path)
        if path.suffix.lower() == ".csv":
            records = []
            with path.open("r", encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                for row in reader:
                    cleaned = {
                        (k or "").strip(): (v.strip() if isinstance(v, str) else v)
                        for k, v in row.items()
                        if k is not None
                    }
                    if any(cleaned.values()):
                        records.append(cleaned)
            return records
        source = read_json(path)

    if isinstance(source, list):
        return [dict(item) if isinstance(item, dict) else {"raw": item} for item in source]
    if isinstance(source, dict):
        if isinstance(source.get("tables"), list):
            return [dict(item) if isinstance(item, dict) else {"raw": item}
                    for item in source["tables"]]
        records = []
        for table_name, entry in source.items():
            if isinstance(entry, dict):
                item = dict(entry)
                item.setdefault("table", str(table_name))
                records.append(item)
            else:
                records.append({"table": str(table_name), "raw": entry})
        return records
    raise ValueError("Unsupported row-count records payload.")


def reconcile_row_counts(records, *, default_tolerance=0, item=None, run_id=None):
    """Compare source-table vs model-table row counts into a reviewable record."""
    if records is None:
        normalized = []
    elif isinstance(records, (str, Path, dict)):
        normalized = load_row_count_records(records) or []
    elif isinstance(records, list):
        normalized = list(records)
    else:
        raise ValueError("Unsupported row-count records type.")

    tables = []
    passed = 0
    failed = 0
    errors = 0
    total_source = 0
    total_model = 0
    total_abs_diff = 0

    for index, raw in enumerate(normalized):
        if not isinstance(raw, dict):
            errors += 1
            tables.append({
                "table": "entry_%d" % index,
                "source_table": None,
                "model_table": None,
                "source_rows": None,
                "model_rows": None,
                "diff": None,
                "abs_diff": None,
                "diff_ratio": None,
                "tolerance": default_tolerance,
                "status": "error",
                "reason": "row-count entry must be an object",
            })
            continue

        table = str(
            raw.get("table")
            or raw.get("model_table")
            or raw.get("source_table")
            or ("table_%d" % (index + 1))
        ).strip()
        source_table = str(raw.get("source_table") or table).strip()
        model_table = str(raw.get("model_table") or table).strip()

        raw_tol = raw.get("tolerance", default_tolerance)
        tol, tol_err = _parse_non_negative_int(
            default_tolerance if raw_tol in (None, "") else raw_tol, "tolerance"
        )
        src_val = raw.get("source_rows")
        if src_val is None and "source_count" in raw:
            src_val = raw.get("source_count")
        mdl_val = raw.get("model_rows")
        if mdl_val is None and "model_count" in raw:
            mdl_val = raw.get("model_count")

        src_rows, src_err = _parse_non_negative_int(src_val, "source_rows")
        mdl_rows, mdl_err = _parse_non_negative_int(mdl_val, "model_rows")

        errs = [e for e in (src_err, mdl_err, tol_err) if e]
        if errs:
            errors += 1
            tables.append({
                "table": table,
                "source_table": source_table,
                "model_table": model_table,
                "source_rows": src_rows,
                "model_rows": mdl_rows,
                "diff": None,
                "abs_diff": None,
                "diff_ratio": None,
                "tolerance": tol if tol is not None else default_tolerance,
                "status": "error",
                "reason": "; ".join(errs),
            })
            continue

        diff = mdl_rows - src_rows
        abs_diff = abs(diff)
        if src_rows > 0:
            diff_ratio = round(abs_diff / src_rows, 6)
        else:
            diff_ratio = 0.0 if abs_diff == 0 else None

        total_source += src_rows
        total_model += mdl_rows
        total_abs_diff += abs_diff

        if abs_diff <= tol:
            status = "pass"
            reason = None
            passed += 1
        else:
            status = "fail"
            reason = "row count mismatch on %s (source=%d, model=%d, diff=%+d, tolerance=%d)" % (
                table, src_rows, mdl_rows, diff, tol
            )
            failed += 1

        entry = {
            "table": table,
            "source_table": source_table,
            "model_table": model_table,
            "source_rows": src_rows,
            "model_rows": mdl_rows,
            "diff": diff,
            "abs_diff": abs_diff,
            "diff_ratio": diff_ratio,
            "tolerance": tol,
            "status": status,
            "reason": reason,
        }
        if raw.get("scope"):
            entry["scope"] = str(raw["scope"])
        if raw.get("query"):
            entry["query"] = str(raw["query"])
        tables.append(entry)

    if not tables:
        overall_status = "missing"
    elif failed == 0 and errors == 0:
        overall_status = "pass"
    else:
        overall_status = "fail"

    return {
        "schema": ROW_COUNT_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "kind": "row_count_reconcile",
        "item": item,
        "run_id": run_id,
        "collected_at": _now(),
        "status": overall_status,
        "summary": {
            "total_tables": len(tables),
            "passed_tables": passed,
            "failed_tables": failed,
            "error_tables": errors,
            "total_source_rows": total_source,
            "total_model_rows": total_model,
            "total_abs_diff": total_abs_diff,
        },
        "tables": tables,
    }


def _load_extra_queries(extra_queries):
    if extra_queries is None:
        return []
    if isinstance(extra_queries, (str, Path)):
        path = Path(extra_queries)
        if not path.is_file():
            raise FileNotFoundError("Query results file not found: %s" % path)
        if path.suffix.lower() == ".csv":
            with path.open("r", encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                rows = list(reader)
                fieldnames = list(reader.fieldnames or [])
            columns = list(rows[0].keys()) if rows else fieldnames
            return [{
                "source": "external_csv",
                "name": path.name,
                "status": "ok" if rows else "empty",
                "row_count": len(rows),
                "columns": columns,
                "sample_rows": rows[:MAX_SAMPLE_ROWS],
                "sha256": sha256_file(path),
                "artifact_path": str(path),
            }]
        data = read_json(path)
        return _normalize_query_entries(data, default_source="external_json", artifact_path=str(path))
    return _normalize_query_entries(extra_queries, default_source="external")


def _normalize_query_entries(data, *, default_source="external", artifact_path=None):
    if isinstance(data, dict) and isinstance(data.get("queries"), list):
        raw_list = data["queries"]
    elif isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        raw_list = [data]
    else:
        raise ValueError("Unsupported query results payload.")

    entries = []
    for index, raw in enumerate(raw_list):
        if not isinstance(raw, dict):
            entries.append({
                "source": default_source,
                "name": "query_%d" % (index + 1),
                "status": "error",
                "row_count": 0,
                "columns": [],
                "sample_rows": [],
                "error": "query entry must be an object",
            })
            continue
        rows = raw.get("rows")
        sample = raw.get("sample_rows")
        if sample is None and isinstance(rows, list):
            sample = rows[:MAX_SAMPLE_ROWS]
        sample = list(sample or [])[:MAX_SAMPLE_ROWS]
        row_count = raw.get("row_count")
        if row_count is None:
            row_count = len(rows) if isinstance(rows, list) else len(sample)
        columns = list(raw.get("columns") or [])
        if not columns and sample and isinstance(sample[0], dict):
            columns = list(sample[0].keys())
        raw_status = raw.get("status")
        if raw_status is None:
            ok_flag = raw.get("ok")
            if ok_flag is False or raw.get("error"):
                status = "failed"
            else:
                status = "ok"
        else:
            status = str(raw_status).lower()
        parsed_row_count, _rc_err = _parse_non_negative_int(row_count, "row_count")
        entry = {
            "source": str(raw.get("source") or default_source),
            "name": str(raw.get("name") or ("query_%d" % (index + 1))),
            "status": status,
            "row_count": parsed_row_count if parsed_row_count is not None else 0,
            "columns": columns,
            "sample_rows": sample,
            "warnings": list(raw.get("warnings") or []),
            "error": raw.get("error"),
        }
        if raw.get("query"):
            entry["query"] = str(raw["query"])
        if raw.get("sha256"):
            entry["sha256"] = str(raw["sha256"])
        if raw.get("artifact_path") or artifact_path:
            entry["artifact_path"] = str(raw.get("artifact_path") or artifact_path)
        entries.append(entry)
    return entries


def build_query_results_evidence(
    *, item, run_id=None, check_result=None, self_checks=None, extra_queries=None
):
    """Build structured query-results evidence from reconcile, self-checks, or inputs."""
    queries = []

    if isinstance(check_result, dict) and isinstance(check_result.get("summary"), dict):
        summary = check_result["summary"]
        run_dir = Path(check_result["run"]) if check_result.get("run") else None
        comp_rows = []
        comp_path = None
        if run_dir and (run_dir / "comparison.json").is_file():
            comp_path = run_dir / "comparison.json"
            try:
                comp_rows = read_json(comp_path)
            except (OSError, ValueError):
                comp_rows = []
        status = summary.get("status") or "unknown"
        q_status = "ok" if status == "pass" else "failed"
        entry = {
            "source": "reconcile",
            "name": "reconcile:%s" % (summary.get("scope_user_asserted") or "default"),
            "status": q_status,
            "reconcile_status": status,
            "row_count": int(summary.get("unique_keys_count") or 0),
            "keys": list(summary.get("keys") or []),
            "metrics": list(summary.get("metrics") or []),
            "counts": dict(summary.get("counts") or {}),
            "actual": summary.get("actual"),
            "baseline": summary.get("baseline"),
            "columns": list(summary.get("keys") or []) + list(summary.get("metrics") or []),
            "sample_rows": comp_rows[:MAX_SAMPLE_ROWS] if isinstance(comp_rows, list) else [],
            "warnings": list(summary.get("warnings") or []),
            "error": summary.get("reason"),
            "artifact_path": str(comp_path) if comp_path else (str(run_dir / "run.json") if run_dir else None),
        }
        if comp_path and comp_path.is_file():
            entry["sha256"] = sha256_file(comp_path)
        queries.append(entry)

    if isinstance(self_checks, dict) and isinstance(self_checks.get("checks"), list):
        for idx, check in enumerate(self_checks["checks"]):
            if not isinstance(check, dict):
                continue
            queries.append({
                "source": "self_check",
                "name": str(check.get("name") or ("self_check_%d" % (idx + 1))),
                "status": "ok" if not check.get("error") else "failed",
                "row_count": int(check.get("row_count") or 0),
                "columns": list(check.get("columns") or []),
                "sample_rows": list(check.get("sample_rows") or [])[:MAX_SAMPLE_ROWS],
                "warnings": list(check.get("warnings") or []),
                "error": check.get("error"),
                "artifact_path": check.get("out_csv"),
                "executed_at": check.get("time"),
            })

    queries.extend(_load_extra_queries(extra_queries))

    failed = sum(
        1 for q in queries
        if q.get("status") not in ("ok", "pass")
    )
    if not queries:
        overall = "missing"
    elif failed > 0:
        overall = "failed"
    else:
        overall = "ok"

    return {
        "schema": QUERY_RESULTS_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "kind": "query_results",
        "item": item,
        "run_id": run_id,
        "collected_at": _now(),
        "status": overall,
        "total_queries": len(queries),
        "summary": {
            "total": len(queries),
            "succeeded": len(queries) - failed,
            "failed": failed,
            "total_rows": sum(int(q.get("row_count") or 0) for q in queries),
        },
        "queries": queries,
    }


def _load_extra_refresh_logs(extra_logs):
    if extra_logs is None:
        return []
    if isinstance(extra_logs, (str, Path)):
        path = Path(extra_logs)
        if not path.is_file():
            raise FileNotFoundError("Refresh log file not found: %s" % path)
        data = read_json(path)
        return _normalize_refresh_entries(data, default_source="dataset_refresh")
    return _normalize_refresh_entries(extra_logs, default_source="dataset_refresh")


def _normalize_refresh_entries(data, *, default_source="dataset_refresh"):
    if isinstance(data, dict) and isinstance(data.get("entries"), list):
        raw_list = data["entries"]
    elif isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        raw_list = [data]
    else:
        raise ValueError("Unsupported refresh log payload.")

    entries = []
    for index, raw in enumerate(raw_list):
        if not isinstance(raw, dict):
            entries.append({
                "source": default_source,
                "target": "refresh_%d" % (index + 1),
                "status": "failed",
                "error": "refresh log entry must be an object",
            })
            continue
        raw_status = raw.get("status")
        if raw_status is None:
            if raw.get("ok") is False or raw.get("error"):
                status = "failed"
            else:
                status = "ok"
        else:
            lowered = str(raw_status).lower()
            status = "ok" if lowered in ("ok", "pass", "succeeded", "completed") else "failed"
        entry = {
            "source": str(raw.get("source") or default_source),
            "target": str(raw.get("target") or raw.get("table") or raw.get("dataset") or ("refresh_%d" % (index + 1))),
            "status": status,
            "started_at": raw.get("started_at"),
            "finished_at": raw.get("finished_at"),
            "elapsed_seconds": raw.get("elapsed_seconds"),
            "warnings": list(raw.get("warnings") or []),
            "error": raw.get("error"),
        }
        if raw.get("rows_loaded") is not None:
            entry["rows_loaded"] = raw["rows_loaded"]
        if isinstance(raw.get("counters"), dict) and raw.get("counters"):
            entry["counters"] = dict(raw["counters"])
        entries.append(entry)
    return entries


def build_refresh_log_evidence(
    *, item, run_id=None, refresh_result=None, broken_references=None,
    refresh_timing=None, extra_logs=None
):
    """Build structured refresh-log evidence from workspace refresh and/or dataset logs."""
    entries = []
    timing = refresh_timing or {}

    if isinstance(refresh_result, dict):
        counters = {
            k: refresh_result.get(k)
            for k in ("discovered", "scanned", "reused", "processed", "removed")
            if refresh_result.get(k) is not None
        }
        status_counts = refresh_result.get("status_counts") or {}
        error_count = int(status_counts.get("error") or 0)
        entry_status = "failed" if error_count > 0 or refresh_result.get("error") else "ok"
        entries.append({
            "source": "workspace_refresh",
            "target": "workspace",
            "status": entry_status,
            "started_at": timing.get("started_at"),
            "finished_at": timing.get("finished_at") or _now(),
            "elapsed_seconds": timing.get("elapsed_seconds"),
            "counters": counters,
            "status_counts": dict(status_counts),
            "broken_references": broken_references,
            "warnings": list(refresh_result.get("project_warnings") or []),
            "git_status": refresh_result.get("git_status"),
            "desktop_status": refresh_result.get("desktop_status"),
            "error": refresh_result.get("error") or (
                "%d material extraction error(s)" % error_count if error_count > 0 else None
            ),
        })

    entries.extend(_load_extra_refresh_logs(extra_logs))

    failed = sum(1 for e in entries if e.get("status") != "ok")
    if not entries:
        overall = "missing"
    elif failed > 0:
        overall = "failed"
    else:
        overall = "ok"

    return {
        "schema": REFRESH_LOG_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "kind": "refresh_log",
        "item": item,
        "run_id": run_id,
        "collected_at": _now(),
        "status": overall,
        "summary": {
            "total": len(entries),
            "succeeded": len(entries) - failed,
            "failed": failed,
        },
        "entries": entries,
    }


def _extract_run_id(check_result):
    if isinstance(check_result, dict) and check_result.get("run"):
        return Path(check_result["run"]).name
    return None


def collect_evidence(
    item_folder,
    item,
    *,
    run_id=None,
    check_result=None,
    refresh_result=None,
    broken_references=None,
    refresh_timing=None,
    row_counts=None,
    query_results=None,
    refresh_log=None,
    redact_patterns=None,
    preserve_existing=False,
):
    """Collect and persist structured M3 evidence files + manifest.json."""
    folder = Path(item_folder)
    ev_dir = folder / EVIDENCE_DIR_NAME
    ev_dir.mkdir(parents=True, exist_ok=True)

    resolved_run_id = run_id or _extract_run_id(check_result)

    # Auto-discover self-checks and row-counts under checks/ when not explicitly provided.
    self_checks_doc = None
    self_checks_path = folder / "checks" / "self-checks.json"
    if self_checks_path.is_file():
        try:
            self_checks_doc = read_json(self_checks_path)
        except (OSError, ValueError):
            self_checks_doc = None

    effective_row_counts = row_counts
    if effective_row_counts is None:
        default_rc = folder / "checks" / "row-counts.json"
        if default_rc.is_file():
            effective_row_counts = default_rc

    docs = {
        "query_results": build_query_results_evidence(
            item=item,
            run_id=resolved_run_id,
            check_result=check_result,
            self_checks=self_checks_doc,
            extra_queries=query_results,
        ),
        "refresh_log": build_refresh_log_evidence(
            item=item,
            run_id=resolved_run_id,
            refresh_result=refresh_result,
            broken_references=broken_references,
            refresh_timing=refresh_timing,
            extra_logs=refresh_log,
        ),
        "row_count_reconcile": reconcile_row_counts(
            effective_row_counts,
            item=item,
            run_id=resolved_run_id,
        ),
    }

    artifacts = {}
    present_kinds = []
    missing_kinds = []

    for kind in EVIDENCE_KINDS:
        filename = EVIDENCE_FILES[kind]
        target = ev_dir / filename
        rel_path = "%s/%s" % (EVIDENCE_DIR_NAME, filename)
        doc = docs[kind]

        if doc["status"] == "missing":
            if preserve_existing and target.is_file():
                try:
                    existing = read_json(target)
                    if isinstance(existing, dict) and existing.get("status") != "missing":
                        doc = existing
                except (OSError, ValueError):
                    pass
            if doc["status"] == "missing":
                target.unlink(missing_ok=True)
                missing_kinds.append(kind)
                artifacts[kind] = {
                    "kind": kind,
                    "path": rel_path,
                    "exists": False,
                    "status": "missing",
                    "sha256": None,
                    "size_bytes": 0,
                    "summary": doc.get("summary") or {},
                }
                continue

        if doc is docs[kind]:
            to_write = redact_payload(doc, redact_patterns)
            atomic_write(target, to_write)
            doc = to_write

        present_kinds.append(kind)
        artifacts[kind] = {
            "kind": kind,
            "path": rel_path,
            "exists": True,
            "status": doc.get("status"),
            "sha256": sha256_file(target),
            "size_bytes": target.stat().st_size,
            "summary": doc.get("summary") or {},
        }

    reconcile_report = None
    if isinstance(check_result, dict) and check_result.get("run"):
        run_json = Path(check_result["run"]) / "run.json"
        if run_json.is_file():
            try:
                rel = run_json.resolve().relative_to(folder.resolve()).as_posix()
            except ValueError:
                rel = str(run_json)
            reconcile_report = {
                "run_id": resolved_run_id,
                "path": rel,
                "status": (check_result.get("summary") or {}).get("status"),
                "sha256": sha256_file(run_json),
            }

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "item": item,
        "run_id": resolved_run_id,
        "collected_at": _now(),
        "evidence_dir": EVIDENCE_DIR_NAME,
        "artifacts": artifacts,
        "present_kinds": present_kinds,
        "missing_kinds": missing_kinds,
        "complete": len(missing_kinds) == 0,
        "reconcile_report": reconcile_report,
    }
    atomic_write(ev_dir / MANIFEST_FILENAME, manifest)
    return manifest


def load_evidence_bundle(item_folder):
    """Read manifest, structured evidence documents, and gate report from disk."""
    folder = Path(item_folder)
    ev_dir = folder / EVIDENCE_DIR_NAME
    manifest_path = ev_dir / MANIFEST_FILENAME
    gate_path = ev_dir / GATE_REPORT_FILENAME

    manifest = None
    if manifest_path.is_file():
        try:
            manifest = read_json(manifest_path)
        except (OSError, ValueError):
            manifest = None

    documents = {}
    for kind, filename in EVIDENCE_FILES.items():
        path = ev_dir / filename
        if path.is_file():
            try:
                documents[kind] = read_json(path)
            except (OSError, ValueError):
                documents[kind] = None
        else:
            documents[kind] = None

    gate_report = None
    if gate_path.is_file():
        try:
            gate_report = read_json(gate_path)
        except (OSError, ValueError):
            gate_report = None

    return {
        "manifest": manifest,
        "documents": documents,
        "gate": gate_report,
        "evidence_dir": str(ev_dir),
    }
