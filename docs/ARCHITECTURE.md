# Mahlas — Architecture

> **mahlas** (Turkish for "pen name"). Package, CLI and on-disk directory are all `mahlas` / `.mahlas/`.
> A local, open-source **pseudonymization proxy** that lets developers use Claude (Claude Code first) on code they are not allowed to send as-is. Sensitive names, secrets and PII are replaced with consistent pseudonyms before anything leaves the machine. Responses are translated back, so Claude Code's tools (Edit, Write, Bash, Read) keep working on the real files.

---

## 0. Goals and non-goals

**Goals**

| # | Goal |
|---|------|
| G1 | Works with Claude Code **without modifying Claude Code**, via `ANTHROPIC_BASE_URL`. |
| G2 | Nothing classified as sensitive leaves the machine. Fail-closed, and verifiable. |
| G3 | Claude's answer quality stays close to unproxied use, because pseudonyms keep meaning. |
| G4 | Reversal is **byte-exact**: Claude's `Edit.old_string` must match the real file. |
| G5 | Works with **any local model** (Ollama, llama.cpp, LM Studio, vLLM, …) and also with **no model at all**. |
| G6 | The runtime path is fast, deterministic and GPU-free. Heavy work is offline or async. |
| G7 | Auditable: the user can see exactly what was sent. |

**Non-goals (v1)**
- Hiding algorithms, business logic or code structure.
- Anonymizing image or PDF content. These get a policy instead: block, warn or allow.
- Being a compliance certification. The docs must say this plainly.
- Clients other than Anthropic Messages API clients. OpenAI-compatible clients are milestone M5.

---

## 1. Threat model

**Adversary:** the upstream LLM provider and anything downstream of it (logs, retention, breaches).
**Trusted:** the local machine, the local model, and the `.mahlas/` directory.

| Protected | NOT protected |
|---|---|
| Company, client, product, project and codename terms in identifiers, paths, comments, strings and prose | Algorithms, architecture, business rules |
| People's names (git authors, comments, user prompts) | Magic numbers and constants that reveal business data (prices, limits) |
| Secrets: API keys, tokens, passwords, private keys, connection strings | Images and PDFs (policy only) |
| Structured PII: emails, phones, IBAN, TCKN, card numbers, IPs | Re-identification by inference: Claude may guess "Velmora" is a bank from public API shapes |
| Internal hostnames and domains | Anything the user explicitly allowlists |
| OS username, absolute paths | |

Re-identification is a real limit. If the code calls a public, well-known API, Claude can infer who the client is. The README must state this.

---

## 2. Core design decisions

**D1. The LLM is never in the request path.** At request time the hot path is pure deterministic code (automaton matching plus regexes), measured in milliseconds. The local model works offline (`mahlas scan`) or as an async background worker. Consequences: no GPU at runtime, no added latency, nothing non-deterministic in the path that has to be exact.

**D2. Pseudonymize at the term (sub-word) level, not the whole identifier.**
`GlobexLoanInterestCalculator` is split into `[Globex, Loan, Interest, Calculator]`. Only the sensitive term is replaced: `VelmoraLoanInterestCalculator`.
- Claude keeps almost all of the semantics. `Loan` and `Interest` stay visible.
- New identifiers that Claude invents (`VelmoraLoanServiceTests`) reverse automatically to `GlobexLoanServiceTests`.
- Paths work for free: `src/Globex.Integration/GlobexClient.cs` becomes `src/Velmora.Integration/VelmoraClient.cs`.
- Whole-identifier opaque aliases (`Class_17`) are **not** the default. They destroy quality and break with invented names.

**D3. Runtime matching is language-agnostic.** The hot path works on raw text, so it handles source code, logs, stack traces, diffs, Markdown and shell output the same way. tree-sitter/AST is used **only in discovery** to find candidate terms with good precision.

**D4. Fail-closed.**
- In `strict` mode (the default), unknown non-vocabulary terms are pseudonymized until they are classified as safe.
- A **leak guard** scans the final outgoing bytes. If any original sensitive value is present, the request is **blocked**.
- Any internal error returns an Anthropic-shaped error to the client. Raw content is never forwarded as a fallback.

**D5. Reversal is byte-exact and the round trip is an identity.** Text is never normalized, re-encoded or re-wrapped. Only matched spans change, and newlines are never added or removed, so the line numbers in `Read` output stay valid.

**D6. Thinking blocks are never touched.** `thinking` and `redacted_thinking` blocks carry signatures and must be sent back exactly as received. They contain only pseudonyms anyway, so the user sees pseudonyms in thinking, which is acceptable. The same holds for `advisor_tool_result` blocks (advisor tool, beta `advisor-tool-2026-03-01`): the API asks for them to be round-tripped verbatim, and their advice is written from the pseudonymized transcript (or encrypted).

**D7. Secrets are never persisted.** Secret values live only in process memory. The vault and audit logs store only placeholders and HMACs.

**D8. Decisions are sticky within a session.** This keeps prompt caching stable and history consistent. A term can move UNKNOWN→SENSITIVE at any time. It moves anonymized→plain only in a **new session**. Words the model writes itself (outside alias spans) are already known upstream, so they become SAFE; this keeps `forward(reverse(y)) == y` for model-invented names. These learned words are kept in the vault, so a restarted proxy (every `mahlas claude` run, then `--resume`) forwards the same history bytes: thinking blocks are bound to their prefix (`system`, `tools`, earlier messages), and on models with preserved thinking a changed prefix is a 400 error. Policy terms (user, scan) still win over a learned word.

**D9. The local-model layer is pluggable.** Any OpenAI-compatible endpoint works, Ollama native is supported, and a `null` backend gives a rules-only mode. Prompts are model-agnostic and there is an eval harness, so each model's quality is measured rather than assumed.

**D10. Protocol adapters are separate from the core.** The core exposes `forward(text)` and `reverse(text)` plus a streaming reverser. Adapters (Anthropic now, OpenAI later) only walk payload structures.

---

## 3. Overview

