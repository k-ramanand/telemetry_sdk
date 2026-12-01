# GERNAS Correlation API

When an agent hands work to a person (an approval gate), its execution ends; when the person decides, a new execution starts.
This service links the two: the first execution **stores** a small hand-over row before the gate task is created, and the next
execution **retrieves** it to learn where the previous one stopped (its trace and span) and which AI flow it belongs to. The SDK
turns the answer into a span Link, so ADX can show one business transaction end to end, with the human wait in between.
The rules are those of the design page *GERNAS correlation: the simple flow*, handbook F2 · The SDK — what an agent sends; the code is checked against its
acceptance cases (25 cases, 29 scenarios, 122 calls, 725 expected values — all pass).

```mermaid
sequenceDiagram
  participant E1 as Execution 1 (SDK)
  participant CS as Correlation API
  participant G as Gate (e.g. Appian)
  participant WF as GERNAS OS workflow
  participant E2 as Execution 2 (SDK)
  E1->>CS: POST /corr/store (before the task, waits at most 2 s)
  E1->>G: create the approval task
  G->>WF: decision callback (gate, decided-at)
  WF->>E2: start the next execution (gate, decided-at, resume step)
  E2->>CS: POST /corr/retrieve
  CS-->>E2: predecessor trace/span, AI flow id, firstContinuation
```

**Integration rule for callers:** call `/corr/store` *before* creating the gate task (so an instant decision still finds its row);
call `/corr/retrieve` when an execution starts. Never block the business flow on this service: on a timeout, carry on without a Link.

## Quick start

```bash
PYTHONPATH=src python3 -m correlation_service --port 8080        # standard library only, in-memory store
python run_local.py --port 8080                                  # the same without PYTHONPATH (Windows: Git Bash, PowerShell, cmd)
open http://localhost:8080/docs                                   # Swagger UI
cd tests && python3 -m unittest discover -s .                    # 74 tests
```

## API

| Route | Does |
|---|---|
| `POST /corr/store` | `{correlationId, businessTransactionId, aiFlowId?, gate, predecessorTraceId, predecessorSpanId, taskRef?}` → the payload + `success: true`; 201 created, 200 already stored (nothing changed) |
| `POST /corr/retrieve` | `{businessTransactionId?, aiFlowId?, correlationId? — one of the three, gate?, decidedAt?, resumeStep="main", currTraceId, taskRef?}` → the payload + `predecessorTraceId, predecessorSpanId, Found, firstContinuation, foundBy, reason, warning` (always 200 for rule outcomes) |
| `GET /corr/transactions/{id}` | the rows of one transaction (testing, support) |
| `GET /healthz`, `/readyz`, `/openapi.json`, `/docs` | liveness, readiness (store reachable), OpenAPI, Swagger UI |

Errors: `{"error": code, "message": text}` — 400 `invalid`, 401/403 sign-in, 404, 413 `too_large` (> 16 KB), 500 `internal`, 503 `store_unavailable` (Cosmos DB unreachable or throttled, the identity without its role, or a container on an unsupported partition key — then the message says to see the log).

Every answer carries `X-Request-Id`: the caller's own value when it is at most 128 printable ASCII characters, otherwise a new UUID — so a header can never be split or the log flooded. The same id is in the log line.

The service connects to Cosmos DB on first use: it loads even when Cosmos DB or the identity is unavailable at start-up; `/healthz` answers 200, `/readyz` 503, and calls `503 store_unavailable` until the store is reachable.

## Which hand-overs retrieve looks at

| Order | When | Rows looked at | `foundBy` / warning |
|---|---|---|---|
| 1 | `correlationId` given and stored | that hand-over's whole transaction, wherever it is (cross-partition, rare) | `correlationId`; if `businessTransactionId` differs from the stored one, a warning naming it |
| 2 | `businessTransactionId` has rows | that transaction (one partition) | `businessTransactionId[+gate]` |
| 3 | no `businessTransactionId`, or none stored for it, and `aiFlowId` given | that AI flow's hand-overs | `aiFlowId[+gate]`; if a transaction id was given, a warning naming the stored one |
| — | the AI flow's hand-overs span several transactions | none — `Found: false`, `reason: ambiguous` | an AI flow id must name one case |

An unknown `correlationId` gives a warning and the lookup continues at 2.

## Rules (retrieve) — the first that matches wins

| # | Rule | Answer |
|---|---|---|
| 1 | `correlationId`, then `taskRef`, found | that hand-over (`foundBy` = the field); unknown → a warning, continue |
| 2 | `decidedAt` matches a row (at this gate, if given) | the latest such hand-over (`decidedAt`) |
| 3 | exactly one open hand-over (at this gate) | it (`businessTransactionId[+gate]`) |
| 4 | two or more open | `Found: false`, `reason: ambiguous` — nothing changes |
| 5 | none open, rows exist | the latest — unless `decidedAt` differs from its stored decision: `reason: not_stored` |
| 6 | no rows | `Found: false` (a first execution) |

Then `firstContinuation` = no row of the hand-over has this `resumeStep`. If so, the first path **claims** the open row (conditional
replace on its ETag); a further path **adds** a row `correlationId:resumeStep`. On a write conflict the service reads again and decides
again, at most 3 times, then 503 — so of any number of simultaneous first calls, exactly one gets `firstContinuation: true`.

## Modules

`core.py` validation and the rules (pure) · `stores.py` MemoryStore and CosmosStore (the same five methods: rows, handover_rows, create, replace, ping) · `app.py` the WSGI
application · `__main__.py` local server · `function_app/function_app.py` the Azure Functions entry (same application).

## Tests, scenarios and reports
- `cd tests && python3 -m unittest discover -s .` — 74 tests (one needs the `azure-functions` package and is skipped without it).
- `python tools/run_scenarios.py` — 20 business scenarios in-process, every check recorded in `docs/scenario_results.json`; `--url http://localhost:8080` runs them over real HTTP against a running service (`docs/scenario_results_http.json`).
- `python tools/build_report.py` — writes `docs/GERNAS_Correlation_API_Test_Report.docx` from those results, running the tests to state their real count (needs python-docx and matplotlib; the service needs neither).
- `docs/GERNAS_Correlation_API_Overview.docx` — the service for readers outside the team: the problem, how it works, the rules, the scenarios, where it stands.

## Settings

| Setting | Default | Notes |
|---|---|---|
| `CS_ENV` | `local` | `prod` refuses the memory store and `CS_AUTH_MODE=none` |
| `CS_STORE` | `memory` | `cosmos` on Azure |
| `CS_SWAGGER_ASSETS` | cdnjs (Swagger UI 5.17.14) | where `/docs` loads Swagger UI's two files from; set an internal mirror when browsers cannot reach the internet |
| `CS_COSMOS_ENDPOINT`, `CS_COSMOS_DATABASE`, `CS_COSMOS_CONTAINER` | —, `gernas_correlation`, `correlation` | partition key `/businessTransactionId` (decided) or `/correlation_id` (FAB's existing container): the API reads the path from the container and always stores the business transaction id in it, so one transaction is one partition either way; `/correlationId` and other paths are refused and `/readyz` reports not ready |
| `CS_COSMOS_KEY` | — | emulator only; on Azure the managed identity is used |
| `CS_TTL_DAYS` | `90` | rows expire after this many days |
| `CS_AUTH_MODE` | `none` | `easyauth` on Azure: App Service Authentication validates the token |
| `CS_ROLE` | `Correlation.ReadWrite` | the app role every `/corr/` call needs |
| `CS_PORT` | `8080` | local server |
