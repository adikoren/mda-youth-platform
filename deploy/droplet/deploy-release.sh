#!/usr/bin/env bash
# Full release of one commit to the production Droplet (docs/DEPLOYMENT.md section 6).
# Runs ON the Droplet as root. Build the artifact on the Mac first (scripts/build-release.sh), then copy it:
#   scp release-out/mda-release-<sha>.tar.gz release-out/mda-release-<sha>.tar.gz.sha256 root@165.22.16.233:/root/releases/
#
# Modes (default preflight). Everything except preflight and backup is refused unless named explicitly:
#   MODE=preflight  ARTIFACT=...                                  read-only checks, changes nothing
#   MODE=backup                                                   verified backup only, changes nothing else
#   MODE=deploy     ARTIFACT=/root/releases/mda-release-<sha>.tar.gz   backup, stop, migrate, swap, start, verify
#   MODE=rollback   BACKUP=/var/backups/mda/predeploy-<stamp>     code and web back to the backup; database untouched
#   MODE=rollback-db BACKUP=... CONFIRM=restore-db                 restores the DATABASE; loses every change made since the backup
# Flags: ALLOW_RETENTION=1 accepts the worker purging schedule days past their 60-day retention on its first pass.
#
#   ssh root@165.22.16.233 'MODE=preflight ARTIFACT=/root/releases/<file> bash -s' < deploy/droplet/deploy-release.sh
set -euo pipefail
export LC_ALL=C.UTF-8
MODE="${MODE:-preflight}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_ROOT=/var/backups/mda
CODE_DIR=/opt/mda
WEB_DIR=/opt/mda/web
PUBLIC_URL="${PUBLIC_URL:-https://youthrishon.com}"   # override on a test server, or its public check reads production
EXPECTED_MIGRATION="${EXPECTED_MIGRATION:-0005}"   # what production is at today (checked 2027-01-02)
ALLOW_RETENTION="${ALLOW_RETENTION:-0}"

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   OK   %s\n' "$*"; }
warn() { printf '   WARN %s\n' "$*"; }
die()  { printf '\nSTOPPED: %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run as root"
for c in systemctl curl tar sha256sum runuser; do command -v "$c" >/dev/null || die "missing command: $c"; done

# ---------------------------------------------------------------- service discovery (same as the auto-open script)
systemctl cat mda-api >/dev/null 2>&1 || die "mda-api service not found"
SVC_USER="$(systemctl show mda-api -p User --value)"
WD="$(systemctl show mda-api -p WorkingDirectory --value)"
EXEC_RAW="$(systemctl show mda-api -p ExecStart --value)"
EXEC="$(printf '%s' "$EXEC_RAW" | sed -n 's/.*path=\([^ ;]*\).*/\1/p')"
ENVFILES="$(systemctl show mda-api -p EnvironmentFiles --value | sed 's/ (ignore_errors=[a-z]*)//g')"
case "$(basename "$EXEC")" in python*) PY="$EXEC" ;; *) PY="$(dirname "$EXEC")/python" ;; esac
API_PORT="$(printf '%s' "$EXEC_RAW" | sed -n 's/.*--port[ =]\([0-9][0-9]*\).*/\1/p')"; API_PORT="${API_PORT:-8000}"
[ "$WD" = "$CODE_DIR" ] || die "mda-api runs from $WD, expected $CODE_DIR"
[ -x "$PY" ] || die "python not found at $PY"
SVC_HOME="$(getent passwd "$SVC_USER" | cut -d: -f6)"
[ -n "$SVC_HOME" ] || die "no home directory for service user $SVC_USER"

