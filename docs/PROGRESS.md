# Progress

## Status

| Milestone | Status |
|---|---|
| M0 Transparent proxy and recorder | Code done. Day-1 answers (§15) still need a human run, see `claude-code-notes.md`. |
| M1 Core engine with manual policy | Code done, invariants pass. Needs a real Claude Code session on the canary repo (see below). |
| M2 Discovery | not started |
| M3 Local LLM | not started |
| M4 UX and trust | not started (`mahlas init` exists early) |
| M5 Expansion | not started |

### M1 exit criteria

- [x] I1–I8 covered by tests (`tests/property`, `tests/stream`, `tests/protocol`, `tests/unit/test_vault.py`).
- [x] Canary repo session through the proxy app (mocked upstream) shows zero leaks and exact edits (`tests/e2e`).
- [ ] A real Claude Code session on `tests/fixtures/repos/globex-loans` through `mahlas serve` (run by a human:
      the developing session must never point at the proxy).

## How to try it (human run)

```bash
cp -r tests/fixtures/repos/globex-loans /tmp/globex-loans && cd /tmp/globex-loans
uv run --project <path-to-mahlas> mahlas serve --record recordings/
# second terminal, same directory:
ANTHROPIC_BASE_URL=http://127.0.0.1:8787 claude
```

Then check `.mahlas/audit/*.jsonl` and the recordings (`egress_body` is what left the machine).

## Decisions

- **Name:** the working name `veil` became `mahlas` (repo name). Package `mahlas`, CLI `mahlas`,
  state dir `.mahlas/`, secret placeholder `MAHLAS_SECRET_<hex>`.
- **Public repo hygiene:** design examples and fixtures use fictional names (`Globex`, `Initech`,
  `Contoso`, `Kasırga`). Token-shaped test values are built at runtime.
- **License:** MIT. **Python:** 3.12 with `uv`.
- **Dependencies (why):** starlette + uvicorn (proxy), httpx[http2] (upstream), pyahocorasick
  (automata), pydantic (config, terms.yaml), typer (CLI), pyyaml (terms.yaml). Dev: pytest,
  pytest-asyncio, hypothesis, respx, mypy, ruff.
- **Alias construction (refines §4.5):** first letter from `gjkpvz`, which never appears again in
  any alias (nor in placeholders). With prefix-freedom this makes the alias set substring- and
  overlap-free by construction, so reverse matching and stream holdback cannot misfire across
  neighbouring aliases. Alias length ≥ term length, which makes casing transfer injective.
- **Casing (§4.6):** `fold()` maps `I ı İ i` to `i` and is length-preserving. Output casing uses
  Turkish-aware per-character case pairs. When two surfaces collide on casing (`Initech` /
  `İnitech`) the term gets a second alias variant. Unseen alias casings reversed by derivation are
  recorded as surface pairs so forward maps them back identically.
- **Structured PII (refines §4.7):** a PII original, once known, is replaced anywhere (like
  secrets), and the leak guard flags it anywhere. Fakes are prefix/substring-free among themselves,
  so reverse needs no context checks. Fake emails are `user<hex>@example.com` (leading
  punctuation of the local part is kept), not alias-based.
- **Multi-pass forward:** a replacement changes its neighbours, which can turn an adjacent
  boundary-mode term into a real sub-word (`…qışıl` after a placeholder). Kept segments are
  re-scanned until stable. Found by hypothesis.
- **Leak guard (§6):** runs on every decoded string value *and key* of the final payload (plus
  numbers as text), except thinking blocks. Keys are never rewritten, so a sensitive key blocks the
  request. The error names a keyed hash id (`term-1a2b3c4d`), never the term.
- **Vault writes:** the journal is flushed synchronously after each request, off the transform
  path. A writer task comes with the M2 perf work.
- **Layout:** request and response walkers share `proxy/anthropic/walk.py`.

## Known limits (documented, tested as such)

- I3 does not hold when model text glues an alias to text that, once reversed, forms a *different*
  sensitive term across the join, or for terms that needed a second casing variant.
- Terms nested in other terms (`globex` inside `globexbank`): a model-written `VelmoraBank`
  reverses to `GlobexBank` correctly, but forwards again as the alias of `globexbank`.
- No block memo cache yet: every request re-transforms the whole history (M2).
- Strict unknown-term pass is M2: in M1 only `terms.yaml` terms, secrets and PII are replaced.

## Open issues

- Day-1 questions (ARCHITECTURE §15), especially whether subscription (OAuth) auth works through a
  custom base URL, and which other hosts Claude Code contacts.
- `tools[].name` can grow past the 64-character limit when an alias is longer than the original.
