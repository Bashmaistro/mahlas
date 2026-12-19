"""The window's logic: command line, clean environment, reading claude's stream-json."""

from __future__ import annotations

import json

from mahlas.ui.session import Item, build_command, child_env, parse_line


def test_read_only_by_default_and_resume() -> None:
    cmd = build_command("claude", resume="abc")
    assert cmd[:2] == ["claude", "-p"]
    allowed = cmd[cmd.index("--allowedTools") + 1 : cmd.index("--disallowedTools")]
    assert allowed == ["Read", "Grep", "Glob"]
    assert {"Edit", "Write", "Bash"} <= set(cmd[cmd.index("--disallowedTools") + 1 :])
    assert cmd[-2:] == ["--resume", "abc"]


def test_edits_only_when_asked() -> None:
    cmd = build_command("claude", allow_edits=True)
    assert "acceptEdits" in cmd and "--allowedTools" not in cmd


def test_env_drops_enclosing_session_and_sets_url_only_for_a_proxy() -> None:
    base = {"PATH": "p", "CLAUDE_CODE_ENTRYPOINT": "x", "CLAUDECODE": "1", "ANTHROPIC_API_KEY": "k"}
    direct = child_env(base, None)
    assert direct == {"PATH": "p"}
    proxied = child_env(base, "http://127.0.0.1:1")
    assert proxied["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:1"
    assert "ANTHROPIC_API_KEY" not in proxied


def test_parse_events() -> None:
    init = json.dumps({"type": "system", "subtype": "init", "session_id": "s1"})
    assert parse_line(init) == [Item("init", session_id="s1")]
    msg = {"type": "assistant", "message": {"content": [
        {"type": "text", "text": "hi"},
        {"type": "tool_use", "name": "Read", "input": {"file_path": "a.py"}},
        {"type": "text", "text": "  "},
    ]}}  # fmt: skip
    assert parse_line(json.dumps(msg)) == [Item("text", "hi"), Item("tool", "Read(a.py)")]
    ok = parse_line(json.dumps({"type": "result", "subtype": "success", "result": "done",
                                "session_id": "s1", "total_cost_usd": 0.5}))  # fmt: skip
    assert ok == [Item("result", "done", "s1", 0.5)]
    bad = parse_line(json.dumps({"type": "result", "subtype": "success", "is_error": True,
                                 "result": "limit"}))  # fmt: skip
    assert bad[0].kind == "error" and bad[0].text == "limit"


def test_noise_is_ignored() -> None:
    for line in ("", "not json", "[1]", json.dumps({"type": "rate_limit_event"}),
                 json.dumps({"type": "user", "message": {"content": []}})):  # fmt: skip
        assert parse_line(line) == []


def test_inspect_strings_survive_a_schema_property_named_type() -> None:
    from mahlas.audit.inspect import strings

    node = {"properties": {"type": {"type": "string", "description": "kind"}},
            "t": {"type": "thinking", "thinking": "hidden"}}  # fmt: skip
    assert [s for _, s in strings(node)] == ["string", "kind"]


def test_no_shell_in_a_shadow_workspace() -> None:
    cmd = build_command("claude", allow_edits=True, shell=False)
    assert cmd[cmd.index("--disallowedTools") + 1 :] == ["Bash", "PowerShell"]
    assert "--disallowedTools" not in build_command("claude", allow_edits=True)
