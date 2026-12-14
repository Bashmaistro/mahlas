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

| # | Question | Answer | Evidence |
|---|---|---|---|
| 1 | All model traffic (main, subagents, small/fast model, compaction) goes to `ANTHROPIC_BASE_URL`? | open | |
| 2 | Which auth modes work through a custom base URL (API key, auth token, subscription OAuth)? | open | |
| 3 | Other hosts contacted; do any carry code or prompt content? Which env vars disable them? | open. `mahlas claude` sets `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`; confirm with mitmproxy what still goes out. | |
| 4 | Exact endpoints hit; is `count_tokens` used? | Partly known: Claude Code calls `/v1/messages?beta=true`, so the proxy forwards query strings. | |
| 5 | `accept-encoding: gzip` / HTTP/2 to the base URL? | open. The proxy drops `accept-encoding` upstream-side and serves uncompressed either way. | |
| 6 | Contents of `metadata.user_id`? | open | |
| 7 | Rendering of a `tool_use` whose `input_json_delta` arrives as one delta? | open | |