load_env() {  # systemd EnvironmentFile syntax; values are never printed
  local f line key val
  for f in $ENVFILES; do
    [ -r "$f" ] || continue
    while IFS= read -r line || [ -n "$line" ]; do
      line="${line#"${line%%[![:space:]]*}"}"
      case "$line" in ''|'#'*|';'*) continue ;; esac
      line="${line#export }"; key="${line%%=*}"; val="${line#*=}"
      case "$val" in \"*\") val="${val#\"}"; val="${val%\"}" ;; \'*\') val="${val#\'}"; val="${val%\'}" ;; esac
      export "$key=$val"
    done < "$f"
  done
}
# Run as the service user, with its environment and HOME. HOME matters: as root, psycopg looks in /root/.postgresql
# for the database certificate and fails, which is why the earlier preflight could not connect.
as_svc() { ( load_env; cd "$CODE_DIR"; runuser -u "$SVC_USER" -- env HOME="$SVC_HOME" "$@" ); }
db_url() { ( load_env; printf '%s' "${MDA_DATABASE_URL:-}" | sed 's#^postgresql+psycopg://#postgresql://#; s#^postgres://#postgresql://#' ); }
api_health() {
  local body
  body="$(curl -fsS -m 5 "http://127.0.0.1:${API_PORT}/api/health" 2>/dev/null)" || return 1
  printf '%s' "$body" | grep -q '"ok": *true' || return 1
  printf '%s' "$body"
}
require_api_healthy() {  # $1 = context, $2 = what to do if it fails; waits up to 60 s
  local i body
  for i in $(seq 1 60); do
    if body="$(api_health)"; then ok "api healthy ($1): $body"; return 0; fi
    sleep 1
  done
  die "API is not healthy ($1)${2:+. $2}"
}
ALEMBIC="$(dirname "$PY")/alembic"
db_revision_alembic() { as_svc "$ALEMBIC" current 2>/dev/null | grep -oE '^[0-9]{4}' | tail -1; }

