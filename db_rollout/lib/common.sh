# Shared by the scripts in db_rollout/. Not run on its own.
# shellcheck shell=bash

set -euo pipefail
export MSYS_NO_PATHCONV=1   # Git Bash on Windows: pass docker/psql arguments unchanged

ROLLOUT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_DIR="$(cd "$ROLLOUT_DIR/.." && pwd)"
# docker.exe on Windows needs D:/... rather than /d/...
if command -v cygpath >/dev/null; then REPO_DIR="$(cygpath -m "$REPO_DIR")"; fi
SQL_DIR="$ROLLOUT_DIR/sql"
MIGRATE_IMAGE="turing-db-rollout"

STEP_NO=0
SUMMARY=()

die()  { printf '\nERROR: %s\n' "$*" >&2; exit 1; }
note() { printf '      %s\n' "$*"; }

usage() {
    cat <<EOF
Usage: $SCRIPT_NAME --customer <name> --db <database> [options]

  --customer NAME      whose database this is; names the logs
  --db NAME            the Turing database to update
  --yes                do not ask before applying (never covers deleting old data)
  --docker CONTAINER   the Postgres container: psql, pg_dump and the migrations all use it
  --python PATH        without --docker: Python with Turing's packages (default: .venv's)
  --backup-dir DIR     where the backup goes (default: db_rollout/backups)
  --log-dir DIR        where the logs go (default: db_rollout/logs)
  --server-env FILE    the env file with the old server's keys and call settings (default: .env.prod here)
  --no-backup          skip the backup (only when one was just taken)
  --lock-timeout T     give up a step that waits longer than T for a table lock (default: 10s)
EOF
    if [ "$SCRIPT_KIND" = post ]; then
        echo "  --delete-old-data    delete the old data without asking"
    fi
    if [ "$SCRIPT_KIND" = move ]; then
        cat <<EOF
  --from-db NAME       the old Turing's database, only read. Its connection: OLD_PGHOST, OLD_PGPORT,
                       OLD_PGUSER, OLD_PGPASSWORD (default: the same as the new one's)
  --from-dump FILE     instead of --from-db: a dump of it (pg_dump -Fc)
  --kalaam-url URL     the customer's new Kalaam, for its call results (default: the address it has now)
EOF
    fi
    cat <<EOF

Connection: PGUSER (default turing), PGPASSWORD (asked if not set); without --docker also PGHOST
(default localhost) and PGPORT (default 5432).
EOF
}

parse_args() {
    CUSTOMER="" DB="" YES=0 DOCKER="" PYTHON="" LOG_ROOT="$ROLLOUT_DIR/logs"
    BACKUP_DIR="$ROLLOUT_DIR/backups" NO_BACKUP=0 LOCK_TIMEOUT="10s" DELETE_OLD_DATA=0
    SERVER_ENV="" FROM_DB="" FROM_DUMP="" KALAAM_URL=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --customer)          CUSTOMER="${2:-}"; shift 2 ;;
            --db)                DB="${2:-}"; shift 2 ;;
            --docker)            DOCKER="${2:-}"; shift 2 ;;
            --python)            PYTHON="${2:-}"; shift 2 ;;
            --backup-dir)        BACKUP_DIR="${2:-}"; shift 2 ;;
            --log-dir)           LOG_ROOT="${2:-}"; shift 2 ;;
            --lock-timeout)      LOCK_TIMEOUT="${2:-}"; shift 2 ;;
            --server-env)        SERVER_ENV="${2:-}"; shift 2 ;;
            --from-db|--from-dump|--kalaam-url)
                [ "$SCRIPT_KIND" = move ] || { usage; die "$1 is for move_customer.sh"; }
                case "$1" in --from-db) FROM_DB="${2:-}" ;; --from-dump) FROM_DUMP="${2:-}" ;; *) KALAAM_URL="${2:-}" ;; esac
                shift 2 ;;
            --no-backup)         NO_BACKUP=1; shift ;;
            --yes)               YES=1; shift ;;
            --delete-old-data)
                [ "$SCRIPT_KIND" = post ] || { usage; die "--delete-old-data is for post_db_cleanup.sh"; }
                DELETE_OLD_DATA=1; shift ;;
            -h|--help)           usage; exit 0 ;;
            *)                   usage; die "unknown option: $1" ;;
        esac
    done
    [ -n "$CUSTOMER" ] || { usage; die "--customer is required"; }
    [ -n "$DB" ] || { usage; die "--db is required"; }
    case "$CUSTOMER$DB" in *[!A-Za-z0-9_-]*) die "--customer and --db: letters, digits, - and _ only" ;; esac
    [ -z "$SERVER_ENV" ] || [ -f "$SERVER_ENV" ] || die "no such file: $SERVER_ENV"
    case "$DB" in postgres|template0|template1) die "$DB is the server's own database, not Turing's" ;; esac
}

