"""M3 evidence completeness and reconciliation gate evaluator (L3 core).

Validates evidence artifacts persisted under ``<work-item>/evidence/``:
- Manifest presence and readability
- Required evidence kinds present on disk (query_results, refresh_log,
  row_count_reconcile by default)
- SHA-256 integrity match against ``manifest.json``
- Domain consistency: query results ok, refresh succeeded, row-count
  reconciliation passed (source table vs model table counts within tolerance),
  and numeric reconciliation passed when present.

Pure stdlib + L3 core; never imports UI libraries.
"""
from datetime import datetime, timezone
from pathlib import Path
import re

from .evidence import (
    EVIDENCE_DIR_NAME,
    EVIDENCE_FILES,
    EVIDENCE_KINDS,
    GATE_REPORT_FILENAME,
    MANIFEST_FILENAME,
    sha256_file,
)
from .fs import atomic_write, read_json
from .schema import SCHEMA_VERSION

GATE_REPORT_SCHEMA = "pbi-workbench.gate.report/v1"
DEFAULT_REQUIRED_EVIDENCE = EVIDENCE_KINDS
_SAFE_KIND_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _safe_int(value, default=0):
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _is_safe_evidence_kind(kind):
    return isinstance(kind, str) and bool(_SAFE_KIND_RE.fullmatch(kind))


def _resolve_required_kinds(required_kinds=None, config=None):
    if required_kinds is not None:
        return tuple(dict.fromkeys(required_kinds))
    if isinstance(config, dict):
        configured = (config.get("gate") or {}).get("required_evidence")
        if isinstance(configured, (list, tuple)) and configured:
            return tuple(dict.fromkeys(configured))
    return DEFAULT_REQUIRED_EVIDENCE


def _validate_kind_document(kind, doc):
    if not isinstance(doc, dict):
        return False, "%s evidence is not a JSON object" % kind
    status = doc.get("status")
    if kind == "query_results":
        queries = doc.get("queries")
        if not isinstance(queries, list):
            queries = []
        total = _safe_int(doc.get("total_queries"), len(queries))
        if status == "missing" or total < 1 or len(queries) < 1:
            return False, "query_results evidence has no query records"
        bad_queries = [
            q.get("name", "unknown") if isinstance(q, dict) else "invalid_entry"
            for q in queries
            if not isinstance(q, dict) or q.get("status") not in ("ok", "pass")
        ]
        if status != "ok" or bad_queries:
            suffix = " (%s)" % ", ".join(str(n) for n in bad_queries) if bad_queries else ""
            return False, "query_results status is %s%s" % (status, suffix)
        return True, None

    if kind == "refresh_log":
        summary = doc.get("summary") if isinstance(doc.get("summary"), dict) else {}
        entries = doc.get("entries")
        if not isinstance(entries, list):
            entries = []
        total = _safe_int(summary.get("total"), len(entries))
        failed = _safe_int(summary.get("failed"), 0)
        if status == "missing" or total < 1 or len(entries) < 1:
            return False, "refresh_log evidence has no refresh entries"
        failed_targets = [
            e.get("target", "unknown") if isinstance(e, dict) else "invalid_entry"
            for e in entries
            if not isinstance(e, dict) or e.get("status") != "ok"
        ]
        if status != "ok" or failed > 0 or failed_targets:
            suffix = " (%s)" % ", ".join(str(t) for t in failed_targets) if failed_targets else ""
            return False, "refresh_log reported failure%s" % suffix
        return True, None

    if kind == "row_count_reconcile":
        summary = doc.get("summary") if isinstance(doc.get("summary"), dict) else {}
        tables = doc.get("tables")
        if not isinstance(tables, list):
            tables = []
        total = _safe_int(summary.get("total_tables"), len(tables))
        failed = _safe_int(summary.get("failed_tables"), 0)
        errors = _safe_int(summary.get("error_tables"), 0)
        if status == "missing" or total < 1 or len(tables) < 1:
            return False, "row_count_reconcile evidence has no table records"
        bad = [
            (t.get("reason") or ("%s (%s)" % (t.get("table", "?"), t.get("status"))))
            if isinstance(t, dict) else "invalid_table_entry"
            for t in tables
            if not isinstance(t, dict) or t.get("status") != "pass"
        ]
        if status != "pass" or failed > 0 or errors > 0 or bad:
            detail = "; ".join(str(b) for b in bad) if bad else ("status=%s" % status)
            return False, "row_count_reconcile failed: %s" % detail
        return True, None

    # Generic fallback for custom evidence kinds
    if status in ("ok", "pass"):
        return True, None
    return False, "%s evidence status is %s" % (kind, status)