```
                         ┌──────────────────────── mahlas (localhost) ───────────────────────┐
 Claude Code ──HTTP────▶ │ Anthropic adapter                                               │
 (ANTHROPIC_BASE_URL)    │   request walker ─▶ forward transform ─▶ leak guard ─▶ audit ───┼──HTTPS──▶ api.anthropic.com
                         │                                                                 │
             ◀────SSE─── │   SSE parser ─▶ stream reverser (text / tool JSON / passthrough)│◀──SSE────
                         │                                                                 │
                         │ Core: term splitter · matcher (Aho-Corasick) · alias generator   │
                         │       structured detectors · casing · span resolver             │
                         └───────────────▲─────────────────────────────▲───────────────────┘
                                         │                             │
                           .mahlas/vault.db (SQLite, local)     .mahlas/terms.yaml (reviewed, committable)
                                         ▲                             ▲
                         Discovery: `mahlas scan` (tree-sitter, vocab, manifests, git) ──▶ Local LLM (optional, async)
```

---

## 4. Transform engine (the core)

### 4.1 Vocabulary

- **Term**: a normalized sub-word unit, for example `globex`. Decisions are made per term.
- **Surface form**: how the term appears in text (`Globex`, `GLOBEX`, `globex`).
- **Alias**: the pseudonym term (`velmora`) and its surface forms (`Velmora`, `VELMORA`, …).
- **Placeholder**: the replacement for a secret or structured value (`MAHLAS_SECRET_7F3A2C`, a fake email, a fake IP, …).

### 4.2 Sub-word splitting

Split points:
- non-alphanumerics (`_ - . / : space`, etc.)
- lower→Upper (`loanService` → `loan|Service`)
- acronym end (`HTTPServer` → `HTTP|Server`)
- letter↔digit (`v2Api` → `v|2|Api`)

The splitter is used in discovery and for the unknown-term pass. It must be Unicode-aware: Turkish letters `ç ğ ı İ ö ş ü` are letters.

### 4.3 Term decisions and categories

`decision ∈ {SAFE, SENSITIVE, UNKNOWN}`

`category ∈ {org, person, product, codename, domain, location, generic, public_lib, other}`

`source ∈ {vocab, manifest, git, rule, llm, user}`. `user` always wins.

### 4.4 Match modes (per term)

- **substring**: match anywhere, case-insensitively. Default for SENSITIVE terms with length ≥ 5 in categories org, person, product, codename and domain. This catches `globexclient`, `com.globex.loans` and `globex-prod.internal`.
- **boundary**: match only when the span starts **and** ends at a sub-word boundary. Default for short or ambiguous terms. It prevents `mesa` from matching inside `mesaj` or `Message`.

Reverse matching uses the **same mode** as forward for each term. This keeps the round-trip invariant I3.

**Spelling variants.** A sensitive term is also found when its words are written joined or separated by
**one** space, tab, `-` or `_` (`piedpiper`, `Pied Piper`, `pied-piper`, `PIED_PIPER`), in either direction
(the term may be known in any of these forms). Newlines and `.` never join (I1). A spelling that differs
from the known one must have at least 8 letters and pieces of at least 3, and follows the term's match
mode. Each spelling becomes a term of its own with its own alias, so aliases contain no separators and
reverse and stream holdback (I2, I7) are unaffected. The leak guard uses the same matching.

### 4.5 Alias generation

- Seed = `HMAC-SHA256(project_key, normalized_term)`. Map the seed to a pronounceable pseudo-word made of 2–3 consonant-vowel syllables (`Velmora`, `Tirasko`).
- Category-aware flavour is optional. Person names → a pseudo first name from a fixed list. Domains → alias + original TLD.
- Hard constraints, all checked at generation time:
  1. Not in any vocabulary (English, Turkish, programming), and not a **part** of a common word in
     en, tr, fr, de, es, pt, it, nl or of a word of the project. Reverse matches inside words, so
     `vertu` as an alias would change `ouverture`. Stored aliases that break this rule are
     replaced at start-up.
  2. Not present anywhere in the repo term index.
  3. **Prefix-free and substring-free** against every other alias. Without this, streaming holdback and substring reverse are ambiguous.
  4. Length ≥ 5 and ≥ the term's length (makes casing transfer injective).
  5. **Self-synchronizing:** the first letter comes from a set (`gjkpvz`) used nowhere else in any alias or placeholder. With prefix-freedom this makes the alias set substring- and overlap-free by construction, so no spurious alias can be read across an alias and its neighbours.
- On collision, rehash with a counter.
- The pair is stored in the vault, which makes it stable across sessions.

### 4.6 Casing

- Every observed `original surface ↔ alias surface` pair is stored in the vault. Reverse uses this exact table first.
- For a surface form that Claude produces but was never observed (for example `VELMORA` when the original only appeared as `Globex`), derive the casing pattern: lower, UPPER, Title, or char-wise with lower padding. Apply it to the original.
- **Turkish gotcha:** never call locale-free `lower()` or `upper()` on originals to produce output. `I/ı/İ/i` will corrupt `IŞIK` and `İstanbul`. Use case-folding **for matching only**. Build output from stored surfaces or by mapping each character with its own case pair. Turkish names need test fixtures.

### 4.7 Structured detectors and placeholders

| Kind | Detection | Replacement | Persisted? |
|---|---|---|---|
| Secret (API key, token, password in config, conn-string password) | gitleaks-style rule set ported to Python + entropy + key-name heuristics (`password=`, `secret:`) | `MAHLAS_SECRET_<6 hex>`, which is a valid identifier and valid inside strings | **No**, RAM only |
| Private key / cert block | PEM header | `MAHLAS_SECRET_<id>` in place of the body | No |
| JWT | 3-part base64url | `MAHLAS_SECRET_<id>` | No |
| Email | regex | `<alias-local>@<alias-domain>` (format-preserving) | Yes |
| IPv4/IPv6 | regex + validity | address from `198.18.0.0/15` / `2001:db8::/32` | Yes |
| Phone | regex (TR + E.164) | fake number, same format | Yes |
| IBAN | regex + mod-97 | fake IBAN with valid checksum | Yes |
| TCKN | 11 digits + checksum algorithm | fake number with valid checksum | Yes |
| Card | regex + Luhn | Luhn-valid test number | Yes |
| URL / hostname | regex | host goes through the term mapping. Scheme, path and port are preserved | via terms |

Format-preserving fakes let Claude still reason about validation code. Fakes must never collide with a real value in the repo.

UUIDs and git hashes: not sensitive by default. There is a config switch.

Once a secret or PII value is known it is replaced **anywhere** it appears, context or not, and the leak guard checks it anywhere. Fakes are prefix- and substring-free among themselves, so reverse needs no context checks.

### 4.8 Forward algorithm (per text field)

