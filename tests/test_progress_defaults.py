"""CLI progress defaults and suppression of child task windows."""
import json
import sys

import pytest

from conftest import pbi


COMMAND_ARGS = {
    "init": ["project", "materials"],
    "new": ["workspace", "REQ-001", "新增度量"],
    "context": ["workspace", "REQ-001", "Sales"],
    "validate": ["workspace", "REQ-001"],
    "probe-values": ["workspace", "'Sales'[Status]"],
    "run-dax": ["workspace", 'EVALUATE ROW("x", 1)'],
    "refresh": ["workspace"],
    "diff-inventory": ["workspace"],
}


def invoke(monkeypatch, command, extra=()):
    seen = {}
    monkeypatch.setattr(sys, "argv", [pbi.__file__, command, *COMMAND_ARGS[command], *extra])
    monkeypatch.setattr(pbi, "progress_window_unavailable_reason", lambda: None)

    def execute(args):
        seen["args"] = args
        return {"ok": True, "no_new_breaks": True}

    def resolve(mode):
        seen["mode"] = mode
        return "off" if mode == "off" else "window"

    def window(command_name, func, **kwargs):
        seen["window"] = command_name
        return func()

    monkeypatch.setattr(pbi, "_execute_command", execute)
    monkeypatch.setattr(pbi, "resolve_progress_mode", resolve)
    monkeypatch.setattr(pbi, "run_with_progress_window", window)
    assert pbi.main() == 0
    return seen


@pytest.mark.parametrize(
    "command",
    ["init", "new", "context", "validate", "probe-values", "run-dax", "refresh", "diff-inventory"],
)
def test_lightweight_commands_default_off(monkeypatch, capsys, command):
    seen = invoke(monkeypatch, command)
    assert seen["args"].progress == "off"
    assert seen["mode"] == "off"
    assert "window" not in seen
    assert json.loads(capsys.readouterr().out)["ok"]


@pytest.mark.parametrize(
    "command",
    ["init", "new", "context", "validate", "probe-values", "run-dax", "refresh", "diff-inventory"],
)
@pytest.mark.parametrize("mode", ["auto", "on", "off"])
def test_lightweight_commands_accept_progress_override(monkeypatch, command, mode):
    seen = invoke(monkeypatch, command, ["--progress", mode])
    assert seen["args"].progress == mode
    assert ("window" in seen) == (mode != "off")


@pytest.mark.parametrize("command", ["refresh", "diff-inventory"])
@pytest.mark.parametrize("extra", [[], ["--progress", "auto"], ["--progress", "on"], ["--progress", "off"]])
def test_reporting_commands_never_open_child_window(monkeypatch, command, extra):
    seen = invoke(monkeypatch, command, ["--item", "REQ-001", *extra])
    assert seen["args"].item == "REQ-001"
    assert "mode" not in seen
    assert "window" not in seen


@pytest.mark.parametrize("extra", [[], ["--progress", "auto"], ["--progress", "off"]])
def test_refresh_status_suppresses_implicit_window(monkeypatch, extra):
    seen = invoke(monkeypatch, "refresh", ["--status", *extra])
    assert seen["args"].status is True
    assert "mode" not in seen
    assert "window" not in seen
