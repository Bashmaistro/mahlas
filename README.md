# mahlas

> *mahlas* — Turkish for "pen name".

A local, open-source **pseudonymization proxy** for Claude Code (and any Anthropic Messages API client).
Sensitive names, secrets and PII are replaced with consistent pseudonyms **before anything leaves your
machine**. Responses — including streamed tool calls — are translated back, so Claude Code's `Edit`,
`Write`, `Bash` and `Read` keep working on your real files.

```
GlobexLoanInterestCalculator  ──▶  VelmoraLoanInterestCalculator  ──▶ api.anthropic.com
```

**Status: early development (M0–M5 done; real-model evals pending).** See [docs/PROGRESS.md](docs/PROGRESS.md).
Discovery works without any LLM; a local model (Ollama, llama.cpp, LM Studio, vLLM, …) is optional. Do not rely on it for real
confidential code until it has been tested by more people.

## How it works (short)

- Runs on `127.0.0.1`; Claude Code talks to it through `ANTHROPIC_BASE_URL`.
- Terms are replaced at the **sub-word** level, so `Loan` and `Interest` stay visible and Claude keeps the meaning.
- The request path is deterministic code only (Aho-Corasick + regexes). No LLM, no GPU at runtime.
- **Fail-closed**: a leak guard scans the final outgoing bytes and blocks the request if any original sensitive value is still there.
- Reversal is byte-exact so `Edit.old_string` matches the real file.

Full design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Other clients

`mahlas serve` also speaks the OpenAI Chat Completions API, so OpenAI-compatible tools can use it:

```bash
mahlas serve      # prints the URLs and a dashboard link
export OPENAI_BASE_URL=http://127.0.0.1:8787/v1   # Aider: OPENAI_API_BASE; Continue: apiBase
```

Requests go to `proxy.openai_upstream` (default `https://api.openai.com`). Both the Chat
Completions and the Responses API are supported. Codex CLI, with an API key, through a custom
provider in `~/.codex/config.toml`:

```toml
model_provider = "mahlas"

[model_providers.mahlas]
name = "mahlas"
base_url = "http://127.0.0.1:8787/v1"
env_key = "OPENAI_API_KEY"
wire_api = "responses"
```

Not yet tested with a real Codex session.

## Optional: a local model

A local model classifies the words the rules leave UNKNOWN and reviews rare words that might be
names. It only ever runs on this machine or your private network, never on the request path.

```toml
# mahlas.toml
[llm]
backend = "ollama"                       # or openai_compat (llama.cpp, LM Studio, vLLM, ...)
base_url = "http://127.0.0.1:11434"
model = "qwen2.5:7b-instruct"
```

`mahlas scan --llm` uses it once per project; `mahlas serve` also classifies new words in the
background. `mahlas eval` measures a model on the labeled set: see
[docs/model-results.md](docs/model-results.md).

## What it does NOT protect

mahlas is **not** a compliance certification. It changes names; it does not hide algorithms, code
structure, business rules, numbers, images or PDFs (`media_policy = "block"` refuses them). Claude may
still infer who a client is from public API shapes or the business domain. Names that are also
ordinary words (*Deniz*, *Ege*) need an entry in `terms.yaml`. Read the full
[threat model](docs/THREAT_MODEL.md) before relying on it.

## Trust, but verify

```bash
mahlas doctor --canary     # self-test: random canaries + your own terms through the real proxy
mahlas inspect last --diff # exactly what the last request sent, next to what it was locally
```

`mahlas claude` and `mahlas serve` also print a link to a local dashboard (`/_mahlas/`): requests,
blocks and the pseudonym mapping, behind a per-run token.

## Development

```bash
uv sync
uv run pytest
uv run mypy src/mahlas/core src/mahlas/proxy
uv run mahlas serve --record     # daemon mode: export ANTHROPIC_BASE_URL yourself
```

## License

MIT