1. **Collect spans**, priority secret > structured PII > sensitive term > unknown term:
   - structured detectors (regex), then
   - the term automaton (pyahocorasick over case-folded keys, filtered by match mode), then
   - the unknown-term pass: split into sub-words and check each against the SAFE and SENSITIVE sets. In `strict` mode, unknown sub-words become UNKNOWN-pseudonymized and are queued for the LLM worker. A word the model wrote itself is known upstream, so it is learned SAFE for the session, also from tool calls that pass unchanged in a shadow workspace. No word list is needed for that.
2. **Resolve overlaps**: keep higher priority, then the longer span.
3. **Rewrite**, left to right, touching only those spans.
4. A replacement changes its neighbours, which can make an adjacent boundary-mode term a real sub-word. Re-scan the kept segments for terms until stable.
5. Record the observed surface pairs in the vault.

### 4.9 Reverse algorithm

- Build one automaton over all alias surfaces and placeholders. A `vault_version` snapshot is taken after forward completes for the same request.
- Replace each match with the stored original surface, or with a casing-derived one per 4.6.
- When the target is a **JSON string** (tool input), insert the JSON-escaped original. Secrets can contain `"` and `\`.
- A boundary-mode pseudonym's edge also counts as a boundary where an exact placeholder or PII fake touches it. A replacement can glue a pseudonym to one (`MAHLAS_SECRET_1ED5BFvumetu`, where the secret took the `-` that separated the words), and those keys are exact and self-delimiting.

### 4.10 Invariants (enforced by tests; never relax a test to make it pass)

- **I1** Forward changes no bytes outside replaced spans and never adds or removes `\n`.
- **I2** `reverse(forward(x)) == x` for any input text.
- **I3** `forward(reverse(y)) == y` for any text `y` made of pseudonymized text plus arbitrary model-written text that uses alias surfaces.
- **I4** Determinism: the same input and the same vault state give identical output. This is what keeps prompt caching working.
- **I5** `thinking`, `redacted_thinking` and `advisor_tool_result` blocks are byte-identical in both directions.
- **I6** Egress never contains an original SENSITIVE term, a secret value or a structured-PII original (leak guard).
- **I7** For **any** chunking of an SSE stream, streaming reverse equals non-streaming reverse.
- **I8** Secret values are never written to disk: not in the vault, logs, audit or crash dumps. Use a redacting `__repr__`.

---

## 5. Proxy and the Anthropic protocol

### 5.1 Routes

| Path | Handling |
|---|---|
| `POST /v1/messages` | full transform, streaming and non-streaming |
| `POST /v1/messages/count_tokens` | **forward transform required**, because the body contains the full content |
| `POST /v1/messages/batches` | forward transform of every request's `params`; one leak guard over all |
| `GET /v1/messages/batches/{id}/results` | JSONL; each result message reversed (secret placeholders stay if fetched by a later process) |
| `GET /v1/messages/batches[/{id}]`, `POST …/cancel`, `DELETE …/{id}` | passthrough (no content) |
| `POST /v1/chat/completions`, `/chat/completions` | OpenAI-compatible adapter → `proxy.openai_upstream` |
| `POST /v1/responses`, `/responses` | OpenAI Responses adapter (Codex CLI's default) → `proxy.openai_upstream` |
| `GET /v1/responses/{id}`, `GET …/{id}/input_items` | stored response / items reversed |
| `POST /v1/responses/{id}/cancel`, `DELETE /v1/responses/{id}` | passthrough (no content) |
| `GET /v1/models*` | passthrough; to the OpenAI upstream for Bearer-only clients |
| `GET /_mahlas/…` | local dashboard (token + loopback Host only); never forwarded |
| anything else | `unknown_endpoint_policy`: `block` (default) or `passthrough-if-no-body`. Always logged |

A passthrough request that carries a body is refused: passthrough routes have no content, so a body is never forwarded untransformed.

### 5.2 Headers

- Forward everything except hop-by-hop headers, `host` and `content-length`. `content-length` is recomputed.
- Auth (`x-api-key`, `authorization`) and `anthropic-version` / `anthropic-beta` are forwarded untouched.
- Upstream uses `httpx.AsyncClient` (HTTP/2, pooled) with no read timeout on streams. Let httpx handle decompression and serve the client uncompressed.

### 5.3 Request walker (which fields are transformed)

| Field | Action |
|---|---|
| `system` (string or text blocks) | forward text; keep `cache_control` |
| `system` block that is exactly Claude Code's `x-anthropic-billing-header: k=v; …` line | **untouched** and not leak-checked: upstream rejects an altered one (429). Only the known keys and short token values qualify |
| `messages[].content` (string) | forward |
| block `text` | forward |
| block `tool_use.input` | deep-walk; forward every string value. Keys stay unchanged |
| block `tool_use.name` | forward (MCP server names can be sensitive) |
| block `tool_result.content` (string or blocks) | forward. Use the `tool_use_id → (tool, input)` index to get a language hint from `file_path` (optional) |
| block `thinking`, `redacted_thinking` | **untouched** (I5) |
| block `image`, `document` | `media_policy`: `block` / `warn` / `allow` (default `warn`, which logs it) |
| server tool blocks (web search results, etc.) | forward text fields |
| `tools[]` (name, description, input_schema descriptions) | forward |
| `metadata`, `model`, `max_tokens`, `thinking` config, etc. | passthrough |

Optional injection (`inject_note = true`): append one stable text block at the end of `system`, for example: *"Some names in this project are pseudonyms (e.g. Velmora). Treat them as real names; never rename or comment on them. Values like MAHLAS_SECRET_XXXXXX are placeholders; reproduce them verbatim."* It is stable, so it does not break caching.

### 5.4 Responses

**Non-streaming:** reverse `content[].text` and `tool_use.input` (deep, JSON-aware) and `tool_use.name`. Thinking is untouched.

**Streaming (SSE):** parse events and keep a state machine per `content_block` index.

| Event | Action |
|---|---|
| `message_start`, `message_delta`, `message_stop`, `ping`, `error` | passthrough |
| `content_block_start` type `text` | start a TextReverser for that index |
| `content_block_start` type `tool_use` | reverse `name`; start a ToolJsonBuffer |
| `content_block_start` type `thinking` / `redacted_thinking` | passthrough mode |
| `content_block_delta` `text_delta` | `TextReverser.feed` → emit the safe prefix (possibly empty) |
| `content_block_delta` `input_json_delta` | buffer (v1) |
| `content_block_delta` `thinking_delta` / `signature_delta` | passthrough |
| `content_block_delta` `citations_delta` | passthrough (v1) |
| `content_block_stop` | flush: emit the remaining reversed text, or one `input_json_delta` containing the full reversed JSON, then the stop |

**TextReverser (holdback):**
```
feed(chunk):
    buf += chunk
    k = length of the longest suffix of buf that is a proper prefix of some alias surface / placeholder
        (trie walk over the last (max_alias_len - 1) chars, case-insensitive)
    if a complete boundary-mode alias ends exactly at buf end: k = max(k, that alias length + 1)
        # need the next char to decide the boundary
    emit reverse(buf[:-k]); buf = buf[-k:]