def evaluate_evidence_gate(
    item_folder,
    *,
    item=None,
    required_kinds=None,
    check_result=None,
    config=None,
    persist=True,
):
    """Evaluate evidence completeness, integrity, and reconciliation consistency."""
    folder = Path(item_folder)
    ev_dir = folder / EVIDENCE_DIR_NAME
    manifest_path = ev_dir / MANIFEST_FILENAME
    gate_path = ev_dir / GATE_REPORT_FILENAME
    req_kinds = list(_resolve_required_kinds(required_kinds, config))

    checks = []
    missing_evidence = []
    failed_checks = []
    reasons = []

    manifest = None
    manifest_error = None
    if not manifest_path.is_file():
        manifest_error = "evidence manifest missing: %s/%s" % (EVIDENCE_DIR_NAME, MANIFEST_FILENAME)
    else:
        try:
            manifest = read_json(manifest_path)
            if not isinstance(manifest, dict):
                manifest_error = "evidence manifest must be a JSON object"
                manifest = None
        except (OSError, ValueError) as exc:
            manifest_error = "evidence manifest unreadable: %s" % exc

    resolved_item = item or (manifest.get("item") if isinstance(manifest, dict) else folder.name)
    resolved_run_id = manifest.get("run_id") if isinstance(manifest, dict) else None

    if manifest_error:
        checks.append({
            "id": "evidence:manifest",
            "kind": "manifest",
            "passed": False,
            "status": "fail",
            "reason": manifest_error,
        })
        failed_checks.append("evidence:manifest")
        reasons.append(manifest_error)
        for kind in req_kinds:
            missing_evidence.append(kind)
    else:
        checks.append({
            "id": "evidence:manifest",
            "kind": "manifest",
            "passed": True,
            "status": "pass",
            "reason": None,
        })
        artifacts = manifest.get("artifacts") or {}
        # Always check every required kind, PLUS any optional known kind that is
        # present on disk (e.g. a failing row-count reconcile must never pass).
        kinds_to_check = list(req_kinds)
        for known in EVIDENCE_KINDS:
            if known not in kinds_to_check:
                if (ev_dir / EVIDENCE_FILES[known]).is_file():
                    kinds_to_check.append(known)

        ev_dir_resolved = ev_dir.resolve()
        for kind in kinds_to_check:
            check_id = "evidence:%s" % kind
            is_required = kind in req_kinds
            if not _is_safe_evidence_kind(kind):
                reason = "invalid evidence kind name: %r" % (kind,)
                failed_checks.append(check_id)
                reasons.append(reason)
                checks.append({
                    "id": check_id,
                    "kind": str(kind),
                    "passed": False,
                    "status": "fail",
                    "reason": reason,
                })
                continue

            filename = EVIDENCE_FILES.get(kind, "%s.json" % kind)
            file_path = ev_dir / filename
            try:
                file_path.resolve().relative_to(ev_dir_resolved)
            except ValueError:
                reason = "evidence path escapes evidence directory for %s" % kind
                failed_checks.append(check_id)
                reasons.append(reason)
                checks.append({
                    "id": check_id,
                    "kind": kind,
                    "passed": False,
                    "status": "fail",
                    "reason": reason,
                })
                continue

            meta = artifacts.get(kind) if isinstance(artifacts, dict) else None

            if not file_path.is_file():
                if is_required:
                    reason = "missing required evidence: %s (%s/%s)" % (kind, EVIDENCE_DIR_NAME, filename)
                    missing_evidence.append(kind)
                    failed_checks.append(check_id)
                    reasons.append(reason)
                    checks.append({
                        "id": check_id,
                        "kind": kind,
                        "passed": False,
                        "status": "missing",
                        "reason": reason,
                    })
                continue

            # Integrity check against manifest digest (mandatory for known/recorded artifacts)
            expected_sha = meta.get("sha256") if isinstance(meta, dict) else None
            actual_sha = sha256_file(file_path)
            if kind in EVIDENCE_KINDS and (not isinstance(expected_sha, str) or not expected_sha.strip()):
                reason = "evidence integrity metadata missing for %s (manifest lacks sha256)" % kind
                failed_checks.append(check_id)
                reasons.append(reason)
                checks.append({
                    "id": check_id,
                    "kind": kind,
                    "passed": False,
                    "status": "fail",
                    "reason": reason,
                })
                continue
            if expected_sha and actual_sha != expected_sha:
                reason = "evidence integrity mismatch for %s (manifest sha256 differs from disk)" % kind
                failed_checks.append(check_id)
                reasons.append(reason)
                checks.append({
                    "id": check_id,
                    "kind": kind,
                    "passed": False,
                    "status": "fail",
                    "reason": reason,
                })
                continue

            try:
                doc = read_json(file_path)
            except (OSError, ValueError) as exc:
                reason = "evidence %s unreadable: %s" % (kind, exc)
                failed_checks.append(check_id)
                reasons.append(reason)
                checks.append({
                    "id": check_id,
                    "kind": kind,
                    "passed": False,
                    "status": "fail",
                    "reason": reason,
                })
                continue

            ok, reason = _validate_kind_document(kind, doc)
            if not ok:
                if doc.get("status") == "missing" and is_required:
                    missing_evidence.append(kind)
                failed_checks.append(check_id)
                reasons.append(reason)
            checks.append({
                "id": check_id,
                "kind": kind,
                "passed": ok,
                "status": "pass" if ok else "fail",
                "reason": reason,
            })

    # Also verify numeric reconciliation report status when available.
    rec_status = None
    if isinstance(check_result, dict) and isinstance(check_result.get("summary"), dict):
        rec_status = check_result["summary"].get("status")
    elif isinstance(manifest, dict) and isinstance(manifest.get("reconcile_report"), dict):
        rec_status = manifest["reconcile_report"].get("status")

    if rec_status is not None:
        rec_ok = rec_status == "pass"
        rec_reason = None if rec_ok else ("reconcile status is %s" % rec_status)
        checks.append({
            "id": "gate:reconcile",
            "kind": "reconcile",
            "passed": rec_ok,
            "status": "pass" if rec_ok else "fail",
            "reason": rec_reason,
        })
        if not rec_ok:
            failed_checks.append("gate:reconcile")
            reasons.append(rec_reason)

    passed = len(failed_checks) == 0 and len(missing_evidence) == 0
    report = {
        "schema": GATE_REPORT_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "item": resolved_item,
        "run_id": resolved_run_id,
        "evaluated_at": _now(),
        "passed": passed,
        "status": "pass" if passed else "fail",
        "required_kinds": req_kinds,
        "checks": checks,
        "missing_evidence": missing_evidence,
        "failed_checks": failed_checks,
        "reasons": reasons,
        "manifest_path": "%s/%s" % (EVIDENCE_DIR_NAME, MANIFEST_FILENAME),
        "gate_report_path": "%s/%s" % (EVIDENCE_DIR_NAME, GATE_REPORT_FILENAME),
    }

    if persist and folder.is_dir():
        ev_dir.mkdir(parents=True, exist_ok=True)
        atomic_write(gate_path, report)

    return report
