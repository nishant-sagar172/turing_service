#!/usr/bin/env bash
# Turing's database AFTER the new version is deployed and running: fills in what the new version
# needs from old data, then deletes what it no longer uses. Read README.md first.
#
#   bash db_rollout/post_db_cleanup.sh --customer batra --db turing_db --docker turing-prod-postgres

SCRIPT_NAME="post_db_cleanup" SCRIPT_KIND="post"
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
parse_args "$@"
setup
confirm_database

column_exists clients voice_engine_api_key_enc || die "pre_db_cleanup.sh has not been run on $DB: run it and deploy first"

# ── 2026-12-28: data nothing uses ─────────────────────────────────────────

begin_step "The new version is running"
if ! table_exists request_logs; then
    record "already done - the old request log is gone"
elif [ "$(sql_value "SELECT count(*) FROM request_logs WHERE created_at > now() - interval '3 minutes'")" != 0 ]; then
    # Only the old version writes here, at least at every health check.
    fail_step "the old version wrote to this database in the last 3 minutes; deploy first, or wait 3 minutes after deploying"
else
    record "yes - the old version has stopped writing"
fi

begin_step "Every client has its settings"
# The old version can still add a client between the pre script and the deploy.
if ! table_exists client_config \
    || [ "$(sql_value "SELECT count(*) FROM clients WHERE voice_engine_api_key_enc IS NULL")" = 0 ]; then
    record "already done"
else
    load_ai_model
    run_sql_step 2026-12-30_late_clients_settings.sql -v provider="$LLM_PROVIDER" -v model="$LLM_MODEL"
fi

client_keys_step

if column_exists calls raw_payload || table_exists client_config; then backup_step; fi

begin_step "Delete the data nothing uses"
if ! column_exists calls raw_payload; then
    record "already done"
else
    run_sql_step 2026-12-28_unused_data_dropped.sql
fi

begin_step "Remove indexes no search uses"
if [ "$(sql_value "SELECT count(*) FROM pg_indexes WHERE schemaname = 'public' AND indexname IN
                   ('ix_calls_contact_number', 'ix_calls_patient_ref', 'ix_calls_client_ref',
                    'ix_call_analysis_call_id', 'ix_call_analysis_agent_id', 'ix_call_analysis_workflow_code')")" = 0 ]; then
    record "already done"
else
    run_sql_step 2026-12-28_unused_indexes_dropped.sql
fi

# ── 2026-12-29: columns written but never read ─────────────────────────────

begin_step "Remove columns nothing reads"
if ! column_exists calls voice_created_at; then
    record "already done"
else
    run_sql_step 2026-12-29_unread_columns_dropped.sql
fi

# ── 2026-12-30: a client's settings, agents and phone numbers are on its own row ──

begin_step "Remove the tables merged into clients"
if ! table_exists client_config; then
    record "already done"
else
    run_sql_step 2026-12-30_client_tables_dropped.sql
fi

# ── steps for a later rollout, to run after deploying, go here ───────────────

print_summary