# The one client that is the customer: its ID is the customer's, or, failing that, its ID or name is, or starts with it
# ("Batra Hospital" for batra). Active ones first. Sets CLIENT_ID, CLIENT_SLUG and CLIENT_NAME; returns 1 if there is not one.
find_client() {   # customer ID
    local plain="lower(regexp_replace(%s, '[^A-Za-z0-9]', '', 'g'))" slug_is name_is wanted status match found
    # shellcheck disable=SC2059
    slug_is="$(printf "$plain" slug)" name_is="$(printf "$plain" name)" wanted="$(printf "$plain" "'$1'")"
    for status in "status = 'active'" true; do
        for match in "slug = '$1'" "$wanted IN ($slug_is, $name_is)" "starts_with($slug_is, $wanted) OR starts_with($name_is, $wanted)"; do
            found="$(sql_value "SELECT id || '|' || slug || '|' || name FROM clients WHERE $status AND ($match)")"
            [ -n "$found" ] || continue
            [ "$(printf '%s\n' "$found" | wc -l)" = 1 ] || return 1
            IFS='|' read -r CLIENT_ID CLIENT_SLUG CLIENT_NAME <<< "$found"
            return 0
        done
    done
    return 1
}

urlencode() {
    local s="$1" out="" c i LC_ALL=C
    for ((i = 0; i < ${#s}; i++)); do
        c="${s:i:1}"
        case "$c" in [A-Za-z0-9._~-]) out+="$c" ;; *) out+="$(printf '%%%02X' "'$c")" ;; esac
    done
    printf '%s' "$out"
}

setup() {
    : "${PGHOST:=localhost}" "${PGPORT:=5432}" "${PGUSER:=turing}"
    if [ -z "${PGPASSWORD:-}" ]; then
        read -r -s -p "Password for $PGUSER: " PGPASSWORD < /dev/tty; echo
    fi
    export PGHOST PGPORT PGUSER PGPASSWORD

    if [ -n "$DOCKER" ]; then
        command -v docker >/dev/null || die "docker not found"
        # The migrations run inside the Postgres container's network, so all steps reach one server.
        PGHOST=localhost PGPORT=5432
    else
        command -v psql >/dev/null && command -v pg_dump >/dev/null \
            || die "psql / pg_dump not found (install the PostgreSQL 17 client, or use --docker)"
        if [ -z "$PYTHON" ]; then
            if   [ -x "$REPO_DIR/.venv/Scripts/python.exe" ]; then PYTHON="$REPO_DIR/.venv/Scripts/python.exe"
            elif [ -x "$REPO_DIR/.venv/bin/python" ];         then PYTHON="$REPO_DIR/.venv/bin/python"
            else die "no .venv with Turing's packages (use --python, or --docker)"; fi
        fi
    fi
    export DATABASE_URL="postgresql+asyncpg://$(urlencode "$PGUSER"):$(urlencode "$PGPASSWORD")@$PGHOST:$PGPORT/$DB"

    LOG_DIR="$LOG_ROOT/${SCRIPT_KIND}_${CUSTOMER}_${DB}_$(date +%Y%m%d_%H%M%S)"
    mkdir -p "$LOG_DIR"
    printf '%s for %s on database %s\nLogs: %s\n' "$SCRIPT_NAME" "$CUSTOMER" "$DB" "$LOG_DIR"
    exec > >(tee -a "$LOG_DIR/console.log") 2>&1
    TEE_PID=$!
    trap flush_output EXIT
}

# On exit, let tee write out the last lines (an error message would otherwise be lost).
flush_output() {
    exec 1>&- 2>&-
    wait "$TEE_PID" 2>/dev/null || true
}

# ── database access ──────────────────────────────────────────────────────────

pg_run() {   # psql / pg_dump / pg_restore, with arguments
    local tool="$1"; shift
    if [ -n "$DOCKER" ]; then
        docker exec -i -e PGPASSWORD "$DOCKER" "$tool" "$@"
    else
        "$tool" "$@"
    fi
}

psql_cmd() { pg_run psql -X -U "$PGUSER" -d "$DB" -v ON_ERROR_STOP=1 "$@"; }

sql_value() { psql_cmd -At -c "$1" < /dev/null | tr -d '\r'; }

table_exists()  { [ "$(sql_value "SELECT to_regclass('public.$1') IS NOT NULL")" = t ]; }

column_exists() {
    [ "$(sql_value "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public'
                    AND table_name = '$1' AND column_name = '$2'")" = 1 ]
}

alembic_run() {   # alembic, with arguments, on this database
    # The settings need these two keys to load; the migrations do not use them.
    if [ -n "$DOCKER" ]; then
        docker run --rm --network "container:$DOCKER" -e DATABASE_URL \
            -e LLM_PROVIDER -e LLM_MODEL -e ENCRYPTION_KEY=unused -e ADMIN_API_KEY=unused "$MIGRATE_IMAGE" alembic "$@"
    else
        ( cd "$REPO_DIR" && ENCRYPTION_KEY=unused ADMIN_API_KEY=unused \
            PYTHONDONTWRITEBYTECODE=1 "$PYTHON" -m alembic "$@" )
    fi
}

build_image() {   # Turing's code from this checkout, for what runs in Python
    [ -n "$DOCKER" ] || return 0
    note "building this checkout's code (the first time takes a few minutes)"
    docker build -q -t "$MIGRATE_IMAGE" "$REPO_DIR" > "$STEP_LOG" 2>&1 || fail_step
}

# ── steps ────────────────────────────────────────────────────────────────────

begin_step() {
    STEP_NO=$((STEP_NO + 1))
    STEP_TITLE="$1"
    STEP_LOG="$LOG_DIR/$(printf '%02d' "$STEP_NO").log"
    printf '\n[%02d] %s\n' "$STEP_NO" "$1"
}

record() {
    note "$1"
    SUMMARY+=("$(printf '[%02d] %-48s %s' "$STEP_NO" "$STEP_TITLE" "$1")")
}

print_summary() {
    printf '\n========== %s summary (%s, %s) ==========\n' "$SCRIPT_NAME" "$CUSTOMER" "$DB"
    printf '%s\n' "${SUMMARY[@]}"
    printf 'Logs: %s\n' "$LOG_DIR"
}

fail_step() {   # [reason]
    record "FAILED${1:+: $1}"
    [ -s "$STEP_LOG" ] && { printf '\n--- last lines of %s ---\n' "$STEP_LOG"; tail -n 25 "$STEP_LOG" | tr -d '\r'; }
    print_summary
    die "step $STEP_NO failed. Fix the cause and run the script again: finished steps are skipped."
}

confirm() {
    if [ "$YES" = 1 ]; then return 0; fi
    ask "$1"
}

ask() {
    local ans=""
    read -r -p "      $1 [y/N] " ans < /dev/tty || true
    case "$ans" in y|Y|yes|YES) return 0 ;; *) return 1 ;; esac
}

