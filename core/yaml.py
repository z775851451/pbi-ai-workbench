"""Minimal YAML subset parser (zero third-party dependencies).

Supports the structures used by ``workbench.yaml`` and task templates:
mappings, block/flow sequences, flow mappings, scalars, inline comments and
``#`` comments. Not a general YAML implementation; unsupported constructs
raise ValueError with a clear message rather than silently mis-parsing.
"""
import json
import re

_COMMENT = re.compile(r"\s+#(?![^'\"]*['\"])")
_KEY_RE = re.compile(r"^([^:#]+):\s*(.*)$")


def _strip_comment(line):
    # Remove trailing comments outside quotes.
    quote = None
    for index, char in enumerate(line):
        if char in ("'", '"'):
            if quote is None:
                quote = char
            elif quote == char:
                quote = None
        elif char == "#" and quote is None and (index == 0 or line[index - 1].isspace()):
            return line[:index].rstrip()
    return line.rstrip()


def _parse_scalar(text):
    text = text.strip()
    if not text:
        return ""
    if text[0] in ("'", '"') and text[-1] == text[0] and len(text) >= 2:
        raw = text[1:-1]
        return raw.replace("''", "'") if text[0] == "'" else json.loads(text)
    lowered = text.lower()
    if lowered in ("true", "yes"):
        return True
    if lowered in ("false", "no"):
        return False
    if lowered in ("null", "~"):
        return None
    if re.fullmatch(r"[-+]?\d+", text):
        return int(text)
    if re.fullmatch(r"[-+]?(?:\d+\.\d*|\.\d+)(?:[eE][-+]?\d+)?", text):
        return float(text)
    if text.startswith("[") and text.endswith("]"):
        return [_parse_scalar(part) for part in _split_flow(text[1:-1]) if part.strip()]
    if text.startswith("{") and text.endswith("}"):
        result = {}
        for part in _split_flow(text[1:-1]):
            if not part.strip():
                continue
            key, sep, value = part.partition(":")
            if not sep:
                raise ValueError("invalid flow mapping: %s" % text)
            result[_parse_scalar(key)] = _parse_scalar(value)
        return result
    return text


def _split_flow(text):
    parts, depth, quote, current = [], 0, None, []
    for char in text:
        if char in ("'", '"'):
            if quote is None:
                quote = char
            elif quote == char:
                quote = None
        if quote is None and char in "[{":
            depth += 1
        if quote is None and char in "]}":
            depth -= 1
        if quote is None and depth == 0 and char == ",":
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return parts


def loads(text):
    """Parse a small YAML subset into plain Python objects."""
    lines = []
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if "\t" in raw[:len(raw) - len(raw.lstrip())]:
            raise ValueError("YAML indentation must use spaces")
        cleaned = _strip_comment(raw)
        if cleaned.strip():
            lines.append((len(cleaned) - len(cleaned.lstrip()), cleaned.strip()))

    def parse_block(index, indent):
        if index >= len(lines):
            return None, index
        if lines[index][1].startswith("- "):
            result = []
            while index < len(lines) and lines[index][0] == indent \
                    and lines[index][1].startswith("- "):
                item = lines[index][1][2:].strip()
                index += 1
                first = _KEY_RE.match(item) if item else None
                if first:
                    # Sequence item that starts a mapping: "- key: value"
                    # followed by sibling keys indented two spaces deeper.
                    entry = {_parse_scalar(first.group(1)):
                             _parse_scalar(first.group(2).strip())}
                    child_indent = indent + 2
                    if index < len(lines) and lines[index][0] == child_indent \
                            and not lines[index][1].startswith("- "):
                        siblings, index = parse_block(index, child_indent)
                        entry.update(siblings)
                    result.append(entry)
                elif item:
                    result.append(_parse_scalar(item))
                elif index < len(lines) and lines[index][0] > indent:
                    value, index = parse_block(index, lines[index][0])
                    result.append(value)
                else:
                    result.append(None)
            return result, index

        result = {}
        while index < len(lines) and lines[index][0] == indent:
            line = lines[index][1]
            match = _KEY_RE.match(line)
            if not match:
                raise ValueError("invalid YAML line: %s" % line)
            key = _parse_scalar(match.group(1))
            value = match.group(2).strip()
            index += 1
            if value:
                result[key] = _parse_scalar(value)
            elif index < len(lines) and lines[index][0] > indent:
                result[key], index = parse_block(index, lines[index][0])
            else:
                result[key] = None
        return result, index

    if not lines:
        return {}
    parsed, end = parse_block(0, lines[0][0])
    if end != len(lines):
        raise ValueError("invalid YAML indentation near line %d" % (end + 1))
    return parsed


def load(path):
    with open(path, "r", encoding="utf-8-sig") as stream:
        return loads(stream.read())
