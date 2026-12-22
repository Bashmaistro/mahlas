# Claude Code behaviour notes (ARCHITECTURE §15)

Answers come from a real Claude Code session run **by a human** on a synthetic repo, through
`mahlas serve --passthrough --record recordings/`. The developing Claude Code session must never be pointed
at the proxy (CLAUDE.md).

## How to collect

```bash
uv run mahlas serve --passthrough --record recordings/
# in another terminal, inside a synthetic repo:
ANTHROPIC_BASE_URL=http://127.0.0.1:8787 claude
```

Then share the files in `recordings/` (auth headers are already redacted).

## Questions

First measured 2026-12-15 with Claude Code 2.1.347 on Windows, driven headless (`claude -p`, entrypoint
`sdk-cli`) against the synthetic `globex-loans` fixture, subscription (claude.ai OAuth) login, a clean
environment, through `mahlas serve --record`. Interactive-only behaviour (UI rendering, `/resume`) is
not covered by this run.

| # | Question | Answer | Evidence |
|---|---|---|---|
| 1 | All model traffic (main, subagents, small/fast model, compaction) goes to `ANTHROPIC_BASE_URL`? | **Yes for what was exercised.** Main loop (14 tools), a subagent (10 tools), `/compact` (full history, tools list kept, "TEXT ONLY" summary prompt) and the session-title request (0 tools) all arrived at the proxy as `POST /v1/messages?beta=true`, all with `model` = the main model (no separate small/fast model seen). | 10+ recorded requests, all 200 |
| 2 | Which auth modes work through a custom base URL? | **Subscription OAuth works** (`authorization: Bearer`, `anthropic-beta: oauth-2025-04-20`), passthrough and pseudonymizing. API key and auth token not tested here (expected to work). | Real session, both modes |
| 3 | Other hosts contacted? | Not measured (no mitmproxy). Seen at the base URL: `HEAD /api/hello` (a reachability probe; mahlas blocks it as an unknown endpoint and Claude Code carries on). `mahlas claude` env var not verified. Still open: a network-level capture. | proxy log |
| 4 | Exact endpoints; `count_tokens`? | Only `POST /v1/messages?beta=true` (streaming) and the `HEAD /api/hello` probe. No `count_tokens` call seen. | recordings |
| 5 | `accept-encoding` / HTTP/2? | No `accept-encoding` header was sent in any request. | request headers |
| 6 | Contents of `metadata.user_id`? | A JSON string with `device_id` (64 hex), `account_uuid` and `session_id`. It passes through unchanged (metadata is not transformed); `session_id` is also sent as header `x-claude-code-session-id`. | request body |
| 7 | `tool_use` whose `input_json_delta` arrives as one delta? | Not observable headless. Real streams fragment tool JSON (5 to 82 `input_json_delta` events per request), and the incremental reverse handled them: edits landed byte-exact. The single-delta UI check needs an interactive session. | recordings |

## Findings that changed the code

- **`x-anthropic-billing-header` must not be altered.** The first system block is
  `x-anthropic-billing-header: cc_version=2.1.347.<hash>; cc_entrypoint=sdk-cli;`. Strict mode rewrote
  `anthropic` and `entrypoint` (`x-zulantone-billing-header: ... cc_purimabomo=...`) and upstream answered
  every request with `429 rate_limit_error`, message `Error`, `x-should-retry: true`, so Claude Code
  retried about 20 times per request. Fixed by marking the words safe. A sturdier fix (leave that block
  byte-exact) is proposed in PROGRESS.
- **Tool schemas with a property named `type`** crashed the leak guard (`unhashable dict`, fail-closed
  500 on every real request) and left that property's description unpseudonymized. Fixed with a
  regression test.
- **Real prompts are word-heavy.** 4.8% of the distinct words (116 of 2,434) in a real Claude Code
  request were rewritten in strict mode, mostly harmless developer words (`grep`, `markdown`,
  `codebase`, `worktree`). About 95 were added to the programming vocabulary.
- Messages can have `role: "system"` and `system` can be a list of blocks with
  `cache_control: {type, ttl}`. The walker handles both.
- The account's claude.ai connectors appear as `mcp__claude_ai_*` tool names and in tool descriptions;
  they are transformed like any tool definition.
- The system prompt contains the user's e-mail address and OS user name; both were pseudonymized and
  did not appear in any egress body.

## How to collect


```bash
uv run mahlas serve --passthrough --record recordings/
# in another terminal, inside a synthetic repo:
ANTHROPIC_BASE_URL=http://127.0.0.1:8787 claude
```

Then share the files in `recordings/` (auth headers are already redacted).

## The advisor tool (2026-12-22, from the API docs)

The benchmarks found an `advisor` call in every direct session and none through a custom base URL.
What the API docs establish:

- The advisor is a **server tool** (`advisor_20260301`, beta header `advisor-tool-2026-03-01`). The
  executor emits `server_tool_use` (`name: "advisor"`, empty input); the result comes back as an
  `advisor_tool_result` block, plaintext (`advisor_result`) or encrypted (`advisor_redacted_result`).
- Result blocks must be sent back **verbatim**. mahlas now passes them untouched both ways and keeps
  them out of the leak guard, like thinking blocks (I5, `tests/protocol/test_advisor_blocks.py`).
- Claude Code 2.1.328 contains the tool and its beta header, so the client decides when to offer it.
  Why it does not with a custom base URL is still unproven; the next real session should record the
  request `tools` and `anthropic-beta` with and without a base URL (`mahlas serve --passthrough --record`).

Also from the docs: models with preserved thinking run a **prefix check** (see PROGRESS, open
issues): any change to `system`, `tools` or an earlier message after a thinking block was produced
invalidates it, and on Opus 5.6 / Sonnet 5.6 / Fable 5.2 that is a 400 error.
