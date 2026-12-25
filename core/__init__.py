"""PBI Workbench core layer (M1).

L3 in the architecture: document schema, atomic persistence, event envelope
primitives and plan validation interfaces. No UI, no PBIP parsing, no DAX.
"""
from .schema import DOCUMENT_KINDS, SCHEMA_VERSION, is_supported
from .fs import atomic_write, read_json
from .config import load_workspace_config, schema_version_of
from .events import (
    EVENT_TYPES,
    envelope,
    extract_events_from_text,
    fold_events,
    parse_sse_lines,
    read_event_stream,
    read_events,
    unwrap_event,
)
from .plan import validate_plan, plan_document, load_plan
from .stages import STAGE_ORDER, STAGE_GOALS, required_stages, validate_order
from .templates import match_template, load_template, list_templates, template_dod
from .workbench import load_workbench_config, v2_enabled
from .evidence import (
    EVIDENCE_KINDS,
    EVIDENCE_FILES,
    collect_evidence,
    load_evidence_bundle,
    load_row_count_records,
    reconcile_row_counts,
    redact_payload,
)
from .gates import DEFAULT_REQUIRED_EVIDENCE, evaluate_evidence_gate
from .gateway import (
    GATEWAY_PROTOCOL,
    GATEWAY_METHODS,
    AgentGateway,
    create_http_server,
    validate_task_request,
)

__all__ = [
    "SCHEMA_VERSION", "DOCUMENT_KINDS", "is_supported",
    "atomic_write", "read_json",
    "load_workspace_config", "schema_version_of",
    "EVENT_TYPES", "envelope", "fold_events", "read_events",
    "unwrap_event", "parse_sse_lines", "extract_events_from_text", "read_event_stream",
    "validate_plan", "plan_document", "load_plan",
    "STAGE_ORDER", "STAGE_GOALS", "required_stages", "validate_order",
    "match_template", "load_template", "list_templates", "template_dod",
    "load_workbench_config", "v2_enabled",
    "EVIDENCE_KINDS", "EVIDENCE_FILES",
    "collect_evidence", "load_evidence_bundle",
    "load_row_count_records", "reconcile_row_counts", "redact_payload",
    "DEFAULT_REQUIRED_EVIDENCE", "evaluate_evidence_gate",
    "GATEWAY_PROTOCOL", "GATEWAY_METHODS",
    "AgentGateway", "create_http_server", "validate_task_request",
]
