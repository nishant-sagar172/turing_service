# db_rollout: Turing's database, before and after a deploy

The same two scripts serve every customer, existing and new. Every step checks the database first
and skips what is already done, so both are safe to run again. Run them on a copy of production first.

| File | What it does |
|---|---|
| `pre_db_cleanup.sh` | Before deploying: backup, the Alembic migrations (on an empty database they create everything), then each client's own settings |
| `post_db_cleanup.sh` | After deploying: fills in what the new version needs from old data, takes a backup, then deletes what is no longer used |
| `move_customer.sh` | Brings one customer from the old Turing's database into the new one. Runs the two scripts above itself |
| `lib/one_customer_rows.sql` | Which rows are the customer's; the same file as the WhatsApp service's |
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

## A customer moves to the new server

The new Turing has its own server and database. Customers move one at a time; the others stay on the old Turing.

1. Let its running campaigns finish. Stop its old Kalaam, and start the new one.
2. **Suspend the customer in the old console.** The script stops if it still works there.
3. On the new server:

       bash db_rollout/move_customer.sh --customer batra --from-db turing_db --db turing_db \
            --server-env <the old server's .env.prod> --kalaam-url https://<its new Kalaam> \
            --docker turing-prod-postgres --yes

   The old database is reached with `OLD_PGHOST`, `OLD_PGPORT`, `OLD_PGUSER` and `OLD_PGPASSWORD`, and only read. If it cannot be
   reached, take a dump there (`pg_dump -Fc`) and give it with `--from-dump`.
4. In Bolna, have the customer's agents send their results to the new Turing (`/webhooks/voice`). An agent also used by a customer
   still on the old Turing needs a copy of its own first: an agent has one address.
5. In the new console: sync the agents, and check one real call from Kalaam to its result.

The script copies the old database to the new server, runs the pre and post scripts on the copy, adds the customer's rows to
the new database, all or none, and deletes the copy. It makes the tables if the new database is empty, takes a backup if it
already has customers, and leaves those as they are. It can be run again: a customer already there is skipped.

- `ENCRYPTION_KEY` must be the old server's, or the customer's saved keys cannot be read. The script checks.
- **Going back:** the old database still has the customer as it was: reactivate it there, suspend it here, and change the
  address in Bolna back. Calls made since the move are only in the new database.
- **Adding a table** with neither `client_id` nor a link to one that has: say in `move_customer.sh` whose rows it holds, or the script stops.

## Existing customer, on the same server

The scripts read the database and do what it needs, asking only whether it is the right database (`--yes`: nothing):

    bash db_rollout/pre_db_cleanup.sh  --customer batra --db turing_db --docker turing-prod-postgres --yes
    # deploy, wait 3 minutes
    bash db_rollout/post_db_cleanup.sh --customer batra --db turing_db --docker turing-prod-postgres --yes

### 1. Rehearse on a copy (optional, same scripts)

1. Dump production (`pg_dump -Fc`) and restore it into a new database, for example `batra_rehearsal`.
2. `bash db_rollout/pre_db_cleanup.sh --customer batra --db batra_rehearsal --docker <container>`
3. Start this version on the copy. **Use a dead `VOICE_ENGINE_BASE_URL`, set `AGENT_SYNC_INTERVAL_MINUTES`
   and `SINGLE_CALL_SYNC_INTERVAL_MINUTES` to 0, and clear `clients.webhook_url` in the copy**, so
   the test cannot call patients or send results to the live Kalaam. It needs the same `ENCRYPTION_KEY`.
4. `bash db_rollout/post_db_cleanup.sh --customer batra --db batra_rehearsal --docker <container>`
5. Check the console: clients, campaigns, calls, a call's details, analytics. Keep both summaries:
   production should show the same steps.
6. Delete the copy and its backups.

### 2. Production

