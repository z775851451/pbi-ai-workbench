"""Document schema constants shared by the core layer and the CLI.

M0 froze v1 behaviour. These markers are additive placeholders: readers must
accept documents with or without them and must not change behaviour based on
their presence.
"""
SCHEMA_VERSION = 1

# Documents that carry the schema_version placeholder at the top level.
DOCUMENT_KINDS = (
    "workspace.json",
    "item.json",
    "plan.json",
    "task-events.json",
)


def is_supported(version):
    """M0/M1 only know the v1 placeholder; unknown versions are not rejected."""
    return version in (None, SCHEMA_VERSION)
