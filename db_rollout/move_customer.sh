#!/usr/bin/env bash
# Brings ONE customer from the old Turing into the new one, with all its campaigns, calls and settings.
# The new database may be empty or already serve other customers. Read README.md first.
#
# The old database is only read. A copy of it is made on the new server and brought to this version there with
# pre_db_cleanup.sh and post_db_cleanup.sh. The customer's rows are then added to the new database in one
# transaction: all of them, or nothing. The copy is deleted at the end.
#
#   bash db_rollout/move_customer.sh --customer batra --from-db turing_db --db turing_db \
#        --server-env old.env.prod --kalaam-url https://batra.example.com --docker turing-prod-postgres --yes

SCRIPT_NAME="move_customer" SCRIPT_KIND="move"
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
parse_args "$@"
[ -n "$FROM_DB$FROM_DUMP" ] || { usage; die "--from-db or --from-dump is required"; }
[ -z "$FROM_DUMP" ] || [ -f "$FROM_DUMP" ] || die "no such file: $FROM_DUMP"
[[ -z "$KALAAM_URL" || "$KALAAM_URL" =~ ^https?://[A-Za-z0-9.:-]+/?$ ]] || die "--kalaam-url: https:// and the address only"
CUSTOMER="$(printf '%s' "$CUSTOMER" | tr '[:upper:]' '[:lower:]')"
setup
NEW_DB="$DB" COPY_DB="move_${CUSTOMER//-/_}_$(date +%H%M%S)"

on_copy() { DB="$COPY_DB" "$@"; }

run_on() {   # database script [options]: one of the other scripts, unattended
    local database="$1" script="$2" options=(--yes --no-backup --log-dir "$LOG_DIR" --lock-timeout "$LOCK_TIMEOUT"); shift 2
    [ -z "$DOCKER" ] || options+=(--docker "$DOCKER")
    [ -z "$PYTHON" ] || options+=(--python "$PYTHON")
    [ -z "$SERVER_ENV" ] || options+=(--server-env "$SERVER_ENV")
    bash "$ROLLOUT_DIR/$script" --customer "$CUSTOMER" --db "$database" "${options[@]}" "$@" >> "$STEP_LOG" 2>&1
}

drop_copy() {
    DB=postgres sql_value "DROP DATABASE IF EXISTS \"$COPY_DB\" WITH (FORCE)" > /dev/null 2>&1 || note "delete the copy by hand: $COPY_DB"
}

# ── 1. the new database ──────────────────────────────────────────────────────
begin_step "The new database"
sql_value "SELECT 1" > "$STEP_LOG" 2>&1 || fail_step "cannot connect to $NEW_DB"
if table_exists clients && [ "$(sql_value "SELECT count(*) FROM clients WHERE slug = '$CUSTOMER'")" != 0 ]; then
    record "already done - $CUSTOMER is in it"
    print_summary
    exit 0
fi
# The keys already saved were encrypted with the old server's key: with another one the new Turing cannot read them.
new_key="${ENCRYPTION_KEY:-}" old_key=""
if [ -z "$new_key" ] && [ -f "$REPO_DIR/.env.prod" ]; then new_key="$(env_file_value "$REPO_DIR/.env.prod" ENCRYPTION_KEY)"; fi
if [ -n "$SERVER_ENV" ]; then old_key="$(env_file_value "$SERVER_ENV" ENCRYPTION_KEY)"; fi
if [ -n "$old_key" ] && [ -n "$new_key" ] && [ "$old_key" != "$new_key" ]; then
    fail_step "ENCRYPTION_KEY is not the old server's: give the new Turing the same key"
fi
export ENCRYPTION_KEY="${new_key:-$old_key}"
if table_exists clients; then
    record "has: $(sql_value "SELECT coalesce(string_agg(name, ', ' ORDER BY name), 'no customer yet') FROM clients")"
elif [ "$(sql_value "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")" = 0 ]; then
    note "empty: making this version's tables"
    run_on "$NEW_DB" pre_db_cleanup.sh || fail_step
    run_on "$NEW_DB" post_db_cleanup.sh --delete-old-data || fail_step
    record "APPLIED: this version's tables made"
else
    fail_step "$NEW_DB is not a Turing database"
fi

# ── 2. a copy of the old database ────────────────────────────────────────────
begin_step "A copy of the old database"
confirm "Copy the old database to $COPY_DB on this server? The old one is only read" || stop_by_answer
trap 'drop_copy; flush_output' EXIT
DB=postgres sql_value "CREATE DATABASE \"$COPY_DB\" TEMPLATE template0" >> "$STEP_LOG" 2>&1 || fail_step
restore() { pg_run pg_restore -U "$PGUSER" -d "$COPY_DB" --no-owner --no-privileges --no-comments --exit-on-error; }
if [ -n "$FROM_DUMP" ]; then
    restore < "$FROM_DUMP" >> "$STEP_LOG" 2>&1 || fail_step
else
    PGPASSWORD="${OLD_PGPASSWORD:-$PGPASSWORD}" pg_run pg_dump -h "${OLD_PGHOST:-$PGHOST}" -p "${OLD_PGPORT:-$PGPORT}" \
        -U "${OLD_PGUSER:-$PGUSER}" -Fc -d "$FROM_DB" < /dev/null 2>> "$STEP_LOG" | restore >> "$STEP_LOG" 2>&1 || fail_step
fi
on_copy table_exists clients || fail_step "it is not a Turing database"
record "made: $(on_copy sql_value "SELECT count(*) || ' customers, ' || (SELECT count(*) FROM calls) || ' calls' FROM clients")"

# ── 3. the customer in it ────────────────────────────────────────────────────
begin_step "The customer in the old Turing"
on_copy find_client "$CUSTOMER" || fail_step "no single client is $CUSTOMER. Set its customer ID in the old console"
[ "$(on_copy sql_value "SELECT status FROM clients WHERE id = '$CLIENT_ID'")" = suspended ] \
    || fail_step "$CLIENT_NAME still works there: suspend it in the old console, so no call is made twice, then run this again"
record "$CLIENT_NAME, suspended there"

# ── 4. this version's tables and settings ────────────────────────────────────
begin_step "The copy brought to this version"
# Only the old Turing's request log: post_db_cleanup.sh takes its newest line as the old version still running.
on_copy psql_cmd -q -v id="$CLIENT_ID" -f - >> "$STEP_LOG" 2>&1 <<'SQL' || fail_step
SELECT to_regclass('public.request_logs') IS NOT NULL AS has_log \gset
\if :has_log
TRUNCATE request_logs;
\endif
UPDATE clients SET status = 'active' WHERE id = :'id';
SQL
run_on "$COPY_DB" pre_db_cleanup.sh || fail_step
run_on "$COPY_DB" post_db_cleanup.sh --delete-old-data || fail_step
[ "$(on_copy sql_value "SELECT version_num FROM alembic_version")" = "$(sql_value "SELECT version_num FROM alembic_version")" ] \
    || fail_step "$NEW_DB is at another version: run pre_db_cleanup.sh and post_db_cleanup.sh on it first"
if [ -n "$KALAAM_URL" ]; then
    on_copy sql_value "UPDATE client_config SET webhook_url = regexp_replace(webhook_url, '^https?://[^/]+', '${KALAAM_URL%/}')
                        WHERE client_id = '$CLIENT_ID' AND webhook_url <> ''" >> "$STEP_LOG" 2>&1 || fail_step
fi
record "done; call results go to $(on_copy sql_value "SELECT coalesce(nullif(webhook_url, ''), 'no address: set it in the console') FROM client_config WHERE client_id = '$CLIENT_ID'"), calls allowed $(on_copy sql_value "SELECT call_start_hour || ':00-' || call_end_hour || ':00' FROM client_config WHERE client_id = '$CLIENT_ID'")"

# ── 5. into the new database ─────────────────────────────────────────────────
if [ "$(sql_value "SELECT count(*) FROM clients")" != 0 ]; then backup_step; fi
begin_step "The customer's rows added to the new database"
{
    cat <<'SQL'
CREATE SCHEMA rollout_move;
CREATE TABLE rollout_move.target (tbl text, col text);
CREATE TABLE rollout_move.rows_of (tbl text PRIMARY KEY, cond text NOT NULL, shared boolean NOT NULL DEFAULT false, before_sql text);
CREATE TABLE rollout_move.ignored (tbl text PRIMARY KEY);
COPY rollout_move.target FROM STDIN;
SQL
    psql_cmd -q -c "COPY (SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public') TO STDOUT" < /dev/null
    cat <<'SQL'
\.
INSERT INTO rollout_move.rows_of (tbl, cond, shared, before_sql) VALUES
    ('clients', format('id = %L', :'id'), false, NULL),
    -- Bolna's agents and numbers are one list for all customers: only the ones this customer uses or used
    ('agent_catalog', format('voice_agent_id IN (SELECT voice_agent_id FROM public.client_agent_config WHERE client_id = %1$L
        UNION SELECT agent_id FROM public.batches WHERE client_id = %1$L UNION SELECT agent_id FROM public.calls WHERE client_id = %1$L)', :'id'), true, NULL),
    ('phone_number_catalog', format('id IN (SELECT phone_number_id FROM public.client_phone_numbers WHERE client_id = %L)', :'id'), true, NULL),
    -- a number already in the new list has another id there
    ('client_phone_numbers', format('client_id = %L', :'id'), false,
     'UPDATE in_client_phone_numbers c SET phone_number_id = there.id
        FROM in_phone_number_catalog n JOIN public.phone_number_catalog there USING (phone_number) WHERE n.id = c.phone_number_id;');
INSERT INTO rollout_move.ignored VALUES ('alembic_version');
SQL
} | on_copy psql_cmd -q -v id="$CLIENT_ID" -f - > "$STEP_LOG" 2>&1 || fail_step
on_copy psql_cmd -q -f - < "$ROLLOUT_DIR/lib/one_customer_rows.sql" 2>> "$STEP_LOG" \
    | psql_cmd -q -f - >> "$STEP_LOG" 2>&1 || fail_step "nothing was added to $NEW_DB"
behind="$(on_copy sql_value "SELECT string_agg(what, ', ' ORDER BY what) FROM rollout_move.left_behind")"
[ -z "$behind" ] || record "LOOK: the new version has no place for $behind. It stays in the old database"
[ "$(sql_value "SELECT count(*) FROM clients WHERE id = '$CLIENT_ID' AND slug = '$CUSTOMER' AND status = 'active'")" = 1 ] \
    || fail_step "$CUSTOMER is not in $NEW_DB"
record "APPLIED: $CLIENT_NAME with $(sql_value "SELECT count(*) FROM batches WHERE client_id = '$CLIENT_ID'") campaigns and $(sql_value "SELECT count(*) FROM calls WHERE client_id = '$CLIENT_ID'") calls"

print_summary
printf '\nNext: in Bolna, the customer'"'"'s agents must send their results to this Turing; then sync the agents in the console (README.md).\n'
