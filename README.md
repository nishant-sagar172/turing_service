# turing_service

Places outbound AI voice calls for Kalaam through [Bolna](https://www.bolna.ai), saves each call,
works out its outcome with an LLM, and sends the full result to Kalaam. Turing never reads or writes
Kalaam's database; each hospital is a client here, with its own API key and webhook.

- **Backend:** FastAPI, async SQLAlchemy, Alembic, PostgreSQL 17, port `8005`
- **Console:** Next.js in `frontend/`, port `3001`, for our own team only

## How a campaign runs

1. Kalaam posts the recipients to `POST /v1/batches`. Turing checks them against the agent's prompt
   variables and creates the batch in Bolna.
2. Kalaam schedules it. Bolna needs at least 2 minutes' notice and rounds up to the next 10 minutes.
3. Bolna reports finished calls to `POST /webhooks/voice`. Turing saves them, classifies each transcript
   and posts the result to the client's webhook.
4. Kalaam also polls `GET /v1/batches/{id}/executions`, which picks up anything a webhook missed.

A result counts as sent only when the client answers with a success status. Until then it is retried
every `SINGLE_CALL_SYNC_INTERVAL_MINUTES`, so a client can receive the same result twice and should match
on `voice_call_id`. While the LLM is down, results wait up to 24 hours (`analysis_hold_hours`), then go without an outcome.

## Run it locally

```bash
python -m venv .venv
.venv\Scripts\activate                # bash: source .venv/Scripts/activate
pip install -r requirements-dev.txt
cp .env.example .env                  # set ADMIN_API_KEY and ENCRYPTION_KEY
docker compose up -d postgres         # host port 5433
alembic upgrade head
uvicorn app.main:app --port 8005 --reload
```

API docs: http://localhost:8005/docs. For the console, see [frontend/README.md](frontend/README.md).

Bolna cannot reach `localhost`: leave `TURING_PUBLIC_URL` empty and rely on polling, or point it at a tunnel.

Checks before pushing: `ruff format app/`, `ruff check app/`, `mypy app/`, `pytest`.

## Settings

The server's own settings are in `app/config.py`, with examples in `.env.example`. Each hospital's are in the
database, below.

| Variable | Default | Purpose |
|---|---|---|
| `ADMIN_API_KEY` | required | Key for `/v1/admin/*`, used by the console |
| `ENCRYPTION_KEY` | required | Encrypts each hospital's keys and webhook secret. Changing it makes the stored ones unreadable |
| `DATABASE_URL` | local Postgres on 5433 | Turing's own database |
| `VOICE_ENGINE_BASE_URL` | `https://api.bolna.ai` | Bolna address |
| `VOICE_ENGINE_PAGE_SIZE`, `VOICE_ENGINE_MAX_PAGES` | `1000`, `100` | Reading a campaign's calls from Bolna |
| `TURING_PUBLIC_URL` | unset | Turing's public address, given to Bolna for its webhooks |
| `VOICE_WEBHOOK_ALLOWED_IPS` | empty | Addresses allowed to call `/webhooks/voice` (Bolna: `13.203.39.153`). Empty allows everyone |
| `AGENT_SYNC_INTERVAL_MINUTES` | `15` | Refresh agents and numbers from Bolna. `0` turns it off |
| `SINGLE_CALL_SYNC_INTERVAL_MINUTES` | `5` | Check open single calls and retry unsent results. `0` turns it off |
| `COMPLETION_CONCURRENCY` | `5` | Calls classified and sent at the same time |
| `CLIENT_CONCURRENCY` | `10` | Hospitals whose unsent results are retried at the same time |
| `OPEN_CALLS_PER_PASS` | `200` | Open single calls checked in one pass |
| `CALLS_PER_STATEMENT` | `500` | Calls saved in one database statement |
| `API_KEY_CACHE_TTL_SECONDS` | `60` | How long a revoked key can still work |

To add a hospital, create and approve it in the console; approving shows its first API key once. Its webhook
address, Bolna and LLM keys, caller number, agents and numbers are set there too, not here. Sync the agents
after saving its Bolna key: hospitals can share one Bolna account or have their own.

**Each hospital's settings** are in its row in `clients`, changed with
`PUT /v1/admin/clients/{client_id}/config` (send only what changes) and kept in memory: a change is used at once by the server process that saves it, and within a minute by the others. After a change made by hand in the database, restart Turing. Turing
does not check that a number is sensible.

| Setting | Starts as | Purpose |
|---|---|---|
| `voice_engine_api_key` | none, required | Its Bolna API key. Write-only, as are the other keys: the answer only says whether each is set |
| `voice_engine_timeout_seconds` | `30` | Timeout for Bolna requests |
| `voice_engine_max_attempts`, `voice_engine_retry_delay_seconds` | `3`, `0.5` | Tries of a Bolna read, and the wait before the second (doubles after each) |
| `call_start_hour`, `call_end_hour` | `9`, `20` | Its calling hours, 9 am to 8 pm in the patient's time zone. Set on its agents in Bolna, which moves a call outside them to the next allowed time. A change reaches campaigns already scheduled at the next agent sync. An agent shared by hospitals gets the hours they have in common. Change them here: do not switch them off in Bolna |
| `default_from_number` | none | Caller number when the request has none |
| `validate_agent_variables` | `true` | Reject calls missing a prompt variable |
| `webhook_url`, `webhook_secret` | none | Where results go, and what signs them |
| `analysis_llm_api_key` | none, required | The LLM's API key. Another provider needs its own |
| `google_api_key` | none | Refined transcripts, once it has a transcript language (`PUT /v1/me/transcript-language`). Without it none are made |
| `analysis_max_tokens` | `2048` | Longest answer allowed from Anthropic; a cut-off one leaves the call without an outcome |
| `analysis_llm_provider`, `analysis_llm_model` | `openai`, `gpt-5.6-luna` | The LLM that classifies its calls |
| `analysis_max_attempts`, `analysis_retry_delay_seconds` | `3`, `1` | Tries when the LLM fails, and the wait before the second (doubles after each) |
| `analysis_hold_hours` | `24` | How long a result waits for an LLM that is down |
| `webhook_timeout_seconds` | `10` | How long Kalaam has to accept a result |
| `webhook_max_failures` | `3` | Failures in a row after which it is left until the next pass |
| `results_per_pass` | `200` | Unsent results retried in one pass |
| `no_response_hours` | `72` | How long a call or campaign may go without a result before it is closed as failed; a later result still replaces that |
| `default_workflow_code` | `opd` | When a campaign names no workflow |

## API

Errors always look like `{"error", "message", "detail", "request_id"}`, and every response carries
`X-Request-ID`. Full request and response details are in `/docs`.

| Who | Key | Endpoints |
|---|---|---|
| Kalaam | `X-API-Key` (per client), with the IDs below | `/v1/me`, `/v1/agents`, `/v1/phone-numbers`, `/v1/workflows`, `/v1/batches`, `/v1/calls`, `/v1/analytics`, `/v1/master-data/*`, `/v1/dates/resolve` |
| Console | `X-Admin-Key` | `/v1/admin/*`, including single test calls |
| Bolna | source address | `/webhooks/voice` |
| Monitoring | none | `/health`, `/health/ready` (checks the database) |

Every Kalaam request names who it is for. Without these it is refused:

| ID | Sent as | Rule |
|---|---|---|
| Customer | `X-Customer-Id` | The client's customer ID in the console, the same as its Kalaam's `CLIENT_NAME`. 403 if the key belongs to another customer |
| Centre | `X-Center-Id` | Saved with a campaign |
| Patient | `kalaam_patient_id` on each recipient, `X-Patient-Id` on `/v1/calls/{execution_id}` | Empty (recipient) or `none` (header) when the call is linked to no patient |

A caller number (`from_phone_numbers`) must be one assigned to the client or its default number: 403
`phone_number_not_assigned` otherwise. Without one, the default number is used.

Every result and `/v1/calls/{execution_id}` answer with the same `customer_id`, `center_id` and `patient_id`.

Create and schedule a campaign:

```bash
curl -X POST http://localhost:8005/v1/batches \
  -H "X-API-Key: $KEY" -H "X-Customer-Id: batra" -H "X-Center-Id: $CENTER" -H "Content-Type: application/json" \
  -d '{"agent_id": "<agent_id>", "workflow_code": "opd",
       "recipients": [{"contact_number": "+9199...", "kalaam_patient_id": "<patient id>",
                       "patient_name": "Asha"}]}'

curl -X POST http://localhost:8005/v1/batches/<batch_id>/schedule \
  -H "X-API-Key: $KEY" -H "X-Customer-Id: batra" -H "X-Center-Id: $CENTER" -H "Content-Type: application/json" \
  -d '{"scheduled_at": "2026-07-20T18:30:00+00:00"}'
```

Every recipient field except `contact_number`, `kalaam_patient_id`, `patient_uhid` and `client_ref` is a
prompt variable. Names are case-sensitive and all are
required unless marked optional for that client's agent; `GET /v1/agents/{agent_id}/variables` lists them.

**Client webhook:** results go to the client's webhook address, campaign status changes to `/events` beside
it when that address ends in `/call-completed`. When the client has a secret, the body is signed in
`X-Webhook-Signature: sha256=<hmac>`. Every body carries `customer_id` and
`center_id`, and a call result also `patient_id`. The payloads are built in `app/services/outcome_notifier.py`.

## Database

| Table | Holds |
|---|---|
| `clients` | Each hospital with its settings, and the agents (`agents`) and phone numbers (`phone_numbers`) it may use |
| `client_api_keys` | Its hashed API keys |
| `client_master_data` | Each centre's master data, one row a kind: hospital and centre details with working hours, pathways, task types, outcomes with their reasons, WhatsApp escalation types. Each kind has its own endpoint, `PUT /v1/master-data/{kind}`; Kalaam sends it after a save and all of it once a day. Kept in memory (`client_settings.master_data`). Classification does not use it yet |
| `agent_catalog`, `phone_number_catalog` | Copies of Bolna's agents and numbers |
| `batches`, `calls`, `call_analysis` | Campaigns, calls and their classified outcomes |

The models are in `app/db/models.py`. Every change is an Alembic migration.

## Code

```
app/routers/    endpoints
app/services/   call placement, sync, analysis, sending results, analytics
app/core/       Bolna client, call statuses, prompt variables, recipient CSV, encryption
app/db/         models, sessions, locks that keep two workers from doing the same work
app/schemas/    request and response models
db_rollout/     scripts to run before and after deploying to a customer's database
```

## Deploying

Run the "Deploy to GCP" workflow in GitHub Actions. Follow [db_rollout/README.md](db_rollout/README.md) for
the database steps before and after. In production, set `VOICE_WEBHOOK_ALLOWED_IPS` and serve over HTTPS.
