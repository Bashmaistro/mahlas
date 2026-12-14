# mahlas

> *mahlas* — Turkish for "pen name".

A local, open-source **pseudonymization proxy** for Claude Code (and any Anthropic Messages API client).
Sensitive names, secrets and PII are replaced with consistent pseudonyms **before anything leaves your
machine**. Responses — including streamed tool calls — are translated back, so Claude Code's `Edit`,
`Write`, `Bash` and `Read` keep working on your real files.

```
GlobexLoanInterestCalculator  ──▶  VelmoraLoanInterestCalculator  ──▶ api.anthropic.com
```

**Status: early development (M0–M3 code done).** See [docs/PROGRESS.md](docs/PROGRESS.md).
Discovery works without any LLM; a local model (Ollama, llama.cpp, LM Studio, vLLM, …) is optional. Do not rely on it for real
confidential code until it has been tested by more people.

## How it works (short)

- Runs on `127.0.0.1`; Claude Code talks to it through `ANTHROPIC_BASE_URL`.
- Terms are replaced at the **sub-word** level, so `Loan` and `Interest` stay visible and Claude keeps the meaning.
- The request path is deterministic code only (Aho-Corasick + regexes). No LLM, no GPU at runtime.
- **Fail-closed**: a leak guard scans the final outgoing bytes and blocks the request if any original sensitive value is still there.
- Reversal is byte-exact so `Edit.old_string` matches the real file.

Full design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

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

mahlas is **not** a compliance certification. It does not hide algorithms, architecture, business rules,
magic numbers, images or PDFs. Claude may still infer who a client is from well-known public API shapes.
Read the threat model (ARCHITECTURE §1) before relying on it.

## Try it

```bash
cd your-project
alias mahlas="uvx --from git+https://github.com/Bashmaistro/mahlas mahlas"
mahlas init      # writes .mahlas/terms.yaml (commit it) and .mahlas/.gitignore
mahlas scan      # finds your own names: namespaces, manifests, git authors and remotes
mahlas review    # confirm UNKNOWN terms as sensitive or safe -> terms.yaml
mahlas serve
# second terminal:
ANTHROPIC_BASE_URL=http://127.0.0.1:8787 claude
```

Secrets (API keys, passwords, private keys, JWTs) and structured PII (emails, IPs, phones, IBAN,
TCKN, card numbers) are detected automatically. In the default `strict` mode every word that is
not ordinary English/Turkish/programming vocabulary is pseudonymized until you mark it safe, and
person names are always pseudonymized (`mode = "balanced"` in `mahlas.toml` turns this off). What left the machine is logged as counts in
`.mahlas/audit/`. `.mahlas/.gitignore` keeps the vault local and lets you commit `terms.yaml`.

## Development

```bash
uv sync
uv run pytest
uv run mypy src/mahlas/core src/mahlas/proxy
uv run mahlas serve --record     # M0: transparent proxy + recorder
```

## License

MIT
