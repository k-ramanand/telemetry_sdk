# Correlation API — runbook

## 1 · Run locally
`PYTHONPATH=src python3 -m correlation_service --port 8080` — in-memory store, sign-in off. Swagger UI at `/docs`
(it loads from cdnjs; on a machine without internet, use `requests.http` instead).

## 2 · Try it — case A1 of the design page (real outputs of this build)
1. `POST /corr/retrieve` `{"businessTransactionId":"xyz","aiFlowId":"flow-xyz","currTraceId":"T1"}`
   → `"Found": false` (a first execution).
2. `POST /corr/store` `{"correlationId":"C1","businessTransactionId":"xyz","aiFlowId":"flow-xyz","gate":"G1","predecessorTraceId":"T1","predecessorSpanId":"SA1"}`
   → HTTP 201, `"success": true`.
3. `POST /corr/retrieve` `{"businessTransactionId":"xyz","gate":"G1","decidedAt":"D1","currTraceId":"T2"}`
   → `"Found": true, "correlationId": "C1", "predecessorTraceId": "T1", "predecessorSpanId": "SA1", "aiFlowId": "flow-xyz",
   "firstContinuation": true, "foundBy": "businessTransactionId+gate"`.
4. The same callback again, `"currTraceId":"T2b"` → `"firstContinuation": false, "foundBy": "decidedAt"` — the caller must not run the work twice.
5. `GET /corr/transactions/xyz` → one row: `"status": "resumed", "resumeStep": "main", "decidedAt": "D1", "resumedByTraceId": "T2"`.

## 3 · Run the tests
`cd tests && python3 -m unittest discover -s .` — 73 tests, including all 725 acceptance values and a 50-thread race on both
stores (Cosmos DB through a fake container). One test needs the real `azure-functions` package (it proves a 503 reaches the
caller through the Functions host) and is skipped where that package is not installed.

## 4 · Deploy to the Function App (`azpngernascorfuncapp`)
Prerequisites (handbook steps 31–33): container `correlation` with partition key `/businessTransactionId`, or FAB's existing `/correlation_id` (it then holds the business transaction id; reads stay single-partition); the Function
App's identity with Cosmos DB Built-in Data Contributor; App Service Authentication with *GERNAS Correlation API*; private endpoints
in every app cluster's VNet.
1. App settings: `CS_ENV=dev`, `CS_STORE=cosmos`, `CS_COSMOS_ENDPOINT=https://aznpcsmdbaura003.documents.azure.com:443/`,
   `CS_COSMOS_DATABASE=gernas_correlation`, `CS_COSMOS_CONTAINER=correlation`, `CS_TTL_DAYS=90`, `CS_AUTH_MODE=easyauth`,
   `CS_ROLE=Correlation.ReadWrite`.
2. `./build_function_app.sh` (set `PIP_INDEX_URL` to the Nexus PyPI mirror), then from inside the network:
   `az functionapp deployment source config-zip -g <RG> -n azpngernascorfuncapp --src correlation-api.zip`.
3. Checks: `GET /healthz` → 200 without sign-in is not possible behind *Require authentication* — exclude `/healthz` and `/readyz`
   in the authentication settings (*excluded paths*), then `GET /readyz` → `{"status": "ready"}` proves Cosmos DB is reachable.

## 4b · Test with Swagger UI
**Locally** (`CS_AUTH_MODE=none`): open `http://localhost:8080/docs`, expand an operation, **Try it out**, pick an example from the list
(they are numbered 1–3: first execution → hand-over → after the decision), **Execute**. `GET /corr/transactions/{id}` shows the rows.

**In Azure** (development only — production is called by agent pods, never by people):
1. Let the Swagger page load without a token: exclude its paths from sign-in, with the health checks:
   `az webapp auth update -g <RG> -n azpngernascorfuncapp --excluded-paths "[\"/healthz\",\"/readyz\",\"/docs\",\"/openapi.json\"]"`
   (`/corr/*` stays protected).
