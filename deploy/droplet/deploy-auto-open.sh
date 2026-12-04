#!/usr/bin/env bash
# Release: automatic opening of registration dates (D-85) + Saturday morning (D-86).
# Runs ON the production Droplet, as root. The release files are embedded below (built from commit
# 903d603 + the auto-open change; the uncommitted Resend work is NOT included). No migration is needed:
# the release's migration head is 0002, the same as production.
#
# From the Mac, in the project folder (nothing is changed by preflight):
#   ssh root@188.166.161.195 'MODE=preflight bash -s' < deploy/droplet/deploy-auto-open.sh
#   ssh root@188.166.161.195 'MODE=deploy    bash -s' < deploy/droplet/deploy-auto-open.sh
# Verified backup only (no other change):
#   ssh root@188.166.161.195 'MODE=backup bash -s' < deploy/droplet/deploy-auto-open.sh
# Rollback (code + worker; the database is not touched):
#   ssh root@188.166.161.195 'MODE=rollback BACKUP=/var/backups/mda/predeploy-<stamp> bash -s' < deploy/droplet/deploy-auto-open.sh
#
# Safety: deploy stops before changing anything if a deployed file differs from the expected base, if the
# migration is not 0002, if the backup cannot be restored and counted, or if the worker's first run would
# purge old schedules (retention, D-64) - set ALLOW_RETENTION=1 only if you accept that.
# Exit status: 0 only when every check passed. Any failed health, worker or verification check stops the
# script with a nonzero status; "OK" lines are printed only for checks that passed, and "DEPLOYED" /
# "ROLLED BACK" only at the very end of a fully successful run.
set -euo pipefail
export LC_ALL=C.UTF-8
MODE="${MODE:-preflight}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_ROOT=/var/backups/mda
PUBLIC_URL="https://188-166-161-195.sslip.io"
EXPECTED_MIGRATION=0002

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   OK   %s\n' "$*"; }
bad()  { printf '   FAIL %s\n' "$*"; }
die()  { printf '\nSTOPPED: %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run as root"

# ---------------------------------------------------------------- service discovery
systemctl cat mda-api >/dev/null 2>&1 || die "mda-api service not found"
SVC_USER="$(systemctl show mda-api -p User --value)"
WD="$(systemctl show mda-api -p WorkingDirectory --value)"
EXEC_RAW="$(systemctl show mda-api -p ExecStart --value)"
EXEC="$(printf '%s' "$EXEC_RAW" | sed -n 's/.*path=\([^ ;]*\).*/\1/p')"
ENVFILES="$(systemctl show mda-api -p EnvironmentFiles --value | sed 's/ (ignore_errors=[a-z]*)//g')"
case "$(basename "$EXEC")" in python*) PY="$EXEC" ;; *) PY="$(dirname "$EXEC")/python" ;; esac
API_PORT="$(printf '%s' "$EXEC_RAW" | sed -n 's/.*--port[ =]\([0-9][0-9]*\).*/\1/p')"; API_PORT="${API_PORT:-8000}"
[ -d "$WD/app" ] || die "mda-api WorkingDirectory ($WD) has no app/ folder"
[ -x "$PY" ] || die "python not found at $PY"

