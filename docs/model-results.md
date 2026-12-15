# Model results (`mahlas eval`)

Labeled set: `evals/terms.yaml` (fictional names; EN and TR). The names list and the
vocabulary decide first; only terms they leave UNKNOWN, plus rare words in upgrade-only
review, reach the model, exactly as in `mahlas scan`. In strict mode an UNKNOWN term is
pseudonymized, so **recall** (sensitive terms that end up pseudonymized) counts it as
caught. **Leaks** are sensitive terms predicted SAFE. **Readable** is the share of safe
terms left in clear text, which is what the model buys.

Add a row on a machine with a local model:
`mahlas eval --backend ollama --model <name> --write`

| date | backend | model | n | recall | recall TR | readable | readable TR | precision | unknown | model acc. | leaks | failed batches | time |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2026-12-14 | null | rules | 113 | 72.7% | 62.5% | 49.3% | 69.6% | 47.8% | 57.5% | - | 12 | 0 | 0s |
| 2026-12-16 | ollama | mimo-v2.6:9b-q4_K_M | 113 | 95.5% | 91.7% | 71.0% | 100.0% | 67.7% | 44.2% | 100.0% | 2 | 1 | 169s |
