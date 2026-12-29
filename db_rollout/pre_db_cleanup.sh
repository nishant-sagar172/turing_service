#!/usr/bin/env bash
# Turing's database BEFORE deploying a new version: backup, the migrations, each client's own settings.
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
build_image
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
    if find_client "$customer_id" \
        && confirm "Is \"$CLIENT_NAME\" (ID now: $CLIENT_SLUG) the customer whose Kalaam has CLIENT_NAME=$customer_id?"; then
        sql_value "UPDATE clients SET slug = '$customer_id' WHERE id = '$CLIENT_ID'" >> "$STEP_LOG" || fail_step
        answer="APPLIED: $CLIENT_NAME has the ID $customer_id (was $CLIENT_SLUG)"
    fi
    if [ -z "$answer" ] && [ "$YES" != 1 ]; then
        while IFS='|' read -r id slug name; do
            if ask "Is \"$name\" (ID now: $slug) the customer whose Kalaam has CLIENT_NAME=$customer_id?"; then
                sql_value "UPDATE clients SET slug = '$customer_id' WHERE id = '$id'" >> "$STEP_LOG" || fail_step
                answer="APPLIED: $name has the ID $customer_id (was $slug)"
                break
            fi
        done <<< "$(sql_value "SELECT id || '|' || slug || '|' || name FROM clients ORDER BY name")"
    fi
    [ -n "$answer" ] || CUSTOMER_NOT_FOUND=1
    record "${answer:-NOT SET: no single client is $customer_id, so its Kalaam will be refused. Set its customer ID in the console}"
fi

client_keys_step

begin_step "Calling hours"
# The copy is dropped by the post script; without it, the hours are already set.
if column_exists agent_catalog snapshot; then
    run_sql_step 2026-12-29_calling_hours_kept.sql
else
    record "already done"
fi

begin_step "Caller numbers"
# The new version refuses a campaign whose caller number is neither assigned to its client nor the client's default.
refused="$(sql_value "
    SELECT string_agg(slug || ': ' || number, ', ' ORDER BY slug, number) FROM (
        SELECT DISTINCT c.slug, b.from_number AS number
          FROM batches b JOIN clients c ON c.id = b.client_id LEFT JOIN client_config s ON s.client_id = c.id
         WHERE b.from_number <> '' AND b.created_at > now() - interval '90 days'
           AND regexp_replace(b.from_number, '\\D', '', 'g') <> regexp_replace(coalesce(s.default_from_number, ''), '\\D', '', 'g')
           AND NOT EXISTS (SELECT 1 FROM client_phone_numbers a JOIN phone_number_catalog p ON p.id = a.phone_number_id
                            WHERE a.client_id = c.id AND p.is_present
                              AND regexp_replace(p.phone_number, '\\D', '', 'g') = regexp_replace(b.from_number, '\\D', '', 'g'))
    ) used")"
if [ -n "$refused" ]; then
    record "LOOK: used in the last 90 days but not assigned, so refused from now on - $refused. Assign them in the console"
else
    record "OK: every number used in the last 90 days is the client's own"
fi

# ── steps for a later rollout, to run before deploying, go here ──────────────

print_summary
[ -z "${CUSTOMER_NOT_FOUND:-}" ] || die "$CUSTOMER is not matched to a client: see Customer ID above. Everything else is done."
printf '\nNext: deploy this version, then run post_db_cleanup.sh.\n'