flush(): emit reverse(buf)
```
This is correct only because aliases are prefix-free and substring-free (4.5). Two more rules keep streaming equal to whole-text reverse with the placeholder/fake edge rule of 4.9: the left context kept between chunks is as long as the longest key (not one character), so a placeholder that already went out is still seen; and a pseudonym followed by text that may be the start of a placeholder or fake is held until that key is complete.

**Tool JSON (v2, M5):** `core/jsonstream.py` tokenizes the raw JSON fragments, passes structure through as it arrives and reverses string *values* (never keys) through a TextReverser each, re-encoding them as JSON. Escapes, `\uXXXX` and surrogate pairs split across fragments are held back. For any fragmentation the result equals the whole-document reverse. The same reverser handles OpenAI `tool_calls[].function.arguments`.

**OpenAI-compatible adapter (M5):** Chat Completions requests and responses walked like Anthropic ones (content parts, media policy, `tool_calls` arguments as JSON strings, tool/function schemas, `response_format`). Reasoning fields (`reasoning_content`, `reasoning`) carry no signature, so unlike thinking blocks they are transformed and leak-checked. The inject note is a first system message. SSE chunks are reversed per choice; tails flush before the `finish_reason` chunk and `[DONE]`. **OpenAI Responses adapter (M5):** typed items walked in both directions (messages and parts, `function_call` with JSON `arguments`, `custom_tool_call` free-form `input` such as Codex's `apply_patch`, `local_shell_call` actions, `*_output`). `reasoning` items travel with `encrypted_content`, so like Anthropic thinking blocks they pass untouched both ways and stay outside the leak guard. The inject note is appended to `instructions`. Stream events: holdback reversers for `output_text`, `refusal` and `custom_tool_call_input` deltas, incremental JSON for `function_call_arguments`, whole reversal for `.done`, `output_item.*`, `content_part.*` and `response.*` snapshots. A held-back tail becomes an inserted `*.delta` before its `.done`, and later `sequence_number`s shift so they stay unique and increasing. Endpoints not listed above (for example `/v1/responses/compact`) are blocked as unknown.

### 5.5 Errors

On any internal failure, respond with an Anthropic-shaped error so Claude Code displays it:
```json
{"type":"error","error":{"type":"api_error","message":"mahlas: <reason>. Run `mahlas inspect last`."}}
```
Never retry by sending untransformed content. A leak-guard block uses `invalid_request_error` and includes the term id, **never the term itself**.

---

## 6. Leak guard

- Runs on the **final serialized request bytes**, excluding thinking blocks. Those come from upstream and must stay byte-identical.
- One case-insensitive Aho-Corasick automaton over:
  - all SENSITIVE originals (substring-mode terms as substrings; boundary-mode terms checked with the boundary rule),
  - all secret values in RAM,
  - all structured-PII originals.
- On a hit: block, write an audit entry, return an error. The user then fixes the config (`mahlas review`) and retries.
- Cheap: one automaton pass per request, with cache per block hash.

---

## 7. Vault (`.mahlas/vault.db`, SQLite WAL, gitignored)

```
project(id, root_path, project_key BLOB, created_at, schema_version)
term(id, norm TEXT UNIQUE, decision, category, source, match_mode, confidence, alias_norm, first_seen, updated_at)
surface(term_id, original_surface, alias_surface, UNIQUE(original_surface), UNIQUE(alias_surface))
fake(id, kind, original_hash, original_value, fake_value UNIQUE)   -- structured PII only, never secrets
decision_log(id, term_id, old, new, source, at)
session(id, started_at, vault_version_at_start)
```

- `project_key` is random, generated once and never leaves the machine.
- The in-memory snapshot holds the automata, keyed by `vault_version`. Rebuild on change; it takes milliseconds for thousands of patterns.
- Concurrency: Claude Code sends parallel requests (subagents). Use asyncio with one writer task, and readers use immutable snapshots.

**`.mahlas/terms.yaml`** is the human-reviewed policy and can be committed, so the team shares it:
```yaml
sensitive:
  - term: Globex        # category: org
    category: org
  - term: Kasırga       # internal codename
    category: codename
    match: substring
safe:                    # never anonymize
  - Newtonsoft
  - Contoso
patterns:                # extra regexes
  - name: internal-ticket
    regex: 'PRJ-\d{4,}'
    kind: secret
```

---

## 8. Discovery: `mahlas scan`

1. Walk the repo, respecting `.gitignore` and `mahlas.toml` excludes. Skip binaries.
2. Tokenize with the language-agnostic sub-word splitter (the same one the hot path uses). **tree-sitter is deferred** (planned for M2, then M3): rules classify a sub-word the same way wherever it appears, and the model gets the whole source line as context, which already shows whether it is an identifier, a comment or a string. Revisit only if model evals show that context quality limits accuracy.
3. Split into sub-words. Count frequency per term and keep up to 3 short context snippets (≈200 chars each).
4. **SAFE sources:**
   - Vocabularies: English and Turkish word frequencies (`wordfreq`, cut at Zipf 2.5 / 3.5 so rare words and many brand names stay out; Turkish suffix stripping and ASCII folding for `musteri`), programming keywords and abbreviations (`dto ctx repo btn impl cfg`, …), and identifier sub-words of the Python standard library (generated list).
   - Precedence: user > the repo's own names and identities > programming keywords > names gazetteer > vocabulary.
   - Language keywords and stdlib names.
   - Dependency manifests (`package.json`, `*.csproj`, `pom.xml`, `requirements*.txt`, `pyproject.toml`, `go.mod`, `Cargo.toml`), giving package and namespace roots.
5. **SENSITIVE sources:**
   - git authors and emails; the org and user parts of remote URLs.
   - The OS username and home path.
   - Internal domains from config.
   - `terms.yaml`.
   - A names gazetteer (TR + EN first names; also SENSITIVE).
6. Remaining candidates go to the **LLM classifier** (section 9) if a backend is configured. Otherwise they stay UNKNOWN, which means pseudonymized in strict mode.
7. Write the vault and produce a review list. `mahlas review` (an interactive prompt; `--sensitive/--safe` for scripts) lets the user accept or flip decisions, and the result is written to `terms.yaml`. A Textual TUI can come in M4.
8. Incremental scans are keyed by file content hash, and `mahlas scan --changed` uses the git diff.

Typical flow: scan once (on the home PC with a GPU, or anywhere with no LLM), review, commit `terms.yaml`, then work. The runtime machine needs no GPU.

---

**Compound names** (`suspects.py`). `FooTogether` is two harmless words, so the term rules miss it.
A compound written in comments, UI texts or docs that is never an identifier in the code is most
likely a product or feature: it is hidden, unless the local model knows it as a public name. The
user confirms guessed names in the window (*Adlar…*); the choices go to `terms.yaml` and win.

**Names that are also words** (`names.py`): *Deniz* / "sea", *Rose*. Every gazetteer name is hidden.
During the scan the local model can release one, only if it says "word" for every line shown (12 at
most, capitalized uses first) and can also name an everyday meaning. `@name`, `Name's`-like suffixes
and a neighbouring name are taken as a person without asking. No model or no clear answer: hidden.

