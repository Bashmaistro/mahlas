# CLAUDE.md

## What this is
**mahlas** is a local pseudonymization proxy between Claude Code (or any Anthropic Messages API client) and the API. Before anything leaves the machine, it replaces sensitive terms, secrets and PII with consistent pseudonyms. Responses, including streamed tool calls, are reversed so the user's tools operate on the real files.

**Read `docs/ARCHITECTURE.md` before writing code.** It is the source of truth. If you want to deviate from it, propose the change and update the doc first.

## Non-negotiable rules
1. **Invariants I1–I8** (ARCHITECTURE §4.10) are enforced by tests. Never weaken, skip or delete a test to make it pass. Fix the code.
2. **Fail-closed.** On any internal error, return an Anthropic-shaped error. Never forward untransformed content as a fallback.
3. **No LLM calls in the request path.** The hot path is deterministic only.
4. **Never modify `thinking` / `redacted_thinking` blocks**, in either direction.
5. **Never write secret values to disk or logs.** Types holding secrets must have a redacting `__repr__`.
6. **Never normalize or reformat text.** Only matched spans change, and newlines are never added or removed.
7. **No real company code in the repo.** Fixtures are synthetic repos under `tests/fixtures/repos/`, with canary terms.
8. Unit tests make no network calls. Upstream is mocked with `respx`, and LLM tests run only via `mahlas eval`.

## Working style
- Work one milestone at a time (ARCHITECTURE §14). Track status, decisions and open issues in `docs/PROGRESS.md`. Update it at the end of each work session.
- For core and stream code, write tests first: unit tests, then property tests (hypothesis), then stream re-chunking fuzz.
- Keep the core (`src/mahlas/core`) free of HTTP and protocol knowledge. Adapters only walk payloads.
- Type everything. Run `mypy --strict` on `core/` and `proxy/`.
- Add dependencies only when they are clearly needed, and note why in `PROGRESS.md`.
- Day-1 findings about Claude Code behavior go in `docs/claude-code-notes.md`.

## Testing mahlas with Claude Code
You are developing a proxy for Claude Code while running inside Claude Code. **Never point your own session at the proxy.** For end-to-end checks, the user runs a separate `mahlas claude` (or `ANTHROPIC_BASE_URL=... claude`) process on a synthetic fixture repo. Ask the user to run it and share the output or the recorded fixtures.

## Commands
```bash
uv sync
uv run pytest                      # all tests
uv run pytest tests/property -x    # invariants
uv run mypy src/mahlas/core src/mahlas/proxy
uv run mahlas serve --record         # M0 transparent proxy + recorder
uv run mahlas scan                   # discovery (M2+)
uv run mahlas claude                 # wrapper (M4)
```

## Current milestone
See `docs/PROGRESS.md`. Start at **M0** if it does not exist yet.
