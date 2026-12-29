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

column_exists client_config voice_engine_api_key_enc || die "pre_db_cleanup.sh has not been run on $DB: run it and deploy first"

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
# The old version can still add a client without them between the pre script and the deploy.
if [ "$(sql_value "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'client_config'
                   AND column_name IN ('analysis_llm_provider', 'analysis_llm_model', 'default_workflow_code') AND is_nullable = 'YES'")" = 0 ] \
    && [ "$(sql_value "SELECT count(*) FROM clients c WHERE NOT EXISTS (SELECT 1 FROM client_config s WHERE s.client_id = c.id)")" = 0 ]; then
    record "already done"
else
    if [ "$(sql_value "SELECT count(*) FROM clients c LEFT JOIN client_config s ON s.client_id = c.id
                       WHERE s.analysis_llm_provider IS NULL OR s.analysis_llm_model IS NULL")" != 0 ]; then
        load_ai_model
    fi
    run_sql_step 2026-12-28_customer_settings_complete.sql -v provider="${LLM_PROVIDER:-openai}" -v model="${LLM_MODEL:-}"
fi

client_keys_step

begin_step "Plain webhook secrets removed"
if ! column_exists client_config webhook_secret; then
    record "already done"
else
    run_sql_step 2026-12-28_plain_webhook_secret_dropped.sql
fi

begin_step "Extra prompt text column removed"
if ! column_exists client_config analysis_prompt_hint; then
    record "already done"
else
    run_sql_step 2026-12-28_extra_prompt_text_dropped.sql
fi

if ! column_exists calls raw_payload; then
    begin_step "Delete the data nothing uses"
    record "already done"
else
    backup_step
    begin_step "Delete the data nothing uses"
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

begin_step "Remove the age limit on sending results"
if ! column_exists client_config results_lookback_days; then
    record "already done"
else
    run_sql_step 2026-12-29_results_lookback_dropped.sql
fi

# ── steps for a later rollout, to run after deploying, go here ───────────────

print_summary
