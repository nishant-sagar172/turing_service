#!/usr/bin/env bash
# Turing's database BEFORE deploying a new version: backup, then the migrations.
# The same script for an existing customer and a new one (an empty database). Read README.md first.
#
#   bash db_rollout/pre_db_cleanup.sh --customer batra --db turing_db --docker turing-prod-postgres

SCRIPT_NAME="pre_db_cleanup" SCRIPT_KIND="pre"
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
parse_args "$@"
setup
confirm_database

if table_exists clients; then
    backup_step
else
    begin_step "Backup"
    record "not needed - new database"
fi

begin_step "Migrations"
if [ -n "$DOCKER" ]; then
    note "building the migrations from this checkout (the first time takes a few minutes)"
    docker build -q -t "$MIGRATE_IMAGE" "$REPO_DIR" > "$STEP_LOG" 2>&1 || fail_step
fi
head="$(alembic_run heads 2>> "$STEP_LOG" | awk 'NF { print $1; exit }' | tr -d '\r')" || fail_step
[ -n "$head" ] || fail_step "no migrations found"
current="none"
if table_exists alembic_version; then current="$(sql_value "SELECT version_num FROM alembic_version")"; fi
if [ "$current" = "$head" ]; then
    record "already done - at $head"
else
    note "from: $current"
    note "to:   $head"
    if table_exists clients && ! column_exists client_config analysis_max_attempts \
        && [ "$(sql_value "SELECT count(*) FROM clients")" != 0 ]; then
        load_ai_model
    fi
    confirm "Apply the migrations?" || stop_by_answer
    alembic_run upgrade head >> "$STEP_LOG" 2>&1 || fail_step
    [ "$(sql_value "SELECT version_num FROM alembic_version")" = "$head" ] || fail_step "the database is not at $head"
    record "APPLIED: $current -> $head"
fi

begin_step "Customer ID"
# Kalaam names itself by its CLIENT_NAME on every request; the client here must have the same ID.
customer_id="$(printf '%s' "$CUSTOMER" | tr '[:upper:]' '[:lower:]')"
if [ "$(sql_value "SELECT count(*) FROM clients WHERE slug = '$customer_id'")" = 1 ]; then
    record "already done - a client has the ID $customer_id"
elif [ "$(sql_value "SELECT count(*) FROM clients")" = 0 ]; then
    record "no clients yet - add this one with the customer ID $customer_id"
else
    answer=""
    if [ "$YES" != 1 ]; then
        while IFS='|' read -r id slug name; do
            if ask "Is \"$name\" (ID now: $slug) the customer whose Kalaam has CLIENT_NAME=$customer_id?"; then
                sql_value "UPDATE clients SET slug = '$customer_id' WHERE id = '$id'" >> "$STEP_LOG" || fail_step
                answer="APPLIED: $name has the ID $customer_id (was $slug)"
                break
            fi
        done <<< "$(sql_value "SELECT id || '|' || slug || '|' || name FROM clients ORDER BY name")"
    fi
    record "${answer:-NOT SET: no client has the ID $customer_id, so its Kalaam will be refused. Set it in the console}"
fi

# ── steps for a later rollout, to run before deploying, go here ──────────────

print_summary
printf '\nNext: deploy this version, then run post_db_cleanup.sh.\n'