load_env() {  # systemd EnvironmentFile syntax (KEY=value, value may contain spaces), never echoed
  local f line key val
  for f in $ENVFILES; do
    [ -r "$f" ] || continue
    while IFS= read -r line || [ -n "$line" ]; do
      line="${line#"${line%%[![:space:]]*}"}"
      case "$line" in ''|'#'*|';'*) continue ;; esac
      line="${line#export }"
      key="${line%%=*}"; val="${line#*=}"
      case "$val" in \"*\") val="${val#\"}"; val="${val%\"}" ;; \'*\') val="${val#\'}"; val="${val%\'}" ;; esac
      export "$key=$val"
    done < "$f"
  done
}
app_py() {  # python as the service user, with the service's environment, from the backend folder
  ( load_env; cd "$WD"; if [ -n "$SVC_USER" ] && [ "$SVC_USER" != root ]; then runuser -u "$SVC_USER" -p -- "$PY" "$@"; else "$PY" "$@"; fi )
}
db_url() { ( load_env; printf '%s' "${MDA_DATABASE_URL:-}" | sed 's#^postgresql+psycopg://#postgresql://#; s#^postgres://#postgresql://#' ); }
env_value() { ( load_env; eval "printf '%s' \"\${$1:-}\"" ); }
api_health() {  # prints the body and returns 0 only for HTTP 2xx with {"ok":true}
  local body
  body="$(curl -fsS -m 5 "http://127.0.0.1:${API_PORT}/api/health" 2>/dev/null || curl -fsS -m 10 "${PUBLIC_URL}/api/health" 2>/dev/null)" || return 1
  printf '%s' "$body" | grep -q '"ok": *true' || return 1
  printf '%s' "$body"
}
require_api_healthy() {  # $1 = context; waits up to 30 s, then fails the run
  local i body
  for i in $(seq 1 30); do
    if body="$(api_health)"; then ok "api healthy ($1): $body"; return 0; fi
    sleep 1
  done
  die "API is not healthy ($1)${2:+: $2}"
}
require_worker_active() {  # $1 = context
  local i
  for i in 1 2 3 4 5; do
    if [ "$(systemctl is-active mda-worker 2>/dev/null || true)" = active ]; then ok "worker active ($1)"; return 0; fi
    sleep 1
  done
  die "mda-worker is not active ($1)${2:+: $2}"
}

# ---------------------------------------------------------------- embedded release
declare -A BASE_SUM=(
  ["backend/app/notifications/worker.py"]=6e8c2956e2b545413593c3adfa8569a1
  ["backend/app/core/config.py"]=6abbf8ddde0fcd6c4eedd9f2cbd3e5f8
  ["backend/app/days/service.py"]=48f7b7d153eb5f2e9b6dd11d27c6e17e
  ["backend/app/days/models.py"]=4f5fdba02d6f2a194368ab59a318d981
  ["backend/app/core/timeutil.py"]=b8b7202eac431afde215d9af270bee7a
  ["backend/app/audit/service.py"]=055f8066d773d26f24f9f58da0bf9fc3
  ["backend/app/core/db.py"]=956e0a005bc2c400dda947706b6bb2b9
  ["backend/app/notifications/outbox.py"]=a93cd819a4faeb8a39f7785b20296461
  ["backend/app/scheduling/retention.py"]=b60e6bc5000b963d560f10631d96973c
  ["backend/app/access/clock.py"]=54b3e198032bfc2a3edba4b36cfc5888
  ["backend/app/cli.py"]=122916908cc45558b52929517d12b0b7
  ["backend/app/models.py"]=f42cd8ffea12de5241b9138c1ab79b54
  ["backend/app/registration/service.py"]=530c5381c365ba8a0403aba3fce1d222
  ["backend/app/access/queries.py"]=eafc72cd88b6ac696f85a83504f38900
  ["backend/app/access/context.py"]=2fe7488cf6767a53e15bb2d65bb094b4
)
declare -A RELEASE_SUM=(
  ["backend/app/days/auto_open.py"]=7bca6189d9e908d252e43bc0aad0064e
  ["backend/app/notifications/worker.py"]=6a3052ea124c750d4e4f1c04f77389b5
  ["backend/app/core/config.py"]=9fb157f5525dde4a6fe3530d8a41ae77
  ["deploy/droplet/install-worker.sh"]=34793361d392de7c86a4003cf8383c3b
)
REPLACED_FILES=(backend/app/days/auto_open.py backend/app/notifications/worker.py backend/app/core/config.py)
DEPENDENCIES=(backend/app/days/service.py backend/app/days/models.py backend/app/core/timeutil.py backend/app/audit/service.py backend/app/core/db.py backend/app/notifications/outbox.py backend/app/scheduling/retention.py backend/app/access/clock.py backend/app/cli.py backend/app/models.py backend/app/registration/service.py backend/app/access/queries.py backend/app/access/context.py)

extract_release() {  # $1 = target folder
  mkdir -p "$1"
  base64 -d <<'__MDA_RELEASE_PAYLOAD__' | tar -xz -C "$1"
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
5/Zz+7n93H5uP7eftZ//BYY9xJ0AeAAA
__MDA_RELEASE_PAYLOAD__
  local f
  for f in "${!RELEASE_SUM[@]}"; do
    [ "$(md5sum < "$1/$f" | cut -c1-32)" = "${RELEASE_SUM[$f]}" ] || die "embedded file $f is corrupted"
  done
}

