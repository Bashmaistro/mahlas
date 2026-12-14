# Progress

## Status

| Milestone | Status |
|---|---|
| M0 Transparent proxy and recorder | code done; day-1 answers pending a human run |
| M1 Core engine with manual policy | in progress |
| M2 Discovery | not started |
| M3 Local LLM | not started |
| M4 UX and trust | not started |
| M5 Expansion | not started |

## Decisions

- **Name:** the working name `veil` became `mahlas` (repo name). Package `mahlas`, CLI `mahlas`,
  state dir `.mahlas/`, secret placeholder `MAHLAS_SECRET_<hex>`.
- **Public repo hygiene:** the design examples use fictional names (`Globex`, `Contoso`) instead of
  real company names.
- **License:** MIT.
- **Python:** 3.12, managed with `uv`.
- **Dependencies (why):** starlette + uvicorn (proxy), httpx[http2] (upstream), pyahocorasick (automata),
  pydantic (config/models), typer (CLI), pyyaml (`terms.yaml`).

## Open issues

- Day-1 questions (ARCHITECTURE §15) need a real Claude Code run by the user against `mahlas serve --record`.
