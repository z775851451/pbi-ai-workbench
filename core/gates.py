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


def _now():
    return datetime.now(timezone.utc).isoformat()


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
        total = int(doc.get("total_queries") or 0)
        if status == "missing" or total < 1:
            return False, "query_results evidence has no query records"
        if status != "ok":
            failed_names = [
                q.get("name", "unknown")
                for q in (doc.get("queries") or [])
                if isinstance(q, dict) and q.get("status") not in ("ok", "pass")
            ]
            suffix = " (%s)" % ", ".join(failed_names) if failed_names else ""
            return False, "query_results status is %s%s" % (status, suffix)
        return True, None

    if kind == "refresh_log":
        summary = doc.get("summary") or {}
        total = int(summary.get("total") or 0)
        failed = int(summary.get("failed") or 0)
        if status == "missing" or total < 1:
            return False, "refresh_log evidence has no refresh entries"
        if status != "ok" or failed > 0:
            failed_targets = [
                e.get("target", "unknown")
                for e in (doc.get("entries") or [])
                if isinstance(e, dict) and e.get("status") != "ok"
            ]
            suffix = " (%s)" % ", ".join(failed_targets) if failed_targets else ""
            return False, "refresh_log reported failure%s" % suffix
        return True, None

    if kind == "row_count_reconcile":
        summary = doc.get("summary") or {}
        total = int(summary.get("total_tables") or 0)
        failed = int(summary.get("failed_tables") or 0)
        errors = int(summary.get("error_tables") or 0)
        if status == "missing" or total < 1:
            return False, "row_count_reconcile evidence has no table records"
        if status != "pass" or failed > 0 or errors > 0:
            bad = [
                t.get("reason") or ("%s (%s)" % (t.get("table", "?"), t.get("status")))
                for t in (doc.get("tables") or [])
                if isinstance(t, dict) and t.get("status") != "pass"
            ]
            detail = "; ".join(bad) if bad else ("status=%s" % status)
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

        for kind in kinds_to_check:
            check_id = "evidence:%s" % kind
            filename = EVIDENCE_FILES.get(kind, "%s.json" % kind)
            file_path = ev_dir / filename
            meta = artifacts.get(kind) if isinstance(artifacts, dict) else None
            is_required = kind in req_kinds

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

            # Integrity check against manifest digest when recorded
            expected_sha = meta.get("sha256") if isinstance(meta, dict) else None
            actual_sha = sha256_file(file_path)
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
