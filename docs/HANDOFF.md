# Handoff: what is left (2026-12-15)

Code for milestones M0–M5 is done; see [PROGRESS.md](PROGRESS.md) for details and decisions.
Everything below needs a **real** environment: a real Claude Code or Codex session, or a machine
with a local model. Rules from [CLAUDE.md](../CLAUDE.md) still apply.

## 1. Real Claude Code session (headless run done 2026-12-16; interactive part open)

Done: edit, Bash, subagent, `/compact` through the proxy, zero leaks, answers in
[claude-code-notes.md](claude-code-notes.md). Still open: question 3 (other hosts, needs a network
capture) and 7 (UI), `/resume`, API-key auth. The text below is the original recipe.

The developing agent must **never** point its own session at the proxy. A human runs a separate
Claude Code process on the synthetic fixture:

```bash
cp -r tests/fixtures/repos/globex-loans /tmp/globex-loans && cd /tmp/globex-loans
uv run --project <path-to-mahlas> mahlas doctor --canary
uv run --project <path-to-mahlas> mahlas claude          # ask it to edit a file, run a command
uv run --project <path-to-mahlas> mahlas inspect last --diff
```

To answer the day-1 questions, also record raw traffic once:

```bash
uv run --project <path-to-mahlas> mahlas serve --record recordings/
ANTHROPIC_BASE_URL=http://127.0.0.1:8787 claude          # second terminal, same directory
```

Then fill in [claude-code-notes.md](claude-code-notes.md). Most important: does all model traffic
(subagents, compaction, the small/fast model) go through the base URL, which auth modes work
(API key, auth token, subscription), and what still goes to other hosts.

## 2. Local model evals (M3 exit criterion): 1 of 2 done

`mimo-v2.6:9b-q4_K_M` is in `model-results.md`. One more model is needed (note: send `think: false`,
already done in the Ollama backend).

On a machine with Ollama (or a LAN box; private addresses are allowed by the locality guard):

```bash
ollama pull qwen2.5:7b-instruct && ollama pull llama3.1:8b-instruct
uv run mahlas eval --backend ollama --model qwen2.5:7b-instruct --base-url http://127.0.0.1:11434 --write
uv run mahlas eval --backend ollama --model llama3.1:8b-instruct --base-url http://127.0.0.1:11434 --write
```

Commit `docs/model-results.md`. The rules-only baseline row is already there (12 leaks; an oracle
model leaves 2). If a model fails many batches or scores low, look at `src/mahlas/llm/prompts/`
before changing thresholds. Never weaken a test to make it pass.

## 3. Real Codex / OpenAI-compatible session

Only mocked so far. With an OpenAI API key, Codex through a custom provider (see README
"Other clients"), on the synthetic fixture. Verify the `~/.codex/config.toml` keys against
Codex's own docs, and check that Codex does not call Responses endpoints that mahlas blocks
(e.g. `/v1/responses/compact`).

## 4. Decisions for the owner

- `media_policy` default is `warn` (images and PDFs go out unchanged). Switch to `block`?
- Publish to PyPI as `mahlas`?
- Single binary: still deferred.