1. Run `pre_db_cleanup.sh` in the server's checkout, where `.env.prod` is (container `turing-prod-postgres`, database `turing_db`).
2. Deploy. The GitHub deploy also takes a backup and runs the migrations; it finds them already done.
3. Check the console (the Dashboard tries every client's Bolna key), sync the agents, and check one real call from Kalaam to its result.
4. Wait 3 minutes, then run `post_db_cleanup.sh`. It takes a backup and deletes what is no longer used.
   Between the pre script and the deploy, do not change a client's settings, agents or phone numbers in the console:
   the pre script has already copied them to where the new version reads them. If a step about the clients' settings or keys says
   `APPLIED`, restart Turing: it keeps them in memory.
5. Do it soon after the deploy: until then, a client that has old request log rows cannot be deleted in
   the console.
6. On each customer's Kalaam server, once it is updated too: `python db_rollout/master_data_script.py --apply` sends its
   master data here. Without it, that Kalaam sends it the next night.

**Going back:** before the post script, redeploy the previous version (the new columns and customer IDs do not
affect it; settings changed since the deploy are not in it). After it, the previous version needs its backup restored, and calls made since are lost.

## New customer

- **On an existing Turing:** no database work. Do steps 3 and 4 only; nothing is copied from the other clients.
- **On its own Turing:**
  1. Create an empty database, run `pre_db_cleanup.sh`, and deploy.
  2. Run `post_db_cleanup.sh`: the migrations still create the unused columns, and this drops them.
  3. In the console: add the client with its customer ID (the `CLIENT_NAME` of its Kalaam), approve it, set its
     Bolna, AI and (for refined transcripts) Google keys and caller number, sync the agents and phone numbers and assign its own, and set its webhook URL and secret. Give Kalaam the API key and the same webhook secret.
     Its other settings start as listed in Turing's README; change them there or in kalaam-console.
  4. On the customer's Kalaam server: `python db_rollout/master_data_script.py --apply` sends its master data here.

## What the steps do

| Script | Step | Added |
|---|---|---|
| pre | Migrations `0024` to `0027`: `batches.center_id` and `calls.patient_id`, Kalaam's IDs, empty for old rows; every client's own settings in `client_config` (AI model, retries, limits, time limits), with the values used until now. A client with no AI model gets `LLM_PROVIDER` and `LLM_MODEL` of `.env.prod`, else `openai` and its provider's default model (`gpt-5.6-luna`, or `claude-haiku-4-5-20251001` for Anthropic); new, empty table `client_setup_lists`, filled by each customer's Kalaam | 2026-12-28 |
| pre | Migration `0028`: each client's own Bolna key, time limits and retries, prompt variable check, longest AI answer and encrypted webhook secret in `client_config`; the Bolna account of each agent and phone number, filled by the next sync | 2026-12-28 |
| pre | Migration `0029`: `client_setup_lists` also holds each centre's pathways, WhatsApp escalation types and its hospital and centre details with working hours, empty until its Kalaam sends them | 2026-12-29 |
| pre | Migration `0035`: `client_setup_lists` becomes `client_master_data`, one row for each kind, so each is sent and kept on its own. Empty until the customer's Kalaam sends it | 2026-12-30 |
| pre | Migration `0036`: each client's settings, agents and phone numbers are copied to its own row in `clients`, from `client_config`, `client_agent_config` and `client_phone_numbers` | 2026-12-30 |
| pre | Migration `0030`: each client's own Google key in `client_config` | 2026-12-29 |
| pre | Migration `0032`: each client's calling hours in `client_config`, 9 am to 8 pm to start with, and the hours each agent has in Bolna | 2026-12-29 |
| pre | Calling hours: a client whose agents already have hours in Bolna keeps them (the hours they have in common), read from `agent_catalog.snapshot`. Check the hours it prints; change them in the console | 2026-12-29 |
| pre | Migration `0033`: `call_analysis.agent_id` may be empty; the new version no longer fills it | 2026-12-29 |
| pre | Migration `0034`: `client_config.no_response_hours`, 72 to start with: how long a call or campaign may go without a result before it is closed as failed. Calls and campaigns still open after the client's `results_lookback_days` (7) are closed now, and its Kalaam is told; older finished results that were never sent stay unsent | 2026-12-29 |
| pre | Migration `0031`: `calls.ended_at`, when the call ended, empty for old calls | 2026-12-29 |
| pre and post | Every client has its own keys and call settings: clients without a Bolna key get the server's, encrypted, with its AI key for their provider if they have none that works, its caller number if they have none, and their webhook secret encrypted, and the server's Google key for refined transcripts if it has one. Stops if another key is missing | 2026-12-28 |
| pre | Check: caller numbers used in the last 90 days that are neither assigned to the client nor its default. The new version refuses them; assign them in the console. Nothing is changed | 2026-12-29 |
| pre | Customer ID: the client gets the `CLIENT_NAME` of its Kalaam as its ID (`clients.slug`). It finds the client by its ID or name ("Batra Hospital" for `batra`); without `--yes` it asks. If no single client fits, the script does the rest and ends with an error | 2026-12-28 |
| pre | Migration `0037`: `call_analysis.setup_choice`, the task type, outcome and reason the AI chose from the centre's own Kalaam lists, empty for old calls | 2027-01-02 |
| post | Every client has its settings: fills in a client the old version added after the pre script, with its agents and phone numbers | 2026-12-30 |
| post | Deleted: `batches.recipients_snapshot`, `calls.raw_payload`, `call_analysis.raw_llm_response`, `agent_catalog.snapshot`, `phone_number_catalog.snapshot`, `clients.approved_by`, `agent_catalog.first_seen_at`, `calls.cost_cents`, `batches.mode`, `batches.retry_config`, `client_api_keys.expires_at`, tables `request_logs` and `agent_drift_events` | 2026-12-28 |
| post | Six indexes no search uses are removed from `calls` and `call_analysis`; no data is touched | 2026-12-28 |
| post | Deleted: what was saved and never read, `calls.voice_created_at` and `call_analysis.agent_id`, `batch_id`, `created_at` and `updated_at` (the call has its agent and campaign, `analyzed_at` the time), without asking | 2026-12-29 |
| post | Deleted: the tables `client_config`, `client_agent_config` and `client_phone_numbers`, now on the client's row. What the new version does not use goes with them: the plain webhook secrets, the extra prompt text, `visible_fields` and `results_lookback_days` | 2026-12-30 |

By hand, not in the scripts, where they exist:

- In the server's `.env.prod`, after deploying, remove `LLM_PROVIDER` and `LLM_MODEL` (each client has its own now),
  `KALAAM_READONLY_DATABASE_URL`, `SQL_AGENT_*`,
  `TURING_REDIS_PASSWORD`, `CONSOLE_PUBLIC_URL`, `CLAIM_LINK_TTL_HOURS` and `REGISTER_RATE_LIMIT_PER_HOUR`.
- In the same file, only after the post script: `VOICE_ENGINE_API_KEY`, `VOICE_ENGINE_TIMEOUT_SECONDS`,
  `VOICE_ENGINE_MAX_ATTEMPTS`, `VOICE_ENGINE_RETRY_DELAY_SECONDS`, `VOICE_DEFAULT_FROM_NUMBER`, `VALIDATE_AGENT_VARIABLES`,
  `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and `GOOGLE_API_KEY`. Each client has its own now. `ENCRYPTION_KEY`
  stays.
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
