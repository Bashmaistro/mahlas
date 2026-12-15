# Claude Code on raw code vs through mahlas (2026-12-16)

Same prompt, same model, same read-only tools (`Read`, `Grep`, `Glob`), two fresh headless Claude Code
sessions on identical copies of a synthetic 8-file project ("Vandelay Freight": C# routing and billing
services, a Python export script, a config file with a fake API key, DB password, IBAN and phone, docs).
Arm A talks to the API directly. Arm B goes through `mahlas serve`, with a vocabulary built by
`mahlas scan --llm` using a local model (`mimo-v2.6:9b-q4_K_M`, Ollama, thinking off). The prompt asked for
a structured description: purpose, components, business rules and numbers, integrations, risks, people
and incidents. The project is not committed (it holds token-shaped values).

## What left the machine (arm B)

4 requests, all 200. Checked in the recorded egress bodies for: company, client, codename, person and
account names, incident and account numbers, the API key, DB password, IBAN, IP address, the support
phone, e-mail and the OS user name. **None present.** (The first run did leak a phone written
`+90 212 555 01 88`; the detector was fixed, see PROGRESS.) Place names (the three depots) went out
unchanged by design: they are ordinary words.

## Understanding, by a fact checklist (31 facts)

Company, client, account, team, lead, codename, surge 1.35, VAT 20%, price formula, both test values,
invoice number format, retry count and backoff (200/400/800 ms), exception type, success status 201,
three depots, ERP and depot URLs, DB server and user, IBAN and phone present, incident, Dijkstra and the
`-1` sentinel, router not wired to billing, no scheduler, plaintext secrets, `"set-from-env"` literal,
banker's rounding, retry off-by-one, only timeouts retried, no idempotency or content type, no project file.

| | A (raw code) | B (mahlas) |
|---|---|---|
| Facts correct | 31 / 31 | 31 / 31 |
| Names, URLs, numbers in the answer | real | real (reversed correctly, nothing invented) |
| Extra true findings | no git repo; `dotnet build` cannot work; docs vs code mismatch | float money in the script; nothing calls `RouteClient`; single maintainer |
| Length (output tokens) | 4,138 | 4,478 |

## The differences that did show up

1. **Severity of the secrets.** A called the key "what looks like a live ERP API key" and recommended
   rotating it. B only saw `MAHLAS_SECRET_…` placeholders and said "in this copy the secrets are
   placeholder values". Same remedy, weaker alarm. This is the price of hiding the value; the
   injected privacy note could say that placeholders stand for real secrets.
2. **"Bayram" (a holiday) is pseudonymized**: the gazetteer treats it as a first name, and the local
   model's free-text pass tagged it as a domain term. B still described it correctly ("Bayram weeks,
   1.35 surge"), but called it a "codename / pricing period". Add it to `terms.yaml` as safe.
3. **Numbers inside identifiers** (`5532`, `7781`) are pseudonymized, which is intended.

## Reading

For this task the model understood the project as well through mahlas as on raw code. Nothing that
mattered for the description depended on the real names. Limits: one small project, one run per arm
(LLM output varies between runs), one judge (the developing agent), headless mode only. A larger
project and repeated runs would tighten the numbers.