# ---------------------------------------------------------------- read-only checks
py_report() {  # read-only database report through the application's own code and credentials
  app_py - <<'PYEOF'
import json
from datetime import timedelta
from sqlalchemy import func, select
import app.models  # noqa: F401  (all mappers)
from app.access.clock import get_clock
from app.core.db import session_factory
from app.core.timeutil import local_today
from app.days.models import ActivityDay, RegistrationTemplate
from app.scheduling.models import ScheduleVersion
from app.scheduling.retention import expired_day_ids
now = get_clock().now()
WD = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
with session_factory()() as db:
    print("   registration templates (current):")
    rows = db.scalars(select(RegistrationTemplate).where(RegistrationTemplate.valid_to.is_(None)).order_by(RegistrationTemplate.weekday)).all()
    for t in rows:
        print(f"     {WD[t.weekday]}: opens {t.open_days_before}d before {t.open_time:%H:%M}, closes {t.close_days_before}d before {t.close_time:%H:%M}, target {t.target_days_before}d before {t.target_time:%H:%M}")
    missing = sorted(set(range(7)) - {t.weekday for t in rows})
    print(f"   weekdays without a template: {[WD[w] for w in missing] or 'none'}")
    today = local_today(now)
    print(f"   activity dates from today ({today}): {db.scalar(select(func.count()).select_from(ActivityDay).where(ActivityDay.local_date >= today))}")
    expired = expired_day_ids(db, now)
    purge = db.scalar(select(func.count()).select_from(ScheduleVersion).where(
        ScheduleVersion.activity_day_id.in_(expired), ScheduleVersion.purged_at.is_(None))) if expired else 0
    print(f"   RETENTION_CANDIDATES={purge}  (schedule versions the worker's retention step would purge now)")
    for table in ("users", "push_subscriptions"):
        from sqlalchemy import text
        print(f"   {table}: {db.execute(text(f'select count(*) from {table}')).scalar()}")
    from sqlalchemy import text
    q = db.execute(text("select status, count(*) from notification_outbox group by status")).all()
    print(f"   outbox by status: {dict(q) or 'empty'}  (queued rows will be processed by the worker; no phone channel -> 'simulated')")
PYEOF
}

preflight() {
  say "Service"
  echo "   api user=${SVC_USER:-root} dir=$WD python=$PY port=$API_PORT env=$ENVFILES"
  if git -C "$WD" rev-parse --git-dir >/dev/null 2>&1; then
    echo "   deployed git commit: $(git -C "$WD" log -1 --format='%h %ci %s') ; local changes: $(git -C "$WD" status --porcelain | wc -l)"
  else
    echo "   deployed code is not a git checkout (checked by file checksums below)"
  fi
  local health
  if health="$(api_health)"; then echo "   api health: $health"; else bad "api health check failed"; PREFLIGHT_API_DOWN=1; fi
  echo "   mda-worker: $(systemctl is-active mda-worker 2>/dev/null || true) / $(systemctl is-enabled mda-worker 2>/dev/null || true)"
  echo "   MDA_EMAIL_MODE=$(env_value MDA_EMAIL_MODE)  MDA_PUSH_CHANNEL=$(env_value MDA_PUSH_CHANNEL)  (kept unchanged)"

  say "Deployed files vs expected base (903d603)"
  local f sum failed=0
  for f in "${REPLACED_FILES[@]}" "${DEPENDENCIES[@]}"; do
    local p="$WD/${f#backend/}"
    if [ ! -f "$p" ]; then
      if [ -n "${RELEASE_SUM[$f]:-}" ] && [ -z "${BASE_SUM[$f]:-}" ]; then ok "$f (new in this release, not deployed yet)"; continue; fi
      bad "$f missing"; failed=1; continue
    fi
    sum="$(md5sum < "$p" | cut -c1-32)"
    if [ "$sum" = "${BASE_SUM[$f]:-x}" ]; then ok "$f = base"
    elif [ "$sum" = "${RELEASE_SUM[$f]:-x}" ]; then ok "$f = release (already deployed)"
    else bad "$f differs from the expected base: deployed code is not 903d603; not overwriting"; failed=1; fi
  done

  say "Database migration"
  local cur
  cur="$(app_py -m alembic current 2>/dev/null | grep -oE '^[0-9a-f]+' | head -1 || true)"
  if [ "$cur" = "$EXPECTED_MIGRATION" ]; then ok "current revision $cur = release head $EXPECTED_MIGRATION (no migration needed)"
  else bad "current revision '${cur:-unknown}', release head $EXPECTED_MIGRATION"; failed=1; fi

  say "Database report (read-only)"
  py_report | tee /tmp/mda-preflight-report.txt
  RETENTION_CANDIDATES="$(sed -n 's/.*RETENTION_CANDIDATES=\([0-9]*\).*/\1/p' /tmp/mda-preflight-report.txt)"
  rm -f /tmp/mda-preflight-report.txt

  say "Disk"
  df -h / | sed 's/^/   /'

  [ "${PREFLIGHT_API_DOWN:-0}" = 0 ] || failed=1
  [ "$failed" = 0 ] || die "preflight found blocking problems (see FAIL lines)"
  say "Preflight passed"
}

