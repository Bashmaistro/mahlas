"""Request walker, leak guard, response reverse, Edit exactness (ARCHITECTURE §5, §13)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from mahlas.core.transform import Transformer
from mahlas.proxy.anthropic.pipeline import INJECT_NOTE, AnthropicPipeline
from mahlas.proxy.errors import ProxyError
from tests.conftest import make_transformer

CANARY_STRINGS = [
    "Globex",
    "globex",
    "GLOBEX",
    "Kasırga",
    "Initech",
    "hunter2xyz",
    "ahmet@globex.com",
]

THINKING = {"type": "thinking", "thinking": "Globex is the client", "signature": "c2lnbmF0dXJl"}
REDACTED = {"type": "redacted_thinking", "data": "RW5jcnlwdGVkIEdsb2JleA=="}


def request() -> dict[str, Any]:
    return {
        "model": "claude-x",
        "max_tokens": 100,
        "metadata": {"user_id": "u-1"},
        "system": [
            {
                "type": "text",
                "text": "cwd: /home/dev/globex-loans",
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "tools": [
            {
                "name": "mcp__globex_jira__search",
                "description": "Search the Globex Jira",
                "input_schema": {
                    "type": "object",
                    "properties": {"query": {"type": "string", "description": "Globex JQL"}},
                    "required": ["query"],
                },
            }
        ],
        "messages": [
            {"role": "user", "content": "Fix GlobexLoanService; mail ahmet@globex.com"},
            {
                "role": "assistant",
                "content": [
                    THINKING,
                    REDACTED,
                    {"type": "text", "text": "Reading Kasırga config"},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "Read",
                        "input": {"file_path": "/home/dev/globex-loans/src/GlobexClient.cs"},
                    },
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_1",
                        "content": [
                            {
                                "type": "text",
                                "text": '1\tpassword = "hunter2xyz"\n2\tclass GlobexClient {}',
                            }
                        ],
                    },
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": "image/png", "data": "iVBOR"},
                    },
                    {
                        "type": "document",
                        "source": {
                            "type": "text",
                            "media_type": "text/plain",
                            "data": "Initech roadmap",
                        },
                    },
                ],
            },
        ],
    }


def prepare(t: Transformer, body: dict[str, Any], **kw: Any) -> tuple[Any, dict[str, Any]]:
    pipe = AnthropicPipeline(t, **kw)
    ctx = pipe.prepare("messages", json.dumps(body).encode())
    return ctx, json.loads(ctx.egress)


def test_egress_has_no_canaries_and_keeps_structure() -> None:
    t = make_transformer()
    _, out = prepare(t, request())
    blob = json.dumps(out, ensure_ascii=False)
    # Thinking blocks are passed through untouched, so check everything else.
    msgs = out["messages"]
    without_thinking = json.dumps(
        {**out, "messages": [msgs[0], {**msgs[1], "content": msgs[1]["content"][2:]}, msgs[2]]},
        ensure_ascii=False,
    )
    for c in CANARY_STRINGS:
        assert c not in without_thinking, c
    assert out["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert out["system"][-1]["text"] == INJECT_NOTE
    assert out["tools"][0]["input_schema"]["required"] == ["query"]
    assert "query" in out["tools"][0]["input_schema"]["properties"]
    assert out["metadata"] == {"user_id": "u-1"}
    assert out["messages"][1]["content"][3]["id"] == "toolu_1"
    assert "MAHLAS_SECRET_" in blob


def test_thinking_blocks_byte_identical() -> None:  # I5
    t = make_transformer()
    _, out = prepare(t, request())
    blocks = out["messages"][1]["content"]
    assert blocks[0] == THINKING and blocks[1] == REDACTED
    assert json.dumps(blocks[0]) == json.dumps(THINKING)


def test_media_policy_block() -> None:
    with pytest.raises(ProxyError) as e:
        prepare(make_transformer(), request(), media_policy="block")
    assert e.value.error_type == "invalid_request_error"


def test_leak_guard_blocks_sensitive_key_without_naming_it() -> None:
    body = request()
    body["messages"][1]["content"][3]["input"] = {"GlobexFlag": True}
    with pytest.raises(ProxyError) as e:
        prepare(make_transformer(), body)
    assert "leak guard" in e.value.message
    assert "globex" not in e.value.message.lower()


def test_not_json_is_rejected() -> None:
    with pytest.raises(ProxyError):
        AnthropicPipeline(make_transformer()).prepare("messages", b"not json")


def test_non_stream_response_reverse_json_escaping() -> None:
    t = make_transformer()
    # As it appears in a C# source file: the secret contains \" and \\.
    source_line = 'password = "pa\\"ss\\\\w0rd!"'
    secret = 'pa\\"ss\\\\w0rd!'
    assert secret in source_line
    ctx, egress = prepare(
        t, {"messages": [{"role": "user", "content": source_line + " GlobexClient"}]}
    )
    seen = egress["messages"][0]["content"]
    placeholder = seen.split('"')[1]
    alias_client = seen.split(" ")[-1]
    assert placeholder.startswith("MAHLAS_SECRET_") and secret not in seen
    resp = {
        "type": "message",
        "content": [
            THINKING,
            {"type": "text", "text": f"I updated {alias_client}."},
            {
                "type": "tool_use",
                "id": "toolu_2",
                "name": "Edit",
                "input": {
                    "old_string": f"class {alias_client}",
                    "new_string": f'pw = "{placeholder}"',
                },
            },
        ],
    }
    body = ctx.reverse_body(json.dumps(resp).encode(), 200)
    out = json.loads(body)  # still valid JSON although the secret has quotes and backslashes
    assert out["content"][0] == THINKING
    assert out["content"][1]["text"] == "I updated GlobexClient."
    assert out["content"][2]["input"]["old_string"] == "class GlobexClient"
    assert out["content"][2]["input"]["new_string"] == f'pw = "{secret}"'


def test_edit_old_string_matches_real_file_exactly() -> None:
    real = (
        "namespace Globex.Loans;\n"
        "// Owner: ahmet@globex.com, codename Kasırga\n"
        "public class GlobexLoanInterestCalculator {\n"
        '    const string Pwd = "hunter2xyz";\n'
        "    public decimal Rate() => 0.42m; // KASIRGA tuning\n"
        "}\n"
    )
    t = make_transformer()
    seen_by_claude = t.forward(real)
    lines = seen_by_claude.splitlines(keepends=True)
    # Claude picks old_string spans from what it saw (pseudonymized).
    for i in range(len(lines)):
        for j in range(i + 1, len(lines) + 1):
            old_alias = "".join(lines[i:j])
            old_real = t.reverse(old_alias)
            assert real.count(old_real) == 1
            assert old_real == "".join(real.splitlines(keepends=True)[i:j])


def test_secret_learned_in_a_later_block_is_replaced_in_earlier_ones() -> None:
    t = make_transformer()
    body = {
        "messages": [
            {
                "role": "user",
                "content": "the value Qz8hunter2xyz shows up here first, without context",
            },
            {"role": "user", "content": 'config: password = "Qz8hunter2xyz"'},
        ]
    }
    _, out = prepare(t, body)  # must not be blocked by the leak guard
    assert "Qz8hunter2xyz" not in json.dumps(out)


def test_tool_schema_property_named_type_does_not_crash_the_leak_guard() -> None:
    """Real Claude Code tools have `properties: {"type": {...}}`: a dict under the key `type`
    is not a content block and must still be scanned (found in the first real session)."""
    t = make_transformer()
    body = request()
    body["tools"].append(
        {
            "name": "Schema",
            "description": "Describes Globex",
            "input_schema": {
                "type": "object",
                "properties": {"type": {"type": "string", "description": "Kasırga kind"}},
            },
        }
    )
    _, out = prepare(t, body)
    blob = json.dumps(out["tools"], ensure_ascii=False)
    assert "Globex" not in blob and "Kasırga" not in blob
    assert out["tools"][-1]["input_schema"]["properties"]["type"]["type"] == "string"


BILLING = "x-anthropic-billing-header: cc_version=2.1.347.d65; cc_entrypoint=sdk-cli;"


def test_billing_header_block_is_left_alone_even_if_a_word_is_a_term() -> None:
    t = make_transformer()
    t.add_term("anthropic", "org")
    body = request()
    body["system"] = [{"type": "text", "text": BILLING}, {"type": "text", "text": "Anthropic"}]
    _, out = prepare(t, body)
    assert out["system"][0]["text"] == BILLING
    assert "anthropic" not in out["system"][1]["text"].lower()


@pytest.mark.parametrize(
    "text",
    [
        "x-anthropic-billing-header: note=Globex;",
        BILLING + " Globex",
        BILLING + "\nGlobex",
    ],
)
def test_billing_exemption_is_narrow(text: str) -> None:
    body = request()
    body["system"] = [{"type": "text", "text": text}]
    _, out = prepare(make_transformer(), body)
    assert "Globex" not in out["system"][0]["text"]