## 9. Local LLM layer (optional, any model)

### 9.1 Backends
```python
class LLMBackend(Protocol):
    async def complete_json(self, messages: list[Msg], schema: dict, *, max_tokens: int) -> dict: ...
```
- `openai_compat`: covers Ollama `/v1`, llama.cpp server, LM Studio, vLLM, LocalAI, Jan, KoboldCpp. It uses `response_format` JSON schema when the server supports it and otherwise prompt-only JSON.
- `ollama`: the native API with `format: <schema>`.
- `null`: rules-only mode.
- **Guard:** refuse a `base_url` that is not loopback or a private network address unless `--allow-remote-llm` is set. A remote classifier defeats the purpose.

### 9.2 Tasks
- **T1 Term classification** (the main task). Input: a batch of terms, each with a few contexts. Output per term: `{term, category, sensitive: bool, confidence}`.
- **T2 Free-text NER.** Find names and orgs inside comments, docs and commit messages, Turkish included (`Ahmet Bey'e sor`). Results become terms.
- **T3 Deep review** (optional). Long-context review of one file or module: "what here is identifying?" This is the only task where 128k–256k context models help.

### 9.2.1 What reaches the model

- UNKNOWN terms (not vocabulary, not names, not repo signals): classified, both directions.
- **Weakly SAFE words**, upgrade-only: vocabulary words rarer than `review_below_zipf` (default 4.0)
  or known only through suffix stripping, unless they are programming keywords or stdlib words.
  Place names, surnames and words used as codenames (*Poyraz*, *Gebze*, *Karabulut*, *Ledgerly*)
  live here, and rules cannot tell them from words. The model may make them SENSITIVE; it can never
  make anything SAFER than the rules did. Without a model they stay SAFE (`mahlas scan` says so).
- At runtime (`serve`), new UNKNOWN terms with a secret-masked ±100-character window go to a
  background worker. SENSITIVE verdicts apply at once (same alias, boundary mode, joins the leak
  guard); SAFE verdicts are cached and apply from the next session (D8).

### 9.3 Robustness
- temperature 0, a fixed few-shot prompt, JSON schema validation, JSON repair, and up to 2 retries.
- `confidence < threshold` leaves the term UNKNOWN. In strict mode it stays pseudonymized: fail-closed.
- Every result is cached in the vault (`llm_verdict`, keyed by term and `backend:model`). A term is classified once per project and model.

### 9.4 Sizing
- Batches of 30–80 terms × ≤3 contexts come to ≈8–16k tokens per call. A 7–14B instruct model with a 16–32k context is enough.
- **256k context is not needed for T1/T2.** Huge contexts cost VRAM (KV cache) and speed. Use them only for T3.
- The worker runs with configurable concurrency and never blocks requests.

### 9.5 Eval harness
- `evals/terms.yaml` is a labeled set: sensitive or safe, with categories, Turkish and English.
- `mahlas eval --backend ollama --model X` mirrors the pipeline (names and vocabulary first, then the model) and reports **effective recall** (UNKNOWN counts as pseudonymized in strict mode), **leaks** (sensitive predicted SAFE), readability of safe terms, precision and model accuracy. **Recall matters most.** Results go to `docs/model-results.md`, and the community can add rows for their models. `--backend null` gives the rules-only baseline.

---

## 10. Claude Code integration

### 10.1 `mahlas claude [claude args…]` (recommended UX)
1. Find the project root (git root or cwd) and load or create `.mahlas/`.
2. Warn if the scan is stale. Offer `mahlas scan --changed`.
3. Start the proxy on a free localhost port. Session = this process.
4. Spawn `claude` with:
   - `ANTHROPIC_BASE_URL=http://127.0.0.1:<port>`
   - `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` (verify the name and effect on day 1)
5. Forward stdio and signals. Stop the proxy when `claude` exits.

`mahlas serve` is daemon mode for manual setups: the user exports `ANTHROPIC_BASE_URL` themselves. Projects are distinguished by the cwd in the system prompt or a header.

### 10.2 What Claude Code sends (all of it must be covered)
- The system prompt, including environment info: cwd (absolute path with the OS username), platform, git branch, git status, and recent commit messages and authors.
- CLAUDE.md and memory files.
- Tool results: `Read` (with line numbers, kept intact by I1), `Grep`, `Glob`, `Bash` output, `git diff`, and MCP tool results.
- MCP tool definitions (names and descriptions).
- Subagent requests and small/fast-model background requests (titles, summaries, compaction). All of them go through the base URL.
- `count_tokens`.
- Pasted images (media policy).

### 10.3 Tool-specific notes
- **Edit / MultiEdit:** `old_string` must reverse byte-exact (I2, I5). Test this against real files.
- **Write:** content is reversed. Secrets placed as `MAHLAS_SECRET_…` are reversed to the real value, which is intended because config edits must stay correct.
- **Bash:** the command is reversed (real paths and names), and its output is forwarded (pseudonymized).
- **Glob/Grep patterns:** reversed (`**/Velmora*.cs` → `**/Globex*.cs`).
- **WebFetch:** a reversed URL can point to a real internal host, which Claude Code fetches locally. That is fine; the content comes back forwarded.
- **TodoWrite and user-visible text:** reversed, so the user sees real names.
- **Compaction summaries:** generated from pseudonyms and reversed on display. When resent, I3 guarantees the same bytes.
- **`/resume` of a session created without mahlas:** its raw history is simply forwarded. That is fine.