# ---------------------------------------------------------------- preflight (read-only)
preflight() {
  say "Service"
  for s in mda-api mda-worker caddy postgresql; do
    printf '   %-12s %s\n' "$s" "$(systemctl is-active "$s" 2>/dev/null || true)"
  done
  systemctl is-active --quiet mda-api || warn "mda-api is not running now"

  say "Database"
  [ -n "$(db_url)" ] || die "MDA_DATABASE_URL is not set in the environment file"
  local rev server_major tool_major
  rev="$(db_revision_alembic || true)"
  [ -n "$rev" ] || die "could not read the migration revision (database unreachable or alembic failed)"
  [ "$rev" = "$EXPECTED_MIGRATION" ] && ok "migration revision $rev (expected $EXPECTED_MIGRATION)" \
    || die "migration revision is $rev, expected $EXPECTED_MIGRATION; set EXPECTED_MIGRATION only after checking by hand"
  server_major="$(as_svc "$PY" -c "import psycopg,os; c=psycopg.connect(os.environ['MDA_DATABASE_URL'].replace('postgresql+psycopg://','postgresql://'),connect_timeout=8); print(c.info.server_version//10000)")"
  command -v pg_dump >/dev/null || die "pg_dump is not installed (apt install postgresql-client-${server_major})"
  tool_major="$(pg_dump --version | grep -oE '[0-9]+' | head -1)"
  [ "$tool_major" -ge "$server_major" ] && ok "pg_dump $tool_major can dump server $server_major" \
    || die "pg_dump $tool_major is older than the server ($server_major)"

  # The new worker purges schedule days 60 days after their last shift (D-64). On the server today the purge column
  # does not exist yet (it arrives with migration 0010 or later), so count every day past the window.
  local purge
  purge="$(as_svc "$PY" -c "import psycopg,os; c=psycopg.connect(os.environ['MDA_DATABASE_URL'].replace('postgresql+psycopg://','postgresql://'),connect_timeout=8); print(c.execute(\"select count(*) from activity_days d where (select max(s.ends_at) from shifts s where s.activity_day_id=d.id) < now() - interval '60 days'\").fetchone()[0])")"
  if [ "$MODE" = backup ]; then warn "retention is not a reason to skip a backup (not checked in backup mode)"
  elif [ "$purge" = 0 ]; then ok "no schedule day is past retention"
  elif [ "$ALLOW_RETENTION" = 1 ]; then warn "$purge schedule day(s) past retention will be purged (ALLOW_RETENTION=1)"
  else die "$purge schedule day(s) are past the 60-day retention and would be purged on the worker's first pass; ALLOW_RETENTION=1 only if you accept that"
  fi

  say "Web server and disk"
  grep -q "root \* $WEB_DIR" /etc/caddy/Caddyfile && ok "Caddy serves $WEB_DIR" || die "Caddyfile does not serve $WEB_DIR"
  local free_kb
  free_kb="$(df -Pk /var | awk 'NR==2{print $4}')"
  [ "$free_kb" -gt 2000000 ] && ok "free space under /var: $((free_kb/1024)) MB" || die "less than 2 GB free under /var"
  [ -f /opt/mda/RELEASE ] && ok "current release: $(tr '\n' ' ' < /opt/mda/RELEASE)" \
    || warn "no RELEASE marker on the server yet (the first full release)"
}

check_artifact() {
  [ -n "${ARTIFACT:-}" ] || die "ARTIFACT is required (the .tar.gz uploaded to /root/releases)"
  [ -f "$ARTIFACT" ] || die "artifact not found: $ARTIFACT"
  [ -f "$ARTIFACT.sha256" ] || die "checksum file missing: $ARTIFACT.sha256"
  ( cd "$(dirname "$ARTIFACT")" && sha256sum -c "$(basename "$ARTIFACT").sha256" >/dev/null ) && ok "artifact checksum matches" \
    || die "artifact checksum does not match"
  RELDIR="$(mktemp -d /var/tmp/mda-release-XXXXXX)"
  tar --warning=no-unknown-keyword -xzf "$ARTIFACT" -C "$RELDIR"
  [ -f "$RELDIR/RELEASE" ] && [ -d "$RELDIR/app" ] && [ -d "$RELDIR/migrations" ] && [ -f "$RELDIR/web/index.html" ] \
    || die "artifact is missing RELEASE, app/, migrations/ or web/index.html"
  TARGET_MIGRATION="$(sed -n 's/^TARGET_MIGRATION=//p' "$RELDIR/RELEASE")"
  ok "artifact: $(tr '\n' ' ' < "$RELDIR/RELEASE")"
}

# ---------------------------------------------------------------- backup
make_backup() {
  umask 077   # every backup file is root-only: the dump holds all personal data
  BKDIR="$BACKUP_ROOT/predeploy-$STAMP"
  install -d -m 700 "$BACKUP_ROOT" "$BKDIR"
  say "Backup to $BKDIR"
  # The dump is written by root from the service user's stdout, so the directory can stay root-only.
  as_svc sh -c 'pg_dump -Fc --no-owner --no-privileges "$(printf %s "$MDA_DATABASE_URL" | sed "s#^postgresql+psycopg://#postgresql://#")"' > "$BKDIR/db.dump"
  pg_restore -l "$BKDIR/db.dump" >/dev/null && ok "database dump is readable ($(du -h "$BKDIR/db.dump" | cut -f1))" \
    || die "database dump cannot be read"
  as_svc "$PY" -c "import psycopg,os; c=psycopg.connect(os.environ['MDA_DATABASE_URL'].replace('postgresql+psycopg://','postgresql://'))
for t in ['users','activity_days','shifts','assignments','schedule_versions','assignment_cancellations','boarding_entries','audit_events']:
    try: print(t, c.execute(f'select count(*) from {t}').fetchone()[0])
    except Exception as e: print(t, 'n/a'); c.rollback()" > "$BKDIR/row-counts.txt" && ok "row counts recorded"
  tar -C "$CODE_DIR" -czf "$BKDIR/code.tgz" app migrations alembic.ini requirements.txt
  [ -d "$WEB_DIR" ] && tar -C "$CODE_DIR" -czf "$BKDIR/web.tgz" web
  cp /etc/mda/env "$BKDIR/env" && chmod 600 "$BKDIR/env"
  cp /etc/caddy/Caddyfile "$BKDIR/Caddyfile"
  cp /etc/systemd/system/mda-api.service "$BKDIR/" 2>/dev/null || true
  cp /etc/systemd/system/mda-worker.service "$BKDIR/" 2>/dev/null || true
  systemctl is-active --quiet mda-worker && echo active > "$BKDIR/worker-state" || echo inactive > "$BKDIR/worker-state"
  ( cd "$BKDIR" && sha256sum * > SHA256SUMS )
  tar -tzf "$BKDIR/code.tgz" >/dev/null && ok "code archive readable"
  ok "BACKUP VERIFIED at $BKDIR"
}

# ---------------------------------------------------------------- modes
case "$MODE" in
  preflight)
    preflight
    [ -n "${ARTIFACT:-}" ] && check_artifact
    say "Preflight finished. Nothing was changed."
    ;;
  backup)
    preflight
    make_backup
    ;;
  deploy)
    check_artifact
    preflight
    make_backup
    say "Stopping worker and API (downtime starts now)"
    systemctl stop mda-worker mda-api
    ok "stopped"
    say "Installing dependencies"
    as_svc "$(dirname "$PY")/pip" install -q -r "$RELDIR/requirements.txt" && ok "requirements installed"
    say "Swapping code"
    mv "$CODE_DIR/app" "$CODE_DIR/app.prev-$STAMP"
    mv "$CODE_DIR/migrations" "$CODE_DIR/migrations.prev-$STAMP"
    cp -a "$RELDIR/app" "$RELDIR/migrations" "$CODE_DIR/"
    cp -f "$RELDIR/alembic.ini" "$RELDIR/requirements.txt" "$CODE_DIR/"
    ok "code replaced (previous copies kept as *.prev-$STAMP)"
    say "Migrating to $TARGET_MIGRATION"
    if ! as_svc "$ALEMBIC" upgrade head; then
      rm -rf "$CODE_DIR/app" "$CODE_DIR/migrations"
      mv "$CODE_DIR/app.prev-$STAMP" "$CODE_DIR/app"
      mv "$CODE_DIR/migrations.prev-$STAMP" "$CODE_DIR/migrations"
      systemctl start mda-api || true
      die "migration failed; the old code is back in place. Database state: check the alembic output above, then restore with MODE=rollback-db if needed"
    fi
    rev="$(db_revision_alembic)"
    [ "$rev" = "$TARGET_MIGRATION" ] && ok "database now at $rev" || die "database at $rev after migrating, expected $TARGET_MIGRATION"
    say "Swapping the web build"
    mv "$WEB_DIR" "$WEB_DIR.prev-$STAMP"
    cp -a "$RELDIR/web" "$WEB_DIR"
    ok "web build replaced (previous copy kept as web.prev-$STAMP)"
    say "Starting API and worker"
    systemctl start mda-api
    require_api_healthy "after deploy" "The new code is running. To go back: MODE=rollback BACKUP=$BKDIR"
    systemctl start mda-worker
    since="$(date '+%Y-%m-%d %H:%M:%S')"
    for i in $(seq 1 60); do
      log="$(journalctl -u mda-worker --since "$since" --no-pager 2>/dev/null || true)"
      case "$log" in *"pass:"*) break ;; esac; sleep 1
    done
    case "$log" in *"pass:"*) ok "worker completed a pass" ;; *) die "worker has not completed a pass; check journalctl -u mda-worker" ;; esac
    say "Public check"
    curl -fsS -m 10 "$PUBLIC_URL/api/health" >/dev/null && ok "$PUBLIC_URL/api/health answers" || die "public health check failed"
    page="$(curl -fsS -m 10 "$PUBLIC_URL/" || true)"
    case "$page" in *"<html"*|*"<!doctype"*|*"<!DOCTYPE"*) ok "$PUBLIC_URL serves the web build" ;; *) die "public page check failed" ;; esac
    { cat "$RELDIR/RELEASE"; echo "DEPLOYED_AT=$STAMP"; } > "$CODE_DIR/RELEASE"
    printf '\nDEPLOYED. Backup: %s\n' "$BKDIR"
    ;;
  rollback)
    [ -n "${BACKUP:-}" ] && [ -f "$BACKUP/SHA256SUMS" ] || die "BACKUP=<predeploy dir> is required and must hold SHA256SUMS"
    ( cd "$BACKUP" && sha256sum -c SHA256SUMS >/dev/null ) && ok "backup checksums match" || die "backup checksums do not match"
    say "Stopping services"
    systemctl stop mda-worker mda-api
    mv "$CODE_DIR/app" "$CODE_DIR/app.failed-$STAMP" 2>/dev/null || true
    mv "$CODE_DIR/migrations" "$CODE_DIR/migrations.failed-$STAMP" 2>/dev/null || true
    tar -C "$CODE_DIR" -xzf "$BACKUP/code.tgz"
    if [ -f "$BACKUP/web.tgz" ]; then mv "$WEB_DIR" "$WEB_DIR.failed-$STAMP" 2>/dev/null || true; tar -C "$CODE_DIR" -xzf "$BACKUP/web.tgz"; fi
    rm -f "$CODE_DIR/RELEASE"
    ok "code and web restored from backup; database NOT touched (old code may not fully fit the newer schema)"
    systemctl start mda-api; require_api_healthy "after rollback"
    [ "$(cat "$BACKUP/worker-state" 2>/dev/null)" = active ] && systemctl start mda-worker
    say "ROLLED BACK (code and web). Database unchanged."
    ;;
  rollback-db)
    [ "${CONFIRM:-}" = restore-db ] || die "this restores the DATABASE and discards everything written after the backup; set CONFIRM=restore-db to proceed"
    [ -n "${BACKUP:-}" ] && [ -f "$BACKUP/db.dump" ] || die "BACKUP=<predeploy dir> with db.dump is required"
    ( cd "$BACKUP" && sha256sum -c SHA256SUMS >/dev/null ) || die "backup checksums do not match"
    systemctl stop mda-worker mda-api
    # --clean cannot drop tables that later migrations' foreign keys point at, so it leaves a half-restored database.
    # Clear the whole schema, restore into the empty schema, stop at the first error, then compare row counts.
    as_svc sh -c 'psql "$(printf %s "$MDA_DATABASE_URL" | sed "s#^postgresql+psycopg://#postgresql://#")" -v ON_ERROR_STOP=1 -q -c "DROP SCHEMA public CASCADE" -c "CREATE SCHEMA public"' \
      || die "could not clear the database schema; nothing was restored"
    as_svc sh -c 'pg_restore --exit-on-error --no-owner --no-privileges -d "$(printf %s "$MDA_DATABASE_URL" | sed "s#^postgresql+psycopg://#postgresql://#")"' < "$BACKUP/db.dump" \
      || die "database restore failed; run this mode again from the same backup before starting the services"
    ok "database restored from $BACKUP"
    as_svc "$PY" -c "import psycopg,os; c=psycopg.connect(os.environ['MDA_DATABASE_URL'].replace('postgresql+psycopg://','postgresql://'))
for t in ['users','activity_days','shifts','assignments','schedule_versions','assignment_cancellations','boarding_entries','audit_events']:
    print(t, c.execute(f'select count(*) from {t}').fetchone()[0])" > "$BACKUP/restored-counts.txt"
    diff -u "$BACKUP/row-counts.txt" "$BACKUP/restored-counts.txt" >/dev/null && ok "row counts match the backup" \
      || die "row counts after restore differ from the backup (see $BACKUP/row-counts.txt and restored-counts.txt)"
    systemctl start mda-api; require_api_healthy "after database restore"
    systemctl start mda-worker
    say "DATABASE RESTORED. Check the schema revision matches the code you run."
    ;;
  *) die "unknown MODE=$MODE" ;;
esac