# ---------------------------------------------------------------- backup and verification
TABLES=(users activity_days shifts registration_templates registrations registration_choices schedule_versions assignments rides ride_assessments notification_outbox audit_events)

backup_database() {  # $1 = backup dir
  # pg_dump runs inside an exported snapshot. The row counts are read in the SAME snapshot, so concurrent
  # writes after the snapshot cannot cause a false mismatch. The restore test then compares the scratch
  # database with those snapshot counts, never with the changing live database.
  local dump="$1/db.dump" counts="$1/snapshot-counts.txt" tmpdb t expected restored
  [ -n "$(db_url)" ] || die "MDA_DATABASE_URL not found in $ENVFILES"
  ( load_env; DUMP="$dump" COUNTS="$counts" TABLES="${TABLES[*]}" "$PY" - ) <<'PYEOF' || die "consistent pg_dump failed"
import os, re, subprocess, sys
import psycopg
url = os.environ["MDA_DATABASE_URL"]
dsn = re.sub(r"^postgres(ql)?(\+psycopg)?://", "postgresql://", url)
with psycopg.connect(dsn, autocommit=False) as conn:
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    snap = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
    r = subprocess.run(["pg_dump", "-Fc", f"--snapshot={snap}", "-d", dsn, "-f", os.environ["DUMP"]],
                       stderr=subprocess.PIPE, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stderr[-2000:]); sys.exit(1)
    with open(os.environ["COUNTS"], "w") as out:
        for t in os.environ["TABLES"].split():
            n = conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]   # same snapshot as the dump
            out.write(f"{t} {n}\n")
    conn.rollback()
PYEOF
  chmod 600 "$dump" "$counts"
  [ "$(pg_restore --list "$dump" | grep -c ' TABLE DATA ')" -gt 0 ] || die "backup has no table data"
  tmpdb="mda_restore_check_$(date -u +%Y%m%d%H%M%S)"
  runuser -u postgres -- createdb "$tmpdb" || die "cannot create a scratch database for the restore test"
  if ! runuser -u postgres -- pg_restore --no-owner --no-privileges --exit-on-error -d "$tmpdb" < "$dump" >/dev/null 2>"$1/restore-test.log"; then
    runuser -u postgres -- dropdb "$tmpdb" || true
    die "restore test failed (see $1/restore-test.log)"
  fi
  while read -r t expected; do
    restored="$(runuser -u postgres -- psql -X -d "$tmpdb" -tAc "select count(*) from $t" 2>/dev/null || echo ERROR)"
    if [ "$restored" != "$expected" ]; then
      runuser -u postgres -- dropdb "$tmpdb" || true
      die "restore test mismatch on $t (snapshot $expected, restored $restored)"
    fi
    ok "restore test: $t $expected rows (snapshot = restored)"
  done < "$counts"
  runuser -u postgres -- dropdb "$tmpdb"
  ok "database backup verified: $dump ($(du -h "$dump" | cut -f1)), restored into a scratch database and dropped"
}