### 10.4 Auth modes (verify on day 1)
- `ANTHROPIC_API_KEY` → `x-api-key`: should work.
- `ANTHROPIC_AUTH_TOKEN` → `Authorization: Bearer`: should work (LLM-gateway style).
- Subscription login (OAuth): **unknown.** Check whether Claude Code sends the token to a custom base URL and whether upstream accepts it. Document the result.

---

### 10.5 Shadow workspace (`mahlas.shadow`)

Goal: Claude Code sees only the files a task needs, and only in pseudonymized form, even before
anything reaches the proxy.

1. **Select (local model, before the request path).** From the task text a local model says what
   to search for; the project is searched on this machine; the model then answers yes or no for
   each of the best 40 hits. Original names are used and never sent anywhere. (Choosing from an
   index of every file was slower, and its answer changed with a single character of the task.) It
   runs before Claude Code starts, so D1 (no LLM in the request path) holds. The locality guard of
   §9.1 applies. If the model fails or returns nothing valid, the task does not start
   (fail-closed): no "send everything". Files that exist to hold credentials (`.env`, keys,
   service accounts) are never picked, whoever asks.
   **Claude can ask for more.** A small model misses files, so Claude is told that the folder is
   partial and to write what is missing into `NEEDED_FILES.txt`. The request is reversed, the
   same search and yes/no runs on it, the pseudonymized copies are added, and Claude goes on in
   the same session (`needs.py`, at most 3 rounds). Added files are shown to the user.
2. **Build.** Each chosen file, and its path, is transformed with the same `Transformer` instance
   the proxy uses (so aliases agree) and written under `.mahlas/shadow/<id>/work/`. The
   pseudonymized baseline and a manifest (shadow path, real path, hash of the real file) are kept
   next to it, outside `work/`. A file whose `reverse(forward(x))` differs from `x`, or that is not
   UTF-8 text, is left out and reported. Claude Code runs with `work/` as its cwd.
   **Only the needed parts** (`partial.py`, `parts.py`). A file of 80 lines or more is cut into
   pieces at its lowest indentation. Shown are: pieces the local model says yes to, pieces that
   match identifiers of the task best, imports, and the lines that open and close the blocks
   around them. The rest becomes one line, `[[ 90 lines hidden, part 3 ]]`. Parallel files (one per
   language, say) share one decision. Lines that are only comment are left out without a mark,
   except directives. The manifest keeps, for each shown line, the real lines it stands for, so
   hidden lines always survive, in place. Removing, moving, copying or editing a marker is a
   conflict. Claude asks for `path: part 3` or `path: name` like for a missing file.
   **Documents** (`.md`, `.txt` and the like) tell what the whole project is, so they are only
   picked when the task or the request names them.
   **Never** (`[shadow] never`, glob patterns): files that do not enter the shadow, whoever asks.
   **Words of the task** (`words.py`). A task is new text, so strict mode would replace its words
   that the project never uses ("ardışık") and garble the sentence. Before anything is
   transformed, the local model judges them with the classifier of the scan, and is asked which
   words of the message name somebody or something. Only a confident "ordinary" that is not such a
   name passes. Gazetteer names, words the scan has doubts about, words that already have an
   alias, and everything when the model fails stay hidden. Answers are kept per project.
   The other way round, a dictionary word can be a codename ("turna projesi"). Each word that
   the model listed as a name is asked about twice more: is the word itself about software or
   business ("projesi", "customer"), and is it a name in this message. What remains becomes a
   term (an unclear last answer hides it). The user sees which words, and can undo it in the
   names window. A word that the scan or the user has decided about is left alone.
   **Background** sentences of the task (who, why, plans) are left out: the local model says yes
   or no per sentence, a sentence with a number, name, path or quote always stays, and the user
   sees what was left out. This hides what an app is for, not what the edited code does: Claude
   has to understand that.
3. **Plan.** After the run, every file in `work/` is compared with its baseline. Because the
   transform never adds or removes newlines (§4.10), baseline line *i* is real line *i*, so a
   change is a set of line hunks. Only the **changed lines** are reversed and spliced into the real
   file. Unchanged lines (including ones with secrets) are never rewritten from placeholders. New
   files get their path reversed; a missing file is a proposed deletion.
4. **Apply (explicit).** The plan is shown with real names. Nothing is written until the user
   applies it. A file whose real content changed since step 2 is a conflict and is skipped (no
   merge). A result that would write a `MAHLAS_SECRET_` placeholder that is not already in the real
   file (secret values live only in memory) is also a conflict.

**A conversation keeps one shadow.** Each new message adds the files the local model now picks
(`add_files`), refreshes files nobody edited in the shadow if the real file changed (`refresh`), and,
after the user applies changes, moves the baseline to the new state (`rebase`), so the next plan
only holds new edits. Claude Code itself stays stateless (no `--resume`): the local model carries
the conversation. Before each message it writes a **brief** from the history and the new message
(`brief.py`): references resolved, only the needed context, every explicit requirement kept. The
brief is sent without waiting for approval and is shown in the chat. It must keep every number,
quoted text and file name of the user's message; if it does not, the user's own words are sent
with the brief as a context note, never the brief alone. Like selection, it runs before the request
path, and a model failure falls back to the user's own words (they go through the proxy as usual).

Limits: commands run in `work/` see pseudonymized names, so anything tied to the outside world
(hosts, env var names) behaves differently; tests that matter are run on the real tree after
applying. Claude Code can still read outside `work/` by absolute path: the proxy stays on as the
second layer. No version control is involved.

### 10.6 Desktop window (`mahlas.ui`)

A window to use Claude Code through mahlas without a terminal, for people trying it. It is a native
window (pywebview: WebView2 on Windows, WebKit on macOS, GTK or Qt WebKit on Linux) whose inside
is HTML, CSS and JavaScript from the package. No server, no port, no remote resource (a strict
CSP); nothing it shows leaves the machine. It never points the session it runs in at the proxy:
each message starts its own `claude -p` child.