2. Give the tester the role, in development only: in the *GERNAS Correlation API* registration, the app role `Correlation.ReadWrite`
   must allow **Users/Groups** as well as Applications; then Enterprise applications → GERNAS Correlation API → Users and groups →
   add the tester with that role. Do not do this in production.
3. Allow the Azure CLI to ask for a token: in the registration, *Expose an API* → add the authorized client application
   `04b07795-8ddb-461a-bbee-02f9e1bf7b46` (Azure CLI) for the scope.
4. Get a token: `az account get-access-token --resource api://gernas-correlation --query accessToken -o tsv`
5. Open `https://azpngernascorfuncapp.azurewebsites.net/docs` from inside the network → **Authorize** → paste the token → try the examples.
   A `401` means no or wrong token; `403` means the token has no `Correlation.ReadWrite` role.

If the browser cannot reach the internet, set `CS_SWAGGER_ASSETS` to an internal copy of Swagger UI 5 (e.g. FAB's Nexus npm proxy
`…/swagger-ui-dist/5.17.14`) — the page loads `swagger-ui.min.css` and `swagger-ui-bundle.min.js` from there.

## 5 · Operate (Application Insights → Logs)
One JSON line per request: `route, status, latencyMs, correlationId, foundBy, reason, firstContinuation` (never bodies).
```kusto
traces | where message startswith "{\"time\"" | extend j = parse_json(message)
| summarize count() by tostring(j.route), tostring(j.foundBy), tostring(j.reason), toint(j.status), bin(timestamp, 1h)
```
Suggested alerts: any `503`; `reason == "ambiguous"` or warnings rising; p95 `latencyMs` > 300.

## 6 · Troubleshoot by symptom
| Symptom | Cause | Fix |
|---|---|---|
| `reason: ambiguous` | two open hand-overs in one transaction and the callback did not pass the gate | the workflow's callback route must pass its gate |
| warnings `correlationId not found` / `taskRef not found` | a gate system sends ids GERNAS never stored | check the ids the workflow passes |
| `firstContinuation: false` on a genuinely new decision | the callback carries no decision time | pass the gate's decision time unchanged |
| `reason: not_stored` | a new decision arrived but its hand-over row was never stored | the execution must call `/corr/store` before creating the task |
| `503 store_unavailable` | Cosmos DB unreachable, throttled, or the identity lacks its role | `/readyz`; Cosmos metrics (429s); the role assignment |
| `503` "store is misconfigured; see the service log" | the container's partition key is unsupported (for example `/correlationId`) | the log names the key; recreate the container on `/businessTransactionId` or `/correlation_id` |
| `/readyz` 503 right after deployment, `/healthz` 200 | the app loaded, but Cosmos DB is not reachable yet: endpoint, network, or the identity's role | `CS_COSMOS_ENDPOINT`; private endpoint and DNS; the data-plane role |
| the `X-Request-Id` answered is not the one sent | the caller's id was longer than 128 characters or not printable ASCII, so a new UUID was given | send a short printable id |
| warning `businessTransactionId differs from the stored one (…)` | the hand-over id is right but the caller sent another case's id | fix the case id at the caller |
| warning `no hand-over stored for businessTransactionId …; found by aiFlowId` | the caller passed an id GERNAS never stored | pass the pseudonymised business transaction id |
| `reason: ambiguous` with warning `aiFlowId matches hand-overs of several business transactions` | one AI flow id is used by several cases | send the business transaction id |
| `401` / `403` | no token / role `Correlation.ReadWrite` missing | provisioning runbook step 8 |

## 7 · Capacity
Store: one write (~6 RU). Retrieve: one single-partition query (~3 RU) and at most one conditional write (~10 RU).
400 RU/s shared serves about 20 executions a second; raise it, or switch to autoscale, before load grows.