stop_by_answer() {
    record "STOPPED (answered no)"
    print_summary
    exit 2
}

confirm_database() {
    local info
    info="$(sql_value "SELECT current_database()")" || die "cannot connect to database $DB"
    if table_exists clients; then
        info="$info | clients: $(sql_value "SELECT coalesce(string_agg(name, ', ' ORDER BY name), '-') FROM clients")"
        info="$info | campaigns: $(sql_value "SELECT count(*) FROM batches")"
        info="$info | calls: $(sql_value "SELECT count(*) || ', newest ' || coalesce(max(created_at)::date::text, '-') FROM calls")"
    elif [ "$(sql_value "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")" = 0 ]; then
        info="$info | empty (new)"
    else
        die "$DB has tables but no clients table: this is not a Turing database"
    fi
    printf '\nDatabase: %s\n' "$info"
    confirm "Is this $CUSTOMER's Turing database, and the one you mean to change?" || { printf 'Nothing changed.\n'; exit 2; }
}

backup_step() {
    begin_step "Backup"
    if [ "$NO_BACKUP" = 1 ]; then record "skipped (--no-backup)"; return; fi
    mkdir -p "$BACKUP_DIR"
    local dump
    dump="$BACKUP_DIR/${CUSTOMER}_${DB}_${SCRIPT_KIND}_$(date +%Y%m%d_%H%M%S).dump"
    pg_run pg_dump -U "$PGUSER" -Fc -d "$DB" < /dev/null > "$dump" 2> "$STEP_LOG" || fail_step
    pg_run pg_restore -l < "$dump" > /dev/null 2>> "$STEP_LOG" || fail_step "the backup cannot be read"
    record "saved and readable: $dump ($(du -h "$dump" | cut -f1))"
}