backup_code_and_config() {  # $1 = backup dir
  local unit
  tar --exclude='__pycache__' -czf "$1/code.tgz" -C "$(dirname "$WD")" "$(basename "$WD")"
  mkdir -p "$1/config"
  for f in $ENVFILES /etc/caddy/Caddyfile; do [ -f "$f" ] && cp -p "$f" "$1/config/" || true; done
  unit="$(systemctl show mda-api -p FragmentPath --value)"; [ -f "$unit" ] && cp -p "$unit" "$1/config/"
  if systemctl cat mda-worker >/dev/null 2>&1; then
    cp -p "$(systemctl show mda-worker -p FragmentPath --value)" "$1/config/"; echo yes > "$1/worker-existed"
  else
    echo no > "$1/worker-existed"
  fi
  # Prior worker state, restored exactly by rollback.
  systemctl is-enabled mda-worker >/dev/null 2>&1 && echo enabled > "$1/worker-enabled" || echo disabled > "$1/worker-enabled"
  [ "$(systemctl is-active mda-worker 2>/dev/null || true)" = active ] && echo active > "$1/worker-active" || echo inactive > "$1/worker-active"
  echo "$WD" > "$1/working-directory"
  chmod -R go-rwx "$1"
  ok "code and configuration preserved in $1 (code.tgz, config/)"
}

snapshot_dates() {  # existing dates and their settings, to prove they are unchanged afterwards
  app_py - <<'PYEOF'
from sqlalchemy import select
import app.models  # noqa: F401
from app.access.clock import get_clock
from app.core.db import session_factory
from app.core.timeutil import local_today
from app.days.models import ActivityDay, Shift
with session_factory()() as db:
    today = local_today(get_clock().now())
    for d in db.scalars(select(ActivityDay).where(ActivityDay.local_date >= today).order_by(ActivityDay.local_date)):
        shifts = sorted(f"{s.kind}:{int(s.self_selectable)}" for s in db.scalars(select(Shift).where(Shift.activity_day_id == d.id)))
        print(d.id, d.local_date, d.kind, d.registration_opens_at.isoformat(), d.registration_closes_at.isoformat(), d.row_version, ",".join(shifts))
PYEOF
}

snapshot_templates() {
  app_py - <<'PYEOF'
from sqlalchemy import select
import app.models  # noqa: F401
from app.core.db import session_factory
from app.days.models import RegistrationTemplate
with session_factory()() as db:
    for t in db.scalars(select(RegistrationTemplate).order_by(RegistrationTemplate.weekday, RegistrationTemplate.valid_from)):
        print(t.id, t.weekday, t.open_days_before, t.open_time, t.close_days_before, t.close_time, t.target_days_before, t.target_time, t.valid_to)
PYEOF
}