- **Layout**, like Claude Code's desktop app: a sidebar (new chat, this run's chats, project
  folder, models, settings), the chat in the middle (messages, tool calls, status, the box to
  write in with the mode: mahlas, plain Claude, proxy without changes), and a file area on the
  right that can be hidden or resized.
- **File area.** *Files*: the project tree; per file whether Claude got it (fully or in parts),
  never gets it (`[shadow] never`, credentials) or changed it. A file opens in two views: the real
  text, and what Claude was given (its shadow copy). Credential files are not displayed at all.
  *Changes*: the plan of §10.5 as diffs with real names, applied or dropped by the user. *Sent*:
  what mahlas replaced in the requests of the last message.
- **Local model.** The window finds Ollama (on PATH, or a server answering at the configured
  address), starts `ollama serve` if it is installed but not running, and otherwise links to the
  official download page; it never downloads or runs an installer itself. It lists installed
  models, offers a short list of suggested ones plus any name, shows a model's download size and
  the free disk space before pulling, shows progress, and can delete a model. The chosen model is
  kept in the user's settings file (per OS: `%APPDATA%\mahlas`, `~/Library/Application
  Support/mahlas`, `~/.config/mahlas`); a project's own `[llm]` in `mahlas.toml` wins.
- **Code.** `ui/controller.py` holds everything except drawing (prepare, run, needed files,
  plan, apply) and reports through events; `ui/ollama.py` and `ui/files.py` have no GUI either and
  are tested without a window. `ui/webapp.py` connects them to the page (`ui/web/`). Text from
  Claude or files is put on the page as text, never as HTML.
- **CSP.** The page allows `'unsafe-eval'` and nothing else beyond `'self'`: pywebview returns every
  Python call's result through `evaluate_js`, which is an `eval`, and WebKit (macOS) applies the page
  CSP to it. Nothing untrusted reaches `eval`, because the page writes text with `textContent` only.
- **As an app.** `ui/desktop.py` is the entry point when there is no terminal (the macOS bundle built
  by `packaging/macos/build_app.sh`, PyInstaller, onedir): it takes PATH from the login shell
  (`$SHELL -ilc`, with a marker, 5 s timeout) merged with the usual tool folders, opens the last
  project from the settings file, or asks for one with the macOS folder dialog, and never runs in
  `/`. The home folder and anything above it are never a project (`too_broad`), in the app, in
  Settings and in `mahlas ui`: the file area and the scan walk the whole project. `find_claude` also
  tries the installers' usual places when PATH has no `claude`.

## 11. Performance

- Claude Code resends the whole history every turn: payloads of 0.3–1 MB, mostly repeated.
- **Block-level memo cache:** key = `block_text + epoch` → transformed segments. The epoch moves when a secret, a PII value or a policy term is added, never for UNKNOWN terms: every sub-word of a cached block was classified when it was cached, so a later UNKNOWN term cannot be plain in it. History blocks hit the cache, so only new blocks cost work. The same applies to the leak guard, which ignores UNKNOWN terms.
- A request that teaches the engine a new secret or PII value (recognised by its context in a later block) is walked once more, so earlier blocks with the raw value are replaced too.
- pyahocorasick (C) for the term, alias and leak automata. Regex detectors are precompiled and run per block (cached).
- Targets: added p50 latency < 20 ms per request on a warm cache. The streaming delay is at most one holdback window (≈ max alias length chars).
- The hot path never touches the vault DB synchronously. New surface pairs are written by the writer task, and the in-memory snapshot is updated first.

---

## 12. Audit and inspection

- `.mahlas/audit/YYYY-MM-DD.jsonl`, one line per request: id, time, endpoint, model, byte sizes, replacement counts per kind, leak-guard result, unknown terms introduced. With `audit.payloads = true`, the full **pseudonymized** payload (what actually left) is stored too.
- The last `audit.keep_last` (default 20) egress payloads are kept in `.mahlas/audit/egress/`. Blocked requests are never kept (their payload would hold the leak).
- `mahlas inspect last|<id>`: local vs. sent. The local view is rebuilt by reversing the kept egress with the vault; secret values are not on disk, so secrets show as placeholders.
- `mahlas review`: a TUI for UNKNOWN and LLM-suggested terms.
- `mahlas doctor`: config sanity (including "the vault is not committed"), scan freshness, backend reachability, and `--canary` (section 13): random canaries plus the project's own terms through the real proxy app against an in-process mock upstream; no network; prints term ids only.
- `/_mahlas/` dashboard (M5): session counters, recent requests, leak-guard blocks, the mapping table with blurred originals, PII fakes. A random per-run token becomes an HttpOnly SameSite=Strict cookie; the Host header must be a loopback name (DNS rebinding); strict CSP, no external resources.

---

## 13. Testing strategy

| Layer | What |
|---|---|
| Unit | splitter (including acronyms, digits, Turkish), casing (`IŞIK`, `İstanbul`), each detector (with valid and invalid checksums), alias constraints |
| Property (hypothesis) | I1, I2, I3, I4 on random text containing random terms, secrets and PII |
| Stream fuzz | Recorded SSE streams × random re-chunking (including splits inside UTF-8 multibyte chars and inside aliases) → I7 |
| Protocol | Request walker over all block types; thinking byte-identity (I5); tool JSON escaping with secrets containing `"` and `\` |
| Edit exactness | Synthetic repo → scripted Edit/MultiEdit via reversed tool input → `old_string` found exactly once in the real file |
| Leak / canary | A synthetic repo full of canary terms, secrets and PII → replay recorded Claude Code sessions through the proxy → assert that egress contains no canary (I6). Also exposed as `mahlas doctor --canary` |
| Replay E2E | Phase-0 recorder captures real Claude Code ↔ API traffic (use synthetic repos only) → replay against a mock upstream (respx) |
| LLM | `mahlas eval` on the labeled set; never in unit tests (no network) |

---

## 14. Milestones (each one must leave something usable)

**M0: Transparent proxy and recorder**
- `mahlas serve` passes `/v1/messages` (stream and non-stream) and `count_tokens` through unchanged. `--record` writes request/response fixtures.
- ✅ Claude Code works normally through it. Day-1 questions (section 15) are answered and written in `docs/claude-code-notes.md`.

