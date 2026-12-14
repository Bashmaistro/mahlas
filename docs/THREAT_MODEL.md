# Threat model

mahlas reduces what an LLM provider learns about **who** your code belongs to. It is not a
compliance certification, and it does not make sending code to a cloud model safe in general.
Read this page before relying on it.

## Adversary and trust

| | |
|---|---|
| **Adversary** | The upstream LLM provider and anything downstream of it: logs, retention, training pipelines, breaches, subpoenas. |
| **Trusted** | Your machine, the mahlas process, `.mahlas/` (vault, audit), and the optional local model (which must be on loopback or your private network). |

## What is protected, and how

| What | How | Checked by |
|---|---|---|
| Company, client, product and codename terms (`terms.yaml`, repo signals) | Replaced by consistent pseudo-words at the sub-word level: `GlobexLoanService` → `VelmoraLoanService` | leak guard, invariant tests, `doctor --canary` |
| Your project's own names | `mahlas scan`: namespace roots, manifest names, git remotes and private hosts | `mahlas scan` output |
| People | Names list (TR/EN), git authors, the OS user; optional local-model NER | leak guard |
| Words nobody marked safe (strict mode, default) | Every sub-word that is not ordinary EN/TR/programming vocabulary is pseudonymized until reviewed | `mahlas review` |
| Secrets: API keys, tokens, passwords, connection strings, private keys, JWTs | Replaced by `MAHLAS_SECRET_XXXXXX`; values live in memory only, never on disk | leak guard, I8 tests |
| Structured PII: email, IPv4/6, phone, IBAN, TCKN, card | Replaced by format-preserving fakes (valid checksums) | leak guard |
| Your OS username and absolute paths | Username is a git/OS identity term | `doctor --canary` |

**Fail-closed.** Before a request leaves, the leak guard scans every string and JSON key of the final
payload (except thinking blocks, which come from upstream). If an original sensitive term, a secret or
a PII value is still there, the request is **blocked** with an error that names a term id, never the
term. Any internal error also blocks: untransformed content is never forwarded as a fallback.

**Verify it yourself.** `mahlas doctor --canary` runs a self-test with random canaries and your own
terms through the real proxy. `mahlas inspect last --diff` shows exactly what a request sent.

## What is NOT protected

- **Algorithms, architecture, business rules, code structure.** Only names change.
- **Numbers and constants** that reveal business data (prices, limits, rates).
- **Images and PDFs.** `media_policy` decides: `warn` (default) sends them unchanged and logs it,
  `block` refuses the request. Use `block` for sensitive projects.
- **Re-identification by inference.** If your code calls a well-known API, or the business domain is
  distinctive, the model can guess who the client is.
- **Names that are also ordinary words.** `Deniz`, `Ege`, `Kaya`, `Poyraz`, `Mark`: the rules cannot tell
  them from words. A local model reviews the rarer ones (upgrade-only). Common ones need an entry in
  `terms.yaml`. On the labeled set, rules alone leak 12 of 44 sensitive terms. See
  [model-results.md](model-results.md).
- **Short boundary-mode terms glued inside another word.** A three-letter name is only matched as its
  own sub-word, so it is neither replaced nor blocked inside a longer word.
- **Traffic that does not go through `ANTHROPIC_BASE_URL`.** mahlas sets
  `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, but which other hosts Claude Code contacts, and with
  what content, is still an open day-1 question ([claude-code-notes.md](claude-code-notes.md)).
- **Tools that run on your machine.** Claude Code's tools see real names after reversal. A `WebFetch`
  to a reversed internal URL, a `Bash` command or an MCP server that calls an outside service sends
  real data to *that* service, not to the LLM provider.
- **Local transcripts.** Claude Code's own history on your disk (`~/.claude`) holds real names. It is
  local, so it is trusted here.
- **Linkage.** Pseudonyms are stable per project, so the provider can link your sessions with each
  other, though not to your names.
- **Metadata.** Request size, timing, model and `metadata.user_id` pass through unchanged.
- **Placeholders from an earlier process.** A secret placeholder in history from a previous run stays a
  placeholder: its value is gone, by design.

- **OpenAI-compatible clients** are protected the same way. Chat Completions reasoning fields carry no
  signature and are transformed like any text; Responses API `reasoning` items travel with
  `encrypted_content` and pass untouched, like thinking blocks (they come from upstream).
- **Server-side state.** With the Responses API's `store` (on by default) and
  `previous_response_id`, the provider keeps the conversation: in pseudonymized form, as sent.

## Assumptions

- Nobody else can read `.mahlas/` (it holds the project key, the pseudonym mapping and PII originals).
  `.mahlas/.gitignore` keeps everything but `terms.yaml` out of git; `mahlas doctor` fails if the vault
  is committed.
- The dashboard (`/_mahlas/`) shows real names. It needs the per-run token printed at startup,
  answers only to loopback Host names and is read-only. Do not share the printed URL.
- The local model is yours. The locality guard refuses a public address unless you set `allow_remote`.
- Subscription (OAuth) login through a custom base URL is unverified; API keys and auth tokens are
  forwarded untouched.
