# db_rollout: Turing's database, before and after a deploy

The same two scripts serve every customer, existing and new. Every step checks the database first
and skips what is already done, so both are safe to run again. Run them on a copy of production first.

| File | What it does |
|---|---|
| `pre_db_cleanup.sh` | Before deploying: backup, the Alembic migrations (on an empty database they create everything), then each client's own settings |
| `post_db_cleanup.sh` | After deploying: fills in what the new version needs from old data, takes a backup, then deletes what is no longer used |
| `lib/server_settings_to_clients.py` | Copies the server's keys and call settings to each client; both scripts run it |
| `sql/` | The SQL the post script runs |
| `lib/common.sh` | Shared by both scripts |

**One Turing can serve several customers.** Run the post script once per Turing database. Run the pre
script once for each customer in it (after the first time only the Customer ID step does anything). The
first question shows which clients the database holds.

**Every Kalaam on this Turing must be updated first.** This version refuses a Kalaam that does not send its
customer, centre and patient IDs, and the updated Kalaam also works with the Turing before it. Results the
old Turing sends to an updated Kalaam are refused; Kalaam reads those calls itself every 10 minutes.

## What you need

- bash (Linux, macOS, or Git Bash on Windows) and a checkout of the version being deployed.
- `--docker <Postgres container>`: nothing else to install. Or, without it, the PostgreSQL 17 client and
  Turing's `.venv`, with `PGHOST` and `PGPORT` set.