verify_dates() {  # $1 = deploy start (ISO, UTC)
  DEPLOY_START="$1" app_py - <<'PYEOF'
import os, sys
from datetime import datetime
from sqlalchemy import func, select
import app.models  # noqa: F401
from app.access import queries
from app.access.clock import get_clock
from app.access.context import load_actor
from app.accounts.models import User
from app.audit.models import AuditEvent
from app.core.db import session_factory
from app.core.timeutil import SATURDAY, local_today, local_weekday
from app.days.auto_open import due_dates
from app.days.models import ActivityDay, RegistrationTemplate, Shift
from app.registration.service import self_service_rights, window_state
now = get_clock().now()
start = datetime.fromisoformat(os.environ["DEPLOY_START"])
problems = 0
with session_factory()() as db:
    templates = list(db.scalars(select(RegistrationTemplate).where(RegistrationTemplate.valid_to.is_(None))))
    due = due_dates(templates, now)
    print(f"   dates whose registration window is open now: {[d.isoformat() for d, _, _ in due]}")
    for d, opens, closes in due:
        day = db.scalar(select(ActivityDay).where(ActivityDay.local_date == d))
        if day is None:
            print(f"   FAIL {d}: missing"); problems += 1; continue
        shifts = {s.kind: s for s in db.scalars(select(Shift).where(Shift.activity_day_id == day.id))}
        auto = db.scalar(select(AuditEvent.id).where(AuditEvent.action == "day_auto_create",
                                                     AuditEvent.object_id == str(day.id))) is not None
        state = window_state(day, now)
        line = f"{d} {['Sun','Mon','Tue','Wed','Thu','Fri','Sat'][local_weekday(d)]} kind={day.kind} {'auto-created' if auto else 'existing'} window={state} shifts=" + \
               ",".join(f"{k}:{'open' if s.self_selectable else 'closed'}" for k, s in sorted(shifts.items()))
        if auto:
            expected = {"morning", "evening"} if local_weekday(d) == SATURDAY else {"evening"}
            if set(shifts) != expected or not all(s.self_selectable for s in shifts.values()):
                print(f"   FAIL {line} (expected {sorted(expected)} open)"); problems += 1; continue
        # Eligible users: the same predicate GET /api/registrations uses.
        eligible = 0
        for uid in db.scalars(select(User.id).where(User.status == "active")):
            actor = load_actor(db, uid, now)
            if actor is None:
                continue
            if db.scalar(select(func.count()).select_from(ActivityDay).where(
                    ActivityDay.id == day.id, queries.registerable_days(actor, now),
                    ActivityDay.latest_published_version_id.is_(None))):
                eligible += 1
        direct = [k for k, s in shifts.items() if s.self_selectable and self_service_rights(day, s, now)["direct"]]
        print(f"   OK   {line}; eligible active users={eligible}; shifts open for direct registration now={sorted(direct)}")
    dup = db.execute(select(ActivityDay.local_date, func.count()).group_by(ActivityDay.station_id, ActivityDay.local_date)
                     .having(func.count() > 1)).all()
    print(f"   duplicate dates: {len(dup)}"); problems += len(dup)
    created = db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "day_auto_create",
                                                                            AuditEvent.created_at >= start))
    print(f"   dates auto-created since deploy start: {created}")
    print(f"   total activity dates: {db.scalar(select(func.count()).select_from(ActivityDay))}")
sys.exit(1 if problems else 0)
PYEOF
}

worker_passes_since() { journalctl -u mda-worker --since "$1" --no-pager 2>/dev/null | grep -c 'pass:' || true; }

