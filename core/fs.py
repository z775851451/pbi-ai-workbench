"""L1 filesystem adapter used by the L3 core.

Byte-identical to the v1 helpers in ``pbi_workbench.py``: same
``ensure_ascii=False``, two-space indent, trailing newline, hidden temp file,
atomic replace and Windows retry. Accepts ``pathlib.Path`` like v1.
"""
import json
import time
import uuid
from pathlib import Path


def read_json(file):
    """Read a JSON document, tolerating a UTF-8 BOM (legacy DAX exports)."""
    return json.loads(file.read_text(encoding="utf-8-sig"))


def atomic_write(file, data):
    """Atomically write text or JSON via a hidden temp file + rename."""
    file = Path(file)
    file.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(
        data, ensure_ascii=False, indent=2
    ) + "\n"
    temp = file.with_name("." + file.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(text, encoding="utf-8")
        for attempt in range(4):
            try:
                temp.replace(file)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) != 5 or attempt == 3:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        temp.unlink(missing_ok=True)