- `ENCRYPTION_KEY` in the server's `.env.prod`: it encrypts each client's keys, and the pre script stops without
  it. If there is none, make one, add it there and keep a copy somewhere safe:
  `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
- The server's keys, until the post script has run: both scripts read them from `.env.prod` beside the checkout,
  or from the shell when set there.
- The database password in `PGPASSWORD`, or type it when asked. `PGUSER` if it is not `turing`.

## Existing customer

### 1. Rehearse on a copy

1. Dump production (`pg_dump -Fc`) and restore it into a new database, for example `batra_rehearsal`.
2. `bash db_rollout/pre_db_cleanup.sh --customer batra --db batra_rehearsal --docker <container>`
3. Start this version on the copy. **Use a dead `VOICE_ENGINE_BASE_URL`, set `AGENT_SYNC_INTERVAL_MINUTES`
   and `SINGLE_CALL_SYNC_INTERVAL_MINUTES` to 0, and clear `client_config.webhook_url` in the copy**, so
   the test cannot call patients or send results to the live Kalaam. It needs the same `ENCRYPTION_KEY`.
4. `bash db_rollout/post_db_cleanup.sh --customer batra --db batra_rehearsal --docker <container>`
5. Check the console: clients, campaigns, calls, a call's details, analytics. Keep both summaries:
   production should show the same steps.
6. Delete the copy and its backups.

### 2. Production

1. Run `pre_db_cleanup.sh` in the server's checkout, where `.env.prod` is (container `turing-prod-postgres`, database `turing_db`).
2. Deploy. The GitHub deploy also takes a backup and runs the migrations; it finds them already done.
3. Check the console (the Dashboard tries every client's Bolna key), sync the agents, and check one real call from Kalaam to its result.
4. Wait 3 minutes, then run `post_db_cleanup.sh`. It shows what it will delete and asks. `--yes` does not
   cover this question; `--delete-old-data` does.
   Do not change a client's webhook secret between the two scripts.
5. Do it soon after the deploy: until then, a client that has old request log rows cannot be deleted in
   the console.

**Going back:** before the post script, redeploy the previous version (the new columns and customer IDs do not
affect it). After it, the previous version needs its backup restored, and calls made since are lost.

## New customer

- **On an existing Turing:** no database work. Do step 3 only; nothing is copied from the other clients.
- **On its own Turing:**
  1. Create an empty database, run `pre_db_cleanup.sh`, and deploy.
  2. Run `post_db_cleanup.sh`: the migrations still create the unused columns, and this drops them.
  3. In the console: add the client with its customer ID (the `CLIENT_NAME` of its Kalaam), approve it, set its
     Bolna and AI keys and caller number, sync the agents and phone numbers and assign its own, and set its webhook URL and secret. Give Kalaam the API key and the same webhook secret.
     Its other settings start as listed in Turing's README; change them there or in kalaam-console.

## What the steps do

| Script | Step | Added |
|---|---|---|
| pre | Migrations `0024` to `0027`: `calls.voice_created_at`, the provider's time for the call; `batches.center_id` and `calls.patient_id`, Kalaam's IDs, empty for old rows; every client's own settings in `client_config` (AI model, retries, limits, time limits), with the values used until now. A client with no AI model gets `LLM_PROVIDER` and `LLM_MODEL` of `.env.prod`, else `openai` and its provider's default model (`gpt-5.6-luna`, or `claude-haiku-4-5-20251001` for Anthropic); new, empty table `client_setup_lists`, filled by each customer's Kalaam | 2026-12-28 |
| pre | Migration `0028`: each client's own Bolna key, time limits and retries, prompt variable check, longest AI answer and encrypted webhook secret in `client_config`; the Bolna account of each agent and phone number, filled by the next sync | 2026-12-28 |
| pre and post | Every client has its own keys and call settings: clients without a Bolna key get the server's, encrypted, with its AI key for their provider if they have none that works, its caller number if they have none, and their webhook secret encrypted. Stops if a key is missing | 2026-12-28 |
| post | Deleted: the plain webhook secrets (`client_config.webhook_secret`), without asking | 2026-12-28 |
| pre | Customer ID: the client gets the `CLIENT_NAME` of its Kalaam as its ID (`clients.slug`); it asks which client | 2026-12-28 |
| post | Every client has its settings: fills in a client the old version added after the pre script | 2026-12-28 |
| post | Deleted: the extra prompt text (`client_config.analysis_prompt_hint`), without asking | 2026-12-28 |
| post | Old calls get `voice_created_at` from their raw record; `updated_at` is left as it is | 2026-12-28 |
| post | Deleted: `batches.recipients_snapshot`, `calls.raw_payload`, `call_analysis.raw_llm_response`, `agent_catalog.snapshot`, `phone_number_catalog.snapshot`, `clients.approved_by`, `client_config.visible_fields`, `agent_catalog.first_seen_at`, `calls.cost_cents`, `batches.mode`, `batches.retry_config`, `client_api_keys.expires_at`, tables `request_logs` and `agent_drift_events` | 2026-12-28 |
| post | Six indexes no search uses are removed from `calls` and `call_analysis`; no data is touched | 2026-12-28 |

By hand, not in the scripts, where they exist:

- In the server's `.env.prod`, after deploying, remove `LLM_PROVIDER` and `LLM_MODEL` (each client has its own now),
  `KALAAM_READONLY_DATABASE_URL`, `SQL_AGENT_*`,
  `TURING_REDIS_PASSWORD`, `CONSOLE_PUBLIC_URL`, `CLAIM_LINK_TTL_HOURS` and `REGISTER_RATE_LIMIT_PER_HOUR`.
- In the same file, only after the post script: `VOICE_ENGINE_API_KEY`, `VOICE_ENGINE_TIMEOUT_SECONDS`,
  `VOICE_ENGINE_MAX_ATTEMPTS`, `VOICE_ENGINE_RETRY_DELAY_SECONDS`, `VOICE_DEFAULT_FROM_NUMBER`, `VALIDATE_AGENT_VARIABLES`,
  `OPENAI_API_KEY` and `ANTHROPIC_API_KEY`. Each client has its own now. `ENCRYPTION_KEY`
  and `GOOGLE_API_KEY` (refined transcripts) stay.
- After deploying, remove the Redis container nothing uses any more: `docker rm -f turing-prod-redis`.
- Drop the `sql_agent_readonly` login from Kalaam's database.

## Adding a step

- A new table or column: an Alembic migration. The pre script picks it up.
- Filling in old data or deleting: `sql/<date>_<what>.sql` and a step at the end of the post script.
  Never delete in a migration: the GitHub deploy runs migrations without asking, while the old
  version is still running.
- Add a row to the table above.

`logs/` and `backups/` are created here and not committed. **Backups hold patient data:** delete them once
the deploy is settled.
