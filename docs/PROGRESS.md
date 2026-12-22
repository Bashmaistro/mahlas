# Progress

## Status

Next steps for a new machine or agent: [HANDOFF.md](HANDOFF.md).

| Milestone | Status |
|---|---|
| M0 Transparent proxy and recorder | Code done. Day-1 answers (§15) still need a human run, see `claude-code-notes.md`. |
| M1 Core engine with manual policy | Code done, invariants pass. Needs a real Claude Code session on the canary repo (see below). |
| M2 Discovery | Done: `mahlas scan`, strict unknown-term pass, `mahlas review`, incremental scan, memo cache. |
| M3 Local LLM | Code done (backends, T1/T2, scan `--llm`, runtime worker, `mahlas eval`). Model evals pending: no local model on the dev machine. |
| M4 UX and trust | Done: `mahlas claude`, `inspect`, `doctor --canary`, inject note, media policy, packaging (`uvx --from git+…`), threat model. |
| M5 Expansion | Done: incremental tool JSON, OpenAI Chat Completions and Responses adapters, Batches API, dashboard. Deferred: single binary. |

### M1 exit criteria

- [x] I1–I8 covered by tests (`tests/property`, `tests/stream`, `tests/protocol`, `tests/unit/test_vault.py`).
- [x] Canary repo session through the proxy app (mocked upstream) shows zero leaks and exact edits (`tests/e2e`).
- [x] A real Claude Code session on `tests/fixtures/repos/globex-loans` through `mahlas serve` (2026-12-15,
      headless `claude -p` in a separate clean process, subscription login; the developing session itself was
      never pointed at the proxy). Edit, Bash, subagent and `/compact` worked, zero leaks. An interactive
      run is still worth doing (UI, `/resume`). Details: [claude-code-notes.md](claude-code-notes.md).

### M2 exit criteria

Measured on a copy of this project's own `site-packages` (2,994 files, 39 MB, no LLM):

- [x] Scan in under a minute: **25 s** cold, unchanged files skipped by content hash.
- [x] False-positive rate: in strict mode **92.6% of word occurrences stay readable** (7.4%
      pseudonymized), most of the rest being library jargon (`mypy`, `pygments`) that a real project
      gets as SAFE from its manifests. Measured with `wordfreq` EN Zipf 2.5.
- [x] Hot path: a 1 MB Claude Code-like history takes 1.7 s on the first request of a session and
      **11 ms** once cached; reversing 200 KB takes 32 ms.

### M3 exit criteria

- [x] Backends `openai_compat`, `ollama`, `null`, with a locality guard; tested against mocked servers.
- [x] T1/T2 prompts, async worker, `mahlas eval` with a labeled set (113 terms, EN/TR).
- [x] Rules-only baseline in `docs/model-results.md`: effective recall 72.7%, **12 leaks**, all
      dictionary words, place names or surnames used as names. 10 of them are rare words the
      model reviews upgrade-only; an oracle model leaves 2 (`Ege`, `Ersoy`: too common, Zipf ≥ 4).
- [ ] **At least 2 local models evaluated.** 1 of 2 done: `mimo-v2.6:9b-q4_K_M` (2026-12-16, recall 95.5%,
      readable 100%, 2 leaks = the oracle limit). A second model is still needed (suggested
      `qwen2.5:7b-instruct`, 4.7 GB). Original note: no local model on the first dev machine (2026-12-14). On a machine with Ollama (or a LAN box; private addresses are allowed):

      ```bash
      ollama pull qwen2.5:7b-instruct && ollama pull llama3.1:8b-instruct
      uv run mahlas eval --backend ollama --model qwen2.5:7b-instruct --base-url http://127.0.0.1:11434 --write
      uv run mahlas eval --backend ollama --model llama3.1:8b-instruct --base-url http://127.0.0.1:11434 --write
      ```

      then commit `docs/model-results.md`.

### M4