# ---------------------------------------------------------------- modes
deploy() {
  local bk="$BACKUP_ROOT/predeploy-$STAMP" start_iso start_local before_dates after_dates before_tpl after_tpl
  start_iso="$(date -u +%Y-%m-%dT%H:%M:%S+00:00)"; start_local="$(date '+%Y-%m-%d %H:%M:%S')"
  preflight
  if [ "${RETENTION_CANDIDATES:-0}" != 0 ] && [ "${ALLOW_RETENTION:-0}" != 1 ]; then
    die "the worker's retention step would purge ${RETENTION_CANDIDATES} old schedule version(s) on its first pass (D-64). Re-run with ALLOW_RETENTION=1 to accept, or decide first."
  fi

  say "1. Backup (before any change)"
  mkdir -p "$bk"; chmod 700 "$BACKUP_ROOT" "$bk"
  backup_database "$bk"
  backup_code_and_config "$bk"

  say "2. Snapshot existing dates and templates"
  before_dates="$(snapshot_dates)"; before_tpl="$(snapshot_templates)"
  printf '%s\n' "$before_dates" > "$bk/dates-before.txt"; printf '%s\n' "$before_tpl" > "$bk/templates-before.txt"
  ok "$(printf '%s\n' "$before_dates" | grep -c . || true) future dates, $(printf '%s\n' "$before_tpl" | grep -c . || true) template rows recorded"

  say "3. Install release files"
  local rel="$bk/release" f dst owner mode
  extract_release "$rel"
  for f in "${REPLACED_FILES[@]}"; do "$PY" -m py_compile "$rel/$f" || die "compile check failed: $f"; done
  for f in "${REPLACED_FILES[@]}"; do
    dst="$WD/${f#backend/}"
    if [ -f "$dst" ]; then owner="$(stat -c %U:%G "$dst")"; mode="$(stat -c %a "$dst")"
    else owner="$(stat -c %U:%G "$(dirname "$dst")")"; mode=644; fi
    install -o "${owner%%:*}" -g "${owner##*:}" -m "$mode" "$rel/$f" "$dst"
    if [ "$(md5sum < "$dst" | cut -c1-32)" = "${RELEASE_SUM[$f]}" ]; then ok "installed $f"; else die "install check failed: $f"; fi
  done

  say "4. Registration templates: add only missing weekdays (approved schedule), keep existing rows"
  app_py -m app.cli init | sed 's/^/   /'
  after_tpl="$(snapshot_templates)"
  while IFS= read -r line; do
    [ -z "$line" ] && continue
    printf '%s\n' "$after_tpl" | grep -qxF "$line" || die "an existing template row changed: $line"
  done <<< "$before_tpl"
  ok "existing template rows unchanged; rows now: $(printf '%s\n' "$after_tpl" | grep -c .)"

  say "5. Restart API"
  systemctl restart mda-api
  require_api_healthy "after restart" "roll back with MODE=rollback BACKUP=$bk"

  say "6. Install and start the worker (automatic restart, enabled at boot)"
  local worker_since; worker_since="$(date '+%Y-%m-%d %H:%M:%S')"   # count only passes of the newly started worker
  extract_release "$rel"   # idempotent, keeps install-worker.sh next to the release
  if systemctl cat mda-worker >/dev/null 2>&1; then systemctl restart mda-worker; ok "existing mda-worker restarted"
  else bash "$rel/deploy/droplet/install-worker.sh" | sed 's/^/   /'; fi
  if systemctl is-enabled mda-worker >/dev/null 2>&1; then ok "enabled at boot"; else die "worker not enabled at boot"; fi
  if [ "$(systemctl show mda-worker -p Restart --value)" = always ]; then ok "Restart=always"; else die "worker Restart policy is not 'always'"; fi
  require_worker_active "after start" "roll back with MODE=rollback BACKUP=$bk"
  echo "   waiting 75 s for recurring passes..."; sleep 75
  local passes; passes="$(worker_passes_since "$worker_since")"
  journalctl -u mda-worker --since "$worker_since" --no-pager | grep -E 'worker started|auto-created|pass:' | tail -8 | sed 's/^/   /'
  if journalctl -u mda-worker --since "$worker_since" --no-pager | grep -qE 'Traceback|pass failed|creation failed'; then
    die "worker logged an error (journalctl -u mda-worker); roll back with MODE=rollback BACKUP=$bk"
  fi
  if [ "$passes" -ge 2 ]; then ok "worker completed $passes passes"; else die "worker completed only $passes passes in 75 s"; fi
  require_worker_active "after recurring passes"

  say "7. Verify dates, shifts and eligibility"
  verify_dates "$start_iso" || die "verification found problems (above)"

  say "8. Existing dates unchanged"
  after_dates="$(snapshot_dates)"
  while IFS= read -r line; do
    [ -z "$line" ] && continue
    printf '%s\n' "$after_dates" | grep -qxF "$line" || die "an existing date changed: $line"
  done <<< "$before_dates"
  ok "all $(printf '%s\n' "$before_dates" | grep -c . || true) previously existing future dates are unchanged"

  say "9. Repeated passes create no duplicates"
  local n1 n2
  n1="$(printf '%s\n' "$after_dates" | grep -c . || true)"; sleep 65
  n2="$(snapshot_dates | grep -c . || true)"
  if [ "$n1" = "$n2" ]; then ok "future dates stable across further passes ($n2)"
  else echo "   note: future dates changed from $n1 to $n2 (a registration window opened meanwhile); re-verifying"; fi
  if verify_dates "$start_iso" >/dev/null; then ok "no duplicates, rules still hold"; else die "verification failed after further passes"; fi
  echo "   last pass: $(journalctl -u mda-worker -n 50 --no-pager | grep 'pass:' | tail -1 | sed 's/.*pass: //')"

  say "10. Final health"
  require_api_healthy "final"
  require_worker_active "final"
  echo
  echo "DEPLOYED. Backup and rollback material: $bk"
  echo "Rollback (code + worker): ssh root@<droplet> 'MODE=rollback BACKUP=$bk bash -s' < deploy/droplet/deploy-auto-open.sh"
}