env_file_value() {   # file, name: its value without quotes or a comment
    sed -n "s/^$2=//p" "$1" | tail -n 1 | tr -d '\r' \
        | sed -E "s/[[:space:]]+#.*$//; s/^[[:space:]]+//; s/[[:space:]]+$//; s/^([\"'])(.*)\1$/\2/"
}

# The AI for clients without their own: LLM_PROVIDER and LLM_MODEL of this shell or of .env.prod.
# Without an LLM_MODEL, each client gets the default model of its own provider.
load_ai_model() {
    local file="${SERVER_ENV:-$REPO_DIR/.env.prod}"
    if [ -z "${LLM_PROVIDER:-}${LLM_MODEL:-}" ] && [ -f "$file" ]; then
        LLM_PROVIDER="$(env_file_value "$file" LLM_PROVIDER)" LLM_MODEL="$(env_file_value "$file" LLM_MODEL)"
    fi
    case "${LLM_PROVIDER:=openai}" in openai|anthropic) ;; *) LLM_PROVIDER="openai" LLM_MODEL="" ;; esac
    : "${LLM_MODEL:=}"
    export LLM_PROVIDER LLM_MODEL
    note "clients without their own AI model get: $LLM_PROVIDER, ${LLM_MODEL:-the default model of their provider}"
}

# The server's own settings that become each client's: from this shell, or from .env.prod.
# docker-compose.prod.yml never passed the last three to the server, so .env.prod does not count for them.
SERVER_SETTINGS="ENCRYPTION_KEY VOICE_ENGINE_API_KEY VOICE_ENGINE_TIMEOUT_SECONDS VOICE_DEFAULT_FROM_NUMBER
    OPENAI_API_KEY ANTHROPIC_API_KEY GOOGLE_API_KEY"
SERVER_SETTINGS_SHELL_ONLY="VOICE_ENGINE_MAX_ATTEMPTS VOICE_ENGINE_RETRY_DELAY_SECONDS VALIDATE_AGENT_VARIABLES"

# Both scripts run it: the version before can add a client between them.
client_keys_step() {
    begin_step "Every client has its own keys and call settings"
    if ! column_exists client_config webhook_secret; then record "already done"; return; fi
    if [ "$(sql_value "SELECT count(*) FROM client_config WHERE voice_engine_api_key_enc IS NULL")" = 0 ]; then
        record "already done"
        return
    fi
    local file="${SERVER_ENV:-$REPO_DIR/.env.prod}" name docker_env=()
    for name in $SERVER_SETTINGS; do
        if [ -z "${!name:-}" ] && [ -f "$file" ]; then printf -v "$name" '%s' "$(env_file_value "$file" "$name")"; fi
        export "${name?}"
    done
    note "copying the server's keys and call settings to: $(sql_value "SELECT string_agg(c.slug, ', ' ORDER BY c.slug)
        FROM client_config s JOIN clients c ON c.id = s.client_id WHERE s.voice_engine_api_key_enc IS NULL")"
    confirm "Copy them?" || stop_by_answer
    if [ -n "$DOCKER" ]; then
        for name in $SERVER_SETTINGS $SERVER_SETTINGS_SHELL_ONLY; do docker_env+=(-e "$name"); done
        docker run --rm -i --network "container:$DOCKER" -e DATABASE_URL "${docker_env[@]}" "$MIGRATE_IMAGE" python - \
            < "$ROLLOUT_DIR/lib/server_settings_to_clients.py" > "$STEP_LOG" 2>&1 || fail_step "$(tail -n 1 "$STEP_LOG" | tr -d '\r')"
    else
        ( cd "$REPO_DIR" && PYTHONDONTWRITEBYTECODE=1 "$PYTHON" - ) \
            < "$ROLLOUT_DIR/lib/server_settings_to_clients.py" > "$STEP_LOG" 2>&1 || fail_step "$(tail -n 1 "$STEP_LOG" | tr -d '\r')"
    fi
    record "$(tail -n 1 "$STEP_LOG" | tr -d '\r')"
}

# Run one SQL file in one transaction. Its last output line is the step's result.
run_sql_step() {   # file [psql arguments]
    local file="$1"; shift
    { printf "SET LOCAL lock_timeout = '%s';\n" "$LOCK_TIMEOUT"; cat "$SQL_DIR/$file"; } \
        | psql_cmd "$@" -1 -q -At -f - > "$STEP_LOG" 2>&1 || fail_step
    record "APPLIED: $(tail -n 1 "$STEP_LOG" | tr -d '\r')"
}