- [x] `mahlas claude [args]`: project root, staleness check with an offer to scan, proxy on a free
      loopback port, `ANTHROPIC_BASE_URL` + `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, argument
      passthrough, signals, exit code. Tested with a fake `claude`; a real session is still a human run.
- [x] `mahlas inspect last|list|<id> [--diff]` over a ring of the last 20 egress payloads.
- [x] `mahlas doctor [--canary]`: config, committed-vault, freshness, local model, `claude` checks;
      canary self-test with no network. Proven to FAIL on a deliberately broken engine.
- [x] `inject_note`, `media_policy` (since M1).
- [x] Packaging: wheel carries vocab and prompts; `uvx --from git+https://github.com/Bashmaistro/mahlas`
      and `uvx --from <wheel>` both run `doctor --canary` cleanly. Not on PyPI (publishing is the owner's call).
- [x] [THREAT_MODEL.md](THREAT_MODEL.md) and README "What it does NOT protect".
- Deferred: Textual TUI for `review` (the prompt loop works), localhost web dashboard (M5).

### M5

- [x] Incremental tool-JSON reverse (property test: any fragmentation = whole-document reverse).
- [x] OpenAI-compatible Chat Completions adapter, upstream `proxy.openai_upstream`. Clients: Aider
      (`OPENAI_API_BASE`), Continue (`apiBase`), Codex CLI with a custom provider and
      `wire_api = "chat"`; `serve` prints `OPENAI_BASE_URL`. Tested against mocked upstreams only.
- [x] Message Batches API: create (pseudonymized), results (reversed), list/retrieve/cancel/delete.
- [x] Local dashboard at `/_mahlas/` (token, loopback Host, CSP).
- [x] OpenAI Responses API (`/v1/responses`, Codex's default wire API): items, event stream with
      sequence renumbering, retrieve/input_items, cancel/delete. Tested against mocked upstreams only;
      a real Codex session is a human run. Other Responses endpoints (e.g. `compact`) are blocked.
- [ ] **Deferred:** single binary. The wheel works with `uvx`; PyInstaller/Nuitka would have to bundle
      wordfreq's data (≈58 MB) and is worth it only if someone needs it.

## How to try it (human run)

```bash
cp -r tests/fixtures/repos/globex-loans /tmp/globex-loans && cd /tmp/globex-loans
uv run --project <path-to-mahlas> mahlas claude
# or, to also record raw traffic (synthetic repos only):
uv run --project <path-to-mahlas> mahlas serve --record recordings/
ANTHROPIC_BASE_URL=http://127.0.0.1:8787 claude     # second terminal
```

Then check `.mahlas/audit/*.jsonl` and the recordings (`egress_body` is what left the machine).

## Decisions

- **Name:** the working name `veil` became `mahlas` (repo name). Package `mahlas`, CLI `mahlas`,
  state dir `.mahlas/`, secret placeholder `MAHLAS_SECRET_<hex>`.
- **Public repo hygiene:** design examples and fixtures use fictional names (`Globex`, `Initech`,
  `Contoso`, `Kasırga`). Token-shaped test values are built at runtime.
- **License:** MIT. **Python:** 3.12 with `uv`.
- **Dependencies (why):** starlette + uvicorn (proxy), httpx[http2] (upstream), pyahocorasick
  (automata), pydantic (config, terms.yaml), typer (CLI), pyyaml (terms.yaml), wordfreq (EN/TR
  vocabulary for discovery and the strict pass). Dev: pytest,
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
- **M2 vocabulary:** `wordfreq` (EN Zipf ≥ 2.5, TR ≥ 3.5) as a runtime dependency, so its CC-BY-SA
  data is not redistributed. Turkish brand names such as `akbank` sit at TR Zipf ≈ 3.4, below the
  cutoff; repo signals (own namespaces, manifests, remotes) catch the client's own names regardless.
  Names gazetteer (TR/EN first names and surnames, hand-written) beats the vocabulary; programming
  keywords beat the names (`elif`). The Python stdlib list is generated by `scripts/gen_stdlib_vocab.py`.
- **M2 strict mode:** unknown sub-words get boundary-mode aliases and are sticky for the session.
  They are matched by the sub-word pass, not the term automaton, and are not leak-guard terms.
  Model-written words are learned SAFE for the session. Leftover placeholders and long letter+digit
  runs (hashes) are left alone.
- **M2 deferrals:** `mahlas review` is a prompt loop, not a Textual TUI (M4). tree-sitter was
  moved to M3 and is now deferred again: the model gets whole source lines as context.
- **M3 model routing:** rare SAFE words go to the model **upgrade-only**; UNKNOWN terms both ways.
  Verdicts are cached per `backend:model`. Runtime SAFE verdicts wait for the next session (D8).
  Contexts sent to the local model are secret-masked lines (scan) or ±100-character windows
  (runtime); nothing is persisted beyond the verdict.
- **M3 locality guard:** every address the model host resolves to must be loopback, private or
  link-local, unless `allow_remote` / `--allow-remote-llm`.

## Known limits (documented, tested as such)

- I3 does not hold when model text glues an alias to text that, once reversed, forms a *different*
  sensitive term across the join, or for terms that needed a second casing variant.
- Terms nested in other terms (`globex` inside `globexbank`): a model-written `VelmoraBank`
  reverses to `GlobexBank` correctly, but forwards again as the alias of `globexbank`.
- Learned SAFE words and unknown-term decisions live in memory: a new session may classify a word
  differently (allowed by D8), which changes history bytes and costs one prompt-cache miss.
- Person names that are also ordinary words (`deniz`, `mark`, `kaya`, …) are treated as words.
  Add such names to `terms.yaml` when they matter.
- Git author surnames that are vocabulary words are not auto-flagged.

## Open issues

- **v0.1.0 released (2026-12-22, pre-release):** tag `v0.1.0` on `7f72c46`, with
  `Mahlas-0.1.0-macos-arm64.zip` (built from a clean export of the tag in a neutral folder; the
  bundle and its embedded archive were scanned and hold no user name or home path). Apple Silicon,
  macOS 15+ only (Homebrew's Python libraries need 15.0); not notarized, so Gatekeeper rejects it
  until "Open Anyway". Changes after `596e29c` were not re-tested on Windows.
- **Testing by other people (from 2026-12-22):** guide `docs/TESTING.md`, issue forms (bug,
  feedback) and `SECURITY.md` for private leak reports. GitHub private vulnerability reporting is
  on (2026-12-22); the repository stays public.

- **Prefix checks on thinking blocks (found 2026-12-22 in the API docs).** Models with preserved
  thinking fingerprint `system`, `tools` and every earlier message in each thinking block's
  signature; if a later request sends that prefix differently, Opus 5.6, Sonnet 5.6 and Fable 5.2
  answer 400 ("bound to a different conversation"). The API compares parsed JSON, so formatting
  does not matter, but every pseudonymized byte does. mahlas therefore has to send history
  identically on every turn and across restarts (I3/I4 plus persistence):
  - Fixed: words Claude wrote and mahlas learned as SAFE were lost on restart, so `claude --resume`
    through a new `mahlas claude` changed the history (`Frobnicator` became a pseudonym). They are now
    kept in the vault (`tests/unit/test_restart_stability.py`).
  - Still open: the known I3 limits below (nested terms, Turkish casing variants, alias glued to
    another word), and a policy change between sessions (a term added to `terms.yaml`, a new scan).
    Proposal: a persistent forward memo keyed by `sha256(original text)` → pseudonymized text (no
    originals or secret values stored; the leak guard still checks the output, so a newly sensitive
    term blocks instead of leaking). Not implemented: it changes D8 and the cache design.
- **I2 edge case (found 2026-12-22 by a 2,000-example run): fixed the same day.** In
  `token: sk-ant-qqq…q-çce` the secret rule took the trailing `-`, so the word after it was glued to
  the placeholder (`MAHLAS_SECRET_1ED5BFvumetu`) and, `F→v` being no sub-word boundary, was not
  reversed; the mirror case (an all-upper name right before a placeholder) failed the same way.
  Reverse now treats the edges of exact placeholders and fakes as boundaries, and the stream reverser
  keeps a key-long left context and holds a pseudonym while a key after it is unfinished
  (`tests/unit/test_glued_replacements.py`; invariants pass at 10,000 examples). Side effect, by
  design: model-written text that glues a pseudonym directly to a placeholder now reverses too.

- `media_policy` defaults to `warn` (architecture default): images and PDFs go out unchanged.
  Consider `block` as the default before a public release.
- `mahlas claude` uses `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`; its exact effect is a day-1 question.
- Codex CLI signed in with a ChatGPT account talks to a different backend, not `api.openai.com`;
  only API-key mode through a custom provider goes through mahlas.

- A model run over a large repo is a big one-time job: on the site-packages corpus, `mahlas scan`
  finds about 64k UNKNOWN terms and 11k rare words, so about 1,500 batches at batch size 50.
  Verdicts are cached, so it happens once per project and model.

- Day-1 questions (ARCHITECTURE §15), especially whether subscription (OAuth) auth works through a
  custom base URL, and which other hosts Claude Code contacts.
- `tools[].name` can grow past the 64-character limit when an alias is longer than the original.

## Session log

### 2026-12-22 (macOS 15.7, Apple M2; the original dev Mac)

- **`Mahlas.app` for macOS** (`packaging/macos/build_app.sh [--install]`, PyInstaller at build time
  only, 109 MB, ad-hoc signed): opens from the Dock as "Mahlas" with its own icon
  (`packaging/macos/make_icon.py`), finds `claude` without a terminal PATH, remembers the project.
  Installed and tried on this Mac: the window draws, Settings shows `~/.local/bin/claude`.
- **Fixed the same day: the first app build opened the home folder** when no project was saved, so
  the file area walked the whole home folder and macOS asked for access to every protected folder
  (Desktop, Documents, Photos, other apps' data). Now the app asks for the folder on first start, and
  the home folder or anything above it is refused everywhere (`too_broad`).
- **Fixed: the window was empty on macOS.** Its CSP (`script-src 'self'`) blocked pywebview's
  `evaluate_js`, which wraps scripts in `eval()`; WebKit enforces the page CSP there (WebView2 on
  Windows did not), so no Python call ever returned. `'unsafe-eval'` is now allowed, nothing else
  changed (`tests/unit/test_ui_csp.py`). This also affected `mahlas ui` run from a terminal on macOS.

- Pulled 36 commits from the Windows machine. On macOS: 432 tests, ruff, `mypy --strict` green.
- Clean install from GitHub on macOS with an empty uv cache: 6 s; `doctor --canary` passes from it.
- `mahlas ui` opens on macOS (pywebview + WebKit; a window installed with `[qt]` was also running).
  The window was only looked at, no task run through it.
- Advisor tool: result blocks now round-trip verbatim (see claude-code-notes.md).
- Prefix checks: restart drift of learned SAFE words fixed; remaining sources listed above.

### 2026-12-15 (Windows dev machine)

- Baseline on Windows: 226/227 passed, mypy had 1 error. Both were Windows portability bugs, fixed:
  `signal.SIGHUP` does not exist on Windows (real crash in `mahlas claude`; now guarded), and the
  wrapper e2e test wrote non-UTF-8 files and used a shebang fake `claude` (now UTF-8 and a `.cmd`
  launcher on Windows). 227 tests, ruff and `mypy --strict` are green.
- Environment: no Ollama, LM Studio, Claude Code or Codex installed. GPU 12 GB VRAM, about 15 GB RAM,
  E: has 320 GB free, C: only about 11 GB (so models must live on E:, `OLLAMA_MODELS`).
- Codex docs check (from Codex's own config reference, via a summarising fetch, so re-verify against
  a real install): `[model_providers.<id>]` keys `name`, `base_url`, `env_key`, `wire_api`,
  `http_headers`, `query_params` exist. Only `wire_api = "responses"` is documented, `"chat"` is not,
  so the Chat Completions route for Codex may no longer work. `/responses/compact` is not documented.
  The user-level `~/.codex/config.toml` is required: project `.codex/config.toml` cannot set providers.

- Real Claude Code 2.1.347 session (headless, separate clean process, fixture repo): found and fixed
  (a) `type`-named schema property crashing the leak guard and leaving descriptions raw, (b) strict mode
  rewriting `x-anthropic-billing-header` so upstream returned 429, (c) boilerplate words rewritten
  (4.8% of distinct words). 241 tests pass. Answers to day-1 questions 1, 2, 4, 5, 6 are in
  [claude-code-notes.md](claude-code-notes.md); 3 (other hosts) and 7 (UI) remain open.
- **Proposal (not implemented):** leave the first `system` block that starts with
  `x-anthropic-billing-header:` byte-exact, regardless of vocabulary or user terms. Today it only works
  because `anthropic` and `entrypoint` are in the vocabulary, and a user who lists "anthropic" in
  `terms.yaml` would break every request. Needs a decision since it touches the transform rules
  (ARCHITECTURE §5.3).
- Open: with `media_policy`, the real session sent no images; the `block` recommendation below stands.

### 2026-12-16 (same Windows machine)

- Ollama 0.40.22 installed on `E:\ollama` (models in `E:\ollama\models`; C: has about 11 GB free, so set
  `OLLAMA_MODELS` before starting the server). Model: `mimo-v2.6:9b-q4_K_M`, 6.6 GB, a **thinking** model.
- Fixed with tests: Ollama requests now send `think: false` (reasoning ate `num_predict` and truncated
  the JSON, every batch failed); the T2 free-text token budget went from 80 to 250 per text (a real model
  lists many entities and the cut JSON could not be repaired, deterministic so retries did not help);
  landline and spaced international phone numbers (`+90 212 555 01 88`) are now detected (one went out
  unchanged in a real run). 255 tests.
- Eval with the fixes: recall 95.5%, readable 100%, precision 100%, 0 failed batches, 2 leaks (`Ege`,
  `Ersoy`). Row in [model-results.md](model-results.md). The first, broken row (thinking on) was replaced.
- Claude on raw code vs through mahlas, 31-fact checklist, identical results, nothing sensitive in the
  egress: [comparison-claude-direct-vs-mahlas.md](comparison-claude-direct-vs-mahlas.md).
- Mid-session finding to remember: a model's `think` default differs per model; non-thinking models are
  expected to ignore `think: false`, but this was only run against one model.

### Recommendations for the owner (decisions are yours)

- **`media_policy`: switch the default to `block`.** The tool's promise is "nothing sensitive leaves"; a
  screenshot of an IDE or a PDF can hold names that no text rule sees, and `warn` lets it through
  silently. Cost: a pasted image gets a clear error until the user opts in with `media_policy = "warn"`.
  Real sessions here sent no images, so nothing observed argues against it.
- **PyPI:** the name `mahlas` is free (404 on 2026-12-16). Publish after: a second model eval, an
  interactive Claude Code session (day-1 questions 3 and 7), and the billing-header decision above. The
  wheel already runs with `uvx`.

### 2026-12-17: first agent benchmarks (preliminary)

- `benchmarks/polyglot.py` (34 Python exercises, one attempt, sonnet): direct 31 solved, mahlas 27.
  **Not yet attributable to mahlas**: single run, the repeats hit the usage limit, and the arms also
  differ in client setup (custom base URL, nonessential traffic off; mahlas wrote 46k output tokens
  against 67k). Next: add a passthrough-proxy arm and repeat at least 3 times.
- `benchmarks/own.py`: direct 10/10 three times, mahlas 10/10 twice (third run invalid: usage limit).
  43 of 45 sensitive occurrences hidden.
- **Open leak:** a brand written with a space ("Pied Piper") goes out when the known term is the joined
  form (`piedpiper`). Fix first, test-first.
- Deck: `reports/mahlas-benchmark.pptx`. The judge comparison is not done.

### 2026-12-17: leak fixed, three-arm benchmark

- Fixed: a term now matches however its words are joined; the billing header block is untouched
  (ARCHITECTURE §4.4, §5.3). 285 tests.
- Three arms (direct / `serve --passthrough` with the same client env / mahlas with `scan --llm`), 3
  repeats on the 9 exercises that failed in any arm of the first run: solved 21 / 9 / 10 of 27, tests
  passed 608/626, 558/606, 560/606. **The drop comes from the client setup, not from
  pseudonymization.** Own refactor task: 10/10 in all 9 runs; 45/45 sensitive occurrences hidden and
  0 in the real sessions' egress.
- Blind comparison: `reports/judge.md`. Deck: `reports/mahlas-benchmark.pptx`.
- **Open:** why does a custom base URL with `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` solve fewer of
  these (about 30% less output)? Try passthrough without that variable; if it is the cause, decide
  whether `mahlas claude` should keep setting it (privacy against quality).

### 2026-12-18: why the client setup scores lower (2x2)

Same 9 exercises x 3 repeats (27 sessions per cell), sonnet. Solved / tests passed:

| | variable off | variable on (`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`) |
|---|---|---|
| no proxy | 21 / 608 of 626 | 14 / 569 of 606 |
| passthrough proxy | 11 / 559 of 606 | 9 / 558 of 606 |

mahlas: 10 / 560 of 606. Pseudonymization costs about one session over passthrough (noise level).
Either factor alone lowers the score. In the plain direct sessions Claude Code called an `advisor`
tool (Opus) in 27/27 sessions; it is absent in both new arms (0 sessions) and in the proxy runs, so
the missing advisor is the leading, **unproven** explanation (the plain arm's token counts cannot
be compared, model usage was not recorded for it). Open: confirm via the request `tools`/`beta`
list, and decide whether `mahlas claude` can keep the advisor path while a custom base URL is set.

### 2026-12-18: `mahlas ui` (desktop window)

- `mahlas ui [PROJECT]` opened a tkinter window (replaced on 2026-12-21, see below). Each
  message runs a separate `claude -p` child (never the session you work in) in one of three modes:
  plain Claude, passthrough proxy, mahlas. The right panel lists what mahlas changed in the requests
  of the last message (`audit.inspect`). Read-only tools by default; a checkbox allows edits.
- Fixed on the way: `mahlas inspect` crashed on a schema property named `type` (same bug as the leak
  guard had); test added.
- Seen in use: with a rules-only scan generic words (LLM, GPT, KPI, toml) are pseudonymized, the
  over-hiding item from the improvement list is still open.

### 2026-12-18: shadow workspace (ARCHITECTURE §10.5)

- `mahlas.shadow`: a local model picks the files a task needs (`select.py`, before the request
  path, fails closed), `build_shadow` writes a pseudonymized copy (paths and contents, same
  Transformer as the proxy) to a neutral folder, `plan_changes`/`apply_changes` turn the edits into
  line hunks, reverse only the changed lines and write them to the real files after the user
  approves. Conflicts (real file changed meanwhile, secret placeholder that cannot be restored) are
  skipped. No git involved. `mahlas ui`: "Gölge alan" checkbox (on by default in mahlas mode).
- Proxy: in a shadow run tool calls are not reversed (`pipeline.reverse_tools = False`), because the
  files on disk already carry the aliases; text is still reversed for the reader.
- Found by running it: (1) a 16-digit folder name looked like a card number and the leak guard
  correctly blocked the request, so ids are 12 digits and the folder path is checked to survive the
  transform; (2) a rules-only first scan let "Nucleus" and "Pied Piper" through, so the window's first
  scan now also asks the local model. After both fixes a real run (model picks `pricing.py`, Claude
  edits the shadow, the change lands in the real file) sent 0 real names in 4 requests.
- Limits: commands run in the shadow see aliased names (Bash is off in the window); files Claude
  would need but the model did not pick are not available (re-run with a clearer task); one shadow
  per message, no `--resume`. 304 tests.

### 2026-12-18: one shadow per conversation, brief written by the local model

- `Shadow.add_files/refresh/rebase`: later messages add the files the model now picks, untouched files
  follow the real file if the user changed it, and after apply the baseline moves so the next plan
  holds only new edits. `shadow/brief.py`: the local model writes the task for Claude from the
  conversation (Claude stays stateless, no `--resume`), sent automatically and shown in the chat.
  Fidelity guard: every number, quoted text, file name and identifier of the user's message must be in
  the brief, else the user's words are sent with the brief as a context note. First message and model
  failure send the user's own words. 20 tests in `tests/unit/test_shadow.py`.
- Real two-message run (local mimo 9B + Claude): message 2 ("now wire the same discount into
  nucleus_total") became an explicit task, Claude found the function added in message 1 in the
  rebased shadow, 0 real names in the sent requests. Claude asked a clarifying question instead of
  guessing (the task was ambiguous): fine, the next message answers it.
- Not measured: whether the brief helps or hurts quality (needs the same tasks with it on and off).

## First run on a real project (2026-12-19)

A private monorepo (687 tracked files, about 55k lines of text), one medium task over 10 files, the same
prompt with and without mahlas. One run per arm, so this is a case, not a benchmark.

- Scan: inlined base64 made it quadratic, lock files added about 10k junk terms, and Ollama's 4096
  context rejected most batches. All fixed. The full scan with the 9B model takes about 33 minutes.
- Selection from an index of all files changed from 8/8 to 0/8 files when only a few characters of
  the task changed. Now: the model names searches, the project is searched, the model answers yes/no
  per hit. One-shot recall is still poor, so Claude can ask for missing files (`needs.py`).
- Result: 22/24 hidden checks with mahlas, 24/24 without. The missing part is one locale file.

Then (same day), to reduce what Claude learns: partial files, hidden comments, compound names,
background sentences left out, a never-list, and a window to confirm guessed names. Repeating the
task found these faults, all fixed with tests (`test_run_findings.py`):
- A vague request for files pulled in a status document that describes the whole product. Documents
  are now picked only by name, and requests have their own, stricter question to the model.
- Asked for parts with a long request, the model said yes to almost every piece (596 of 683 lines).
  At most 5 pieces per file now; Claude asks for more.
- `100` was hidden as a name by the free-text pass, and common words of other languages were hidden
  too: Claude's own French line came back changed, and repairing it broke the line.
  First fixed with a list of common foreign words, which hid the cause: in a shadow workspace the
  words of tool calls were not learned. They are now, and that list is out of the request path.
- Claude asked for a hidden part in its answer, not in the file, and the run ended with no change.
  Both places are read now.
- With another GPU program running, 3 parallel slots made the model about 5 times slower than 1
  slot (7 against 33 tokens/s). `concurrency` is a setting; it is not chosen automatically.
- The hand-written list of names that are also words is gone (`discovery/names.py`): the local model
  decides per project, from the lines, during the scan. In a real project it released only true
  words and kept a surname hidden that the list had always let through. Asking about many names in
  one yes/no batch did not work at all (blocks of equal answers); one name with its lines does.
  Without a local model all these names stay hidden, so readability is worse there.

A second, algorithmic task (three functions with ties, invalid dates and a speed limit; 34 hidden
checks, checked against a reference and 8 broken versions of it), one run per arm:
- 34/34 with and without mahlas on the first run, 178 s against 170 s, no real name sent, 341 of
  about 55k lines shown, no file requested.
- Fault: 21 ordinary words of the task text were replaced, because the project never uses them.
  Claude guessed the meaning and said that one sentence arrived broken. Fixed in `shadow/words.py`.
  The classifier alone released a name with a meaning; with the second question ("which words name
  somebody") it released 0 of 16 hidden names and 49 of 51 ordinary words in 12 messages it was
  not tuned on, about 2 s per message.
- Same task again with that fix, verdicts of the first run deleted: the task text arrived word for
  word, 34/34, Claude's own tests pass too, 130 s, no real name in 9 requests. This confirms the
  repair; it is not an independent test.
- With comments hidden, Claude does not see how the project documents its code and writes fewer
  doc comments itself.

Open:
- Dictionary words used as a name in a message ("turna projesi") are hidden now, but not all: in 20
  messages it was not tuned on, 13 of 15 were hidden, 2 were sent ("copper tenant", "mercan
  ortamı"), and none of 190 other words was hidden by this step. One model, one run.
- If the project uses the word as an ordinary one, the scan's decision stands and it is sent.
- Person names that are also words ("nehir", "green") in a message pass now only if two questions
  about that message both say "ordinary word". In 12 messages it was not tuned on: 0 of 14 people
  sent, 5 of 13 everyday uses readable (before: 0), the rest still hidden.
- The four runs were on the same task, and fixes were made between them. The last one is not an
  independent test.
- Claude still understands what the edited feature does. That cannot be hidden from whoever edits it.

### 2026-12-21: new desktop window, local models from the window (ARCHITECTURE §10.6)

- `mahlas ui` is now a pywebview window (WebView2 on Windows, WebKit on macOS, GTK/Qt on Linux)
  laid out like the Claude Code desktop app: chats on the left, the conversation in the middle, a
  file area on the right with three tabs. **Dosyalar**: the project tree, marked given / given in
  part / never, with each file as it is on disk and as Claude was given it. **Değişiklikler**: the
  planned changes as diffs, applied or dropped from there. **Giden**: what was replaced in the
  requests of the last message. The tkinter window is gone.
- **Dependency added: `pywebview`** (it pulls `pythonnet` on Windows). Reason: the window must run
  on Windows, macOS and Linux in its first version and look close to Claude Code; tkinter could not
  do the second, and a browser tab was ruled out by the owner.
- **Models dialog**: finds Ollama (PATH or the usual install folders) and its server, starts
  `ollama serve` if it is installed and stopped, otherwise opens the official download page (it
  never runs an installer). Lists installed models; pulls any model by name only after showing its
  download size (registry manifest) and the free disk space, with progress and a stop button;
  deletes models. The chosen model is kept in a per-user settings file; a project's `[llm]` wins.
  Suggested list: the measured model, plus two smaller ones marked as not measured.
- Code: the window's logic moved out of the GUI into `ui/controller.py` (events instead of
  widgets), with `ui/ollama.py`, `ui/files.py`, `ui/settings.py`; `ui/webapp.py` is only the bridge.
  The page puts every text with `textContent` (no HTML from Claude, files or models), has a strict
  CSP and loads nothing from the network. Paths from the page must stay inside the project, and
  credential files are never displayed. 24 new unit tests (Ollama mocked with respx).
- Checked on Windows only: the real window on a copy of `globex-loans`, a real task through it
  ("add AnnualRate"), 45 s, $0.07–0.10. Claude saw `Galleno…`, the change reached the real file with
  the real names and the hidden comments kept. macOS and Linux are not tried yet.
- Seen: a Claude Code request carries the signed-in user's e-mail; mahlas replaced it (PII). "LLM"
  is still pseudonymized as a project term in this fixture.
- Clean install (2026-12-21, Windows 11): with an empty uv cache, `uvx --from git+…/mahlas mahlas`
  installs in 25 s. From that install `doctor --canary` passes (0 of 20 canaries left), `scan` finds
  its bundled vocabulary, and the window opens from the installed package (the page files ship in
  the wheel), finds Ollama on PATH and links to the Windows download page. Not covered: a machine
  without WebView2 (Windows 10 without Edge updates), macOS, Linux.