rollback() {
  local bk="${BACKUP:-}" tmp f src dst prior_existed prior_enabled prior_active
  [ -n "$bk" ] && [ -f "$bk/code.tgz" ] || die "set BACKUP=/var/backups/mda/predeploy-<stamp>"
  prior_existed="$(cat "$bk/worker-existed" 2>/dev/null || echo unknown)"
  prior_enabled="$(cat "$bk/worker-enabled" 2>/dev/null || echo unknown)"
  prior_active="$(cat "$bk/worker-active" 2>/dev/null || echo unknown)"
  say "Rollback from $bk (code and worker only; the database is not changed)"
  echo "   worker before the release: exists=$prior_existed enabled=$prior_enabled active=$prior_active"

  # 1. Stop any running worker first, so it never runs half-restored code.
  if systemctl cat mda-worker >/dev/null 2>&1; then
    systemctl stop mda-worker || true
    if [ "$(systemctl is-active mda-worker 2>/dev/null || true)" = active ]; then die "could not stop mda-worker"; fi
    ok "worker stopped"
  fi

  # 2. Restore the code files.
  tmp="$(mktemp -d)"; tar -xzf "$bk/code.tgz" -C "$tmp"
  for f in "${REPLACED_FILES[@]}"; do
    src="$tmp/$(basename "$WD")/${f#backend/}"; dst="$WD/${f#backend/}"
    if [ -f "$src" ]; then cp -p "$src" "$dst"; ok "restored $f"
    else rm -f "$dst"; ok "removed $f (not in the previous release)"; fi
  done
  rm -rf "$tmp"

  # 3. Restore the worker unit and its prior enabled/running state.
  case "$prior_existed" in
    no)
      if systemctl cat mda-worker >/dev/null 2>&1; then
        systemctl disable mda-worker >/dev/null 2>&1 || true
        rm -f /etc/systemd/system/mda-worker.service; systemctl daemon-reload
        ok "mda-worker removed (it did not exist before the release)"
      fi ;;
    yes)
      cp -p "$bk/config/mda-worker.service" /etc/systemd/system/mda-worker.service; systemctl daemon-reload
      if [ "$prior_enabled" = enabled ]; then systemctl enable mda-worker >/dev/null 2>&1; else systemctl disable mda-worker >/dev/null 2>&1 || true; fi
      if [ "$prior_active" = active ]; then systemctl start mda-worker; fi
      ok "mda-worker unit restored (enabled=$prior_enabled, active=$prior_active)" ;;
    *) die "backup has no record of the worker's prior state" ;;
  esac

  # 4. Restart the API and verify health and the restored worker state.
  systemctl restart mda-api
  require_api_healthy "after rollback"
  local now_active now_enabled
  if [ "$prior_existed" = yes ]; then
    sleep 3
    now_active="$(systemctl is-active mda-worker 2>/dev/null || true)"
    now_enabled="$(systemctl is-enabled mda-worker >/dev/null 2>&1 && echo enabled || echo disabled)"
    [ "$now_enabled" = "$prior_enabled" ] || die "worker enabled state is $now_enabled, expected $prior_enabled"
    if [ "$prior_active" = active ]; then
      [ "$now_active" = active ] || die "worker should be running again but is $now_active"
    else
      [ "$now_active" != active ] || die "worker is running but was not running before"
    fi
    ok "worker state matches the state before the release (enabled=$now_enabled, active=$now_active)"
  elif systemctl cat mda-worker >/dev/null 2>&1; then
    die "mda-worker still exists after rollback"
  fi
  echo "   Dates created automatically stay (harmless rows; audit action day_auto_create)."
  echo "   Full database restore, only if really needed (overwrites everything since the backup):"
  echo "     systemctl stop mda-api; pg_restore --clean --if-exists --no-owner -d \"<MDA_DATABASE_URL as postgresql://...>\" $bk/db.dump; systemctl start mda-api"
  echo
  echo "ROLLED BACK. Code and worker are as before $bk."
}

backup_only() {
  local bk="$BACKUP_ROOT/manual-$STAMP"
  mkdir -p "$bk"; chmod 700 "$BACKUP_ROOT" "$bk"
  say "Verified database backup (no other change)"
  backup_database "$bk"
  echo
  echo "BACKUP VERIFIED: $bk/db.dump"
}

case "$MODE" in
  preflight) preflight ;;
  deploy) deploy ;;
  rollback) rollback ;;
  backup) backup_only ;;
  *) die "MODE must be preflight, deploy, backup or rollback" ;;
esac
