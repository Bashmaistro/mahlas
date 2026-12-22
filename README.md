# mahlas

> *mahlas* — Turkish for "pen name".

A local, open-source **pseudonymization proxy** for Claude Code (and any Anthropic Messages API client).
Sensitive names, secrets and PII are replaced with consistent pseudonyms **before anything leaves your
machine**. Responses — including streamed tool calls — are translated back, so Claude Code's `Edit`,
`Write`, `Bash` and `Read` keep working on your real files.

```
GlobexLoanInterestCalculator  ──▶  VelmoraLoanInterestCalculator  ──▶ api.anthropic.com
```

**Status: alpha.** It works on the projects it was tried on, but it has not been tested by many
people yet. Do not rely on it alone for real confidential code. See [docs/PROGRESS.md](docs/PROGRESS.md).

## Help test it

mahlas needs testers on real machines and real projects. The guide (Turkish) walks through a
1-minute self-test, a fictional project and your own one: [docs/TESTING.md](docs/TESTING.md).
Report bugs and feedback through **Issues**; report a leak **privately** ([SECURITY.md](SECURITY.md)).

## Quick start: the window

```bash
uvx --from git+https://github.com/Bashmaistro/mahlas mahlas ui path/to/your/project
```

You need [uv](https://docs.astral.sh/uv/) and [Claude Code](https://claude.com/claude-code) (`claude`
on your PATH, signed in). The window opens on the project:

- **Left:** your chats, the project folder, *Modeller* (local models), *Gizlenen adlar* (names that
  are hidden) and *Ayarlar*.
- **Middle:** the conversation. Below the input, choose the route: **mahlas**, **Düz Claude**
  (plain Claude Code, for comparison) or **Proxy** (through mahlas without changes).
- **Right, the file area:**
  - *Dosyalar*: the project tree. Each file is marked as given to Claude, given in part, or never
    given. Open a file to see it as it is on disk, or as Claude was given it (with pseudonyms).
    Credential files (`.env`, keys, service accounts) are never displayed.
  - *Değişiklikler*: what Claude changed, as a diff with your real names. Nothing reaches your real
    files until you press *Gerçek dosyalara uygula*.
  - *Giden*: what was replaced in the requests of the last message.

Each message starts its own `claude -p` process. The window texts are in Turkish for now.

### Local model, from the window

mahlas mode needs a local model. Click **Modeller**:

1. If [Ollama](https://ollama.com) is not installed, the button opens its official download page.
   You install it yourself; mahlas never runs an installer. If it is installed but stopped, mahlas
   starts it.
2. Pick a suggested model or type any Ollama model name. Before downloading, the window shows the
   download size and your free disk space. The download shows progress and can be stopped.
3. The model you choose is saved for your user. A project's own `[llm]` in `mahlas.toml` wins.

| Model | Download | Note |
|---|---|---|
| `mimo-v2.6:9b-q4_K_M` | 6.6 GB | The one mahlas was measured with. 8 GB of GPU memory recommended. |
| `qwen2.5:7b-instruct` | 4.7 GB | Not measured with mahlas. |
| `qwen2.5:3b-instruct` | 1.9 GB | For weaker machines. Not measured; expect more mistakes. |

### Platforms

The window is a native window ([pywebview](https://pywebview.flowrl.com/)): WebView2 on Windows,
WebKit on macOS, GTK or Qt on Linux. Tried on Windows 11 and macOS 15. On Linux, either install your
distribution's GTK WebKit packages for Python (`python3-gi`, `gir1.2-webkit2-4.1` on Debian/Ubuntu),
or use the Qt build from pip:

```bash
uvx --from "mahlas[qt] @ git+https://github.com/Bashmaistro/mahlas" mahlas ui .
```

### macOS: a normal app

Build `Mahlas.app` once and open it like any other app (Dock, Launchpad, Spotlight):

```bash
sh packaging/macos/build_app.sh --install   # builds dist/Mahlas.app, copies it to ~/Applications
```

It needs macOS and uv; PyInstaller is pulled for the build only. On first start the app asks for
the project folder (macOS folder dialog) and then reopens the last one (*Ayarlar → Proje klasörü*
changes it). The home folder, or anything above it, is refused: the window reads the whole project
folder, and in a home folder that would mean every protected folder and a macOS permission prompt
for each. An app opened from the
Dock does not get your terminal's PATH, so it reads PATH from your login shell once at start and
also looks for `claude` where its installers put it (`~/.local/bin`, `~/.claude/local`,
`/opt/homebrew/bin`). The app is signed ad hoc for this Mac only, not notarized: to give it to
someone else, they should build it themselves.

## What happens when you send a message (mahlas mode)

1. **Scan, once per project.** Rules and the local model decide which words of the project are
   sensitive (names, codenames, hosts, people) and which are ordinary. Secrets and PII are found by
   rules.
2. **The words of your message.** The local model checks the task text first, so ordinary words
   reach Claude as you wrote them, and a word you use as a name ("the Turna project") is hidden.
3. **Shadow workspace.** The local model picks the files the task needs (and, in long files, the
   parts). Claude works in a pseudonymized copy of only those files, outside your project. If it
   needs more, it asks, and mahlas adds them.
4. **Back to you.** Claude's changes come back as diffs with the real names. You apply or drop them.

Without the shadow workspace (checkbox off, or `mahlas claude` in a terminal), Claude works on your
real files through the proxy, and tool calls are reversed on the fly.

## How it works (short)

- Runs on `127.0.0.1`; Claude Code talks to it through `ANTHROPIC_BASE_URL`.
- Terms are replaced at the **sub-word** level, so `Loan` and `Interest` stay visible and Claude keeps the meaning.
- The request path is deterministic code only (Aho-Corasick + regexes). No LLM, no GPU at runtime.
- **Fail-closed**: a leak guard scans the final outgoing bytes and blocks the request if any original sensitive value is still there.
- Reversal is byte-exact so `Edit.old_string` matches the real file.

Full design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## In a terminal

```bash
mahlas claude          # Claude Code through mahlas in this project (scans first if needed)
mahlas scan --llm      # scan the project with the local model
mahlas serve           # the proxy alone; set ANTHROPIC_BASE_URL yourself
```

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

## Local model in `mahlas.toml`

The local model classifies the words the rules leave UNKNOWN, reviews rare words that might be
names, and in the window also reads your message and picks files. It only ever runs on this machine
or your private network, never on the request path. Without one, mahlas uses rules only and hides
more than it needs to. To set it per project instead of in the window:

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
still infer who a client is from public API shapes or the business domain, and it always
understands what the feature it edits does. Names that are also ordinary words (*Deniz*, *Ege*) are
judged by the local model per message; it still makes mistakes, so check *Gizlenen adlar* and add
the ones that matter to `terms.yaml`. The local model is a 9B model: it can hide too much, and it can
miss a name. Read the full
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
uv run mypy --strict src/mahlas/core src/mahlas/proxy src/mahlas/ui
uv run mahlas ui tests/fixtures/repos/globex-loans   # the window on a fictional project
uv run mahlas serve --record     # daemon mode: export ANTHROPIC_BASE_URL yourself
```

## License

MIT