**M1: Core engine with manual policy**
- Splitter, matcher, alias generator, casing, structured detectors, span resolver, forward/reverse.
- `terms.yaml` and vault. Request walker, non-stream reverse, TextReverser, ToolJson buffer, thinking passthrough. Leak guard, fail-closed errors, audit (counts).
- ✅ Invariants I1–I8 pass. A canary repo session through Claude Code shows zero leaks, and edits apply correctly. **This is already useful for users.**

**M2: Discovery**
- `mahlas scan` (tree-sitter, vocabularies, manifests, git), strict unknown-term pass, `mahlas review` TUI, incremental scan, block memo cache.
- ✅ On a real-sized repo (sanitized), scan finishes in under a minute without an LLM, and the false-positive rate is acceptable.

**M3: Local LLM**
- Backends (`openai_compat`, `ollama`, `null`), the T1/T2 prompts, the async worker, `mahlas eval` with the dataset.
- ✅ At least 2 local models evaluated, with results documented.

**M4: UX and trust**
- `mahlas claude` wrapper, `mahlas inspect`, `mahlas doctor --canary`, `inject_note`, media policy, packaging (`uvx mahlas`), README with an honest threat model.

**M5: Expansion**
- OpenAI-compatible upstream and client adapter (Codex CLI, Aider, Continue, …), incremental tool-JSON reverse, batches API, web dashboard, and an optional single binary.

---

## 15. Verify on day 1 (record the answers in `docs/claude-code-notes.md`)

1. Does Claude Code send **all** model traffic (main, subagents, small/fast model, compaction) to `ANTHROPIC_BASE_URL`?
2. Which auth modes work through a custom base URL (API key, auth token, subscription OAuth)?
3. Which other hosts does Claude Code contact (telemetry, error reporting, OAuth, update checks), and does any of them carry code or prompt content? Check with mitmproxy. Which env vars disable the non-essential ones?
4. Which endpoints are hit exactly? Is `count_tokens` used?
5. Does Claude Code send `accept-encoding: gzip` or use HTTP/2 to the base URL?
6. What is in `metadata.user_id` (is a session id usable)?
7. UX check: how does Claude Code render a tool call whose `input_json_delta` arrives as a single delta?

---

## 16. Tech stack

- Python ≥ 3.12, `uv`
- Starlette (or FastAPI with raw `Request` / `StreamingResponse`) and uvicorn
- `httpx[http2]`
- `pyahocorasick`
- `tree-sitter` and `tree-sitter-language-pack`
- `pydantic` v2 (config and models)
- `typer` (CLI), `textual` / `rich` (TUI)
- `sqlite3` (stdlib)
- Tests: `pytest`, `pytest-asyncio`, `hypothesis`, `respx`
- Distribution: `uvx mahlas` / `pipx install mahlas`. Later, PyInstaller or Nuitka for a single binary, or a Go port of the hot path if profiling demands it.

---

## 17. Repo layout

```
mahlas/
├── CLAUDE.md
├── README.md
├── pyproject.toml
├── docs/
│   ├── ARCHITECTURE.md
│   ├── THREAT_MODEL.md
│   ├── PROGRESS.md
│   ├── claude-code-notes.md
│   └── model-results.md
├── src/mahlas/
│   ├── cli.py                    # serve | claude | scan | review | inspect | doctor | eval
│   ├── config.py                 # mahlas.toml (pydantic-settings)
│   ├── proxy/
│   │   ├── app.py                # routes, endpoint policy, error shaping
│   │   ├── upstream.py           # httpx client, header forwarding
│   │   └── anthropic/
│   │       ├── request_walker.py
│   │       ├── response_walker.py
│   │       ├── sse.py            # parser / serializer
│   │       └── stream.py         # per-block state machine, TextReverser, ToolJsonBuffer
│   ├── core/
│   │   ├── split.py              # sub-word splitting
│   │   ├── casing.py
│   │   ├── matcher.py            # automata (terms, aliases, leak)
│   │   ├── aliasgen.py
│   │   ├── spans.py              # collect + resolve + rewrite
│   │   ├── transform.py          # forward / reverse (+ JSON-aware reverse)
│   │   ├── detectors/            # secrets.py, pii.py (email, ip, phone, iban, tckn, card), urls.py
│   │   ├── leakguard.py
│   │   ├── policy.py             # strict/balanced, sticky session rules
│   │   └── cache.py              # block memo cache
│   ├── vault/
│   │   ├── store.py              # SQLite, writer task, snapshots
│   │   └── termsfile.py          # terms.yaml load/save
│   ├── discovery/
│   │   ├── scanner.py
│   │   ├── treesitter.py
│   │   ├── manifests.py
│   │   ├── gitmeta.py
│   │   └── vocab/                # english.txt, turkish.txt, programming.txt, names_tr.txt, names_en.txt
│   ├── llm/
│   │   ├── backend.py            # protocol + locality guard
│   │   ├── openai_compat.py
│   │   ├── ollama.py
│   │   ├── null.py
│   │   ├── classifier.py         # batching, validation, repair, caching
│   │   ├── worker.py
│   │   └── prompts/              # classify_terms.md, ner_freetext.md, deep_review.md
│   ├── audit/
│   │   ├── log.py
│   │   └── inspect.py
│   ├── tui/review.py
│   └── ui/                       # desktop window (§10.6): controller, ollama, files, webapp, web/
├── tests/
│   ├── unit/
│   ├── property/
│   ├── stream/
│   ├── protocol/
│   ├── e2e/
│   └── fixtures/
│       ├── repos/                # synthetic C#, TS, Python repos with canaries
│       └── sse/                  # recorded streams
└── evals/
    └── terms.yaml
```

---

## 18. Example `mahlas.toml`

```toml
[proxy]
host = "127.0.0.1"
port = 0                         # 0 = random (wrapper mode)
upstream = "https://api.anthropic.com"
unknown_endpoint_policy = "block"
media_policy = "warn"            # block | warn | allow
inject_note = true

[policy]
mode = "strict"                  # strict | balanced
min_term_len = 3
substring_min_len = 5
anonymize_uuids = false

[scan]
exclude = ["node_modules", "bin", "obj", "dist", ".venv"]
languages = "auto"

[llm]
backend = "null"                 # openai_compat | ollama | null (rules only)
base_url = "http://127.0.0.1:11434/v1"   # loopback or private network only
model = "qwen-14b-instruct"      # any local model
batch_size = 50
concurrency = 2
confidence_threshold = 0.7
review_below_zipf = 4.0          # rare SAFE words the model may upgrade; 0 disables
allow_remote = false

[audit]
enabled = true
payloads = false
```
