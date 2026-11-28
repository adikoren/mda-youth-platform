#!/usr/bin/env bash
# Read-only audit of the production Droplet. Changes nothing, prints no secret values.
#
# Run from your Mac (in the project folder):
#   ssh root@188.166.161.195 'bash -s' < scripts/droplet-audit.sh > droplet-audit.txt
# Then read droplet-audit.txt (or share it). Environment variables are listed by NAME only,
# except a few non-secret settings whose values are shown.
set -u
export LC_ALL=C

section() { printf '\n===== %s =====\n' "$1"; }
have() { command -v "$1" >/dev/null 2>&1; }

section "host"
date -u +"utc now: %Y-%m-%d %H:%M:%S"
TZ=Asia/Jerusalem date +"Israel now: %Y-%m-%d %H:%M:%S %Z"
hostname; uptime
. /etc/os-release 2>/dev/null && echo "os: $PRETTY_NAME"
nproc | sed 's/^/cpus: /'
free -m | sed -n '1,3p'
df -h / | tail -1 | awk '{print "disk /: used " $3 " of " $2 " (" $5 ")"}'

section "clock sync (opening times depend on it)"
if have timedatectl; then timedatectl show -p NTPSynchronized -p Timezone 2>/dev/null; fi

section "systemd services"
for u in mda-api mda-worker caddy postgresql nginx; do
  printf '%-12s active=%-10s enabled=%s\n' "$u" "$(systemctl is-active "$u" 2>/dev/null)" "$(systemctl is-enabled "$u" 2>/dev/null)"
done
systemctl list-units --type=service --all --no-legend 2>/dev/null | grep -i -E 'mda|postgres|caddy|backup' || true

section "mda unit files (paths and restart policy; no secrets)"
for u in mda-api mda-worker; do
  if systemctl cat "$u" >/dev/null 2>&1; then
    echo "--- $u"
    systemctl show "$u" -p User -p WorkingDirectory -p ExecStart -p EnvironmentFiles -p Restart -p RestartUSec -p NRestarts 2>/dev/null \
      | sed 's/ ; .*//' | cut -c1-200
  else
    echo "--- $u: NOT INSTALLED"
  fi
done

section "worker activity (last passes)"
if systemctl cat mda-worker >/dev/null 2>&1; then
  journalctl -u mda-worker --since "-15 min" --no-pager 2>/dev/null | grep -E 'pass:|auto-created|failed|Traceback' | tail -8
  echo "passes in last 15 min: $(journalctl -u mda-worker --since '-15 min' --no-pager 2>/dev/null | grep -c 'pass:')"
else
  echo "no mda-worker service: dates do not open automatically, reminders and the outbox are not processed"
  pgrep -af 'app.notifications.worker' || echo "no worker process running at all"
fi

section "api errors (last 24 h, counts only)"
journalctl -u mda-api --since "-24 h" --no-pager 2>/dev/null | grep -c -E 'ERROR|Traceback' | sed 's/^/error lines: /'

section "deployed code"
WD="$(systemctl show mda-api -p WorkingDirectory --value 2>/dev/null)"
echo "api working directory: ${WD:-unknown}"
if [ -n "$WD" ]; then
  ROOT="$(cd "$WD" && git rev-parse --show-toplevel 2>/dev/null || true)"
  if [ -n "$ROOT" ]; then
    (cd "$ROOT" && echo "git commit: $(git log -1 --format='%h %ci %s')" && echo "local changes: $(git status --porcelain | wc -l) files")
  else
    echo "not a git checkout"
  fi
  [ -f "$WD/app/days/auto_open.py" ] && echo "auto-open feature (D-85): present" || echo "auto-open feature (D-85): MISSING in deployed code"
fi

section "environment file (/etc/mda/env): names only"
ENVF=/etc/mda/env
if [ -f "$ENVF" ]; then
  stat -c 'mode=%a owner=%U:%G' "$ENVF"
  grep -E '^[A-Z_]+=' "$ENVF" | cut -d= -f1 | sort | tr '\n' ' '; echo
  for k in MDA_COOKIE_SECURE MDA_EMAIL_MODE MDA_PUSH_CHANNEL MDA_TIMEZONE MDA_WORKER_POLL_SECONDS MDA_PUBLIC_BASE_URL; do
    v="$(grep -E "^$k=" "$ENVF" | tail -1 | cut -d= -f2-)"
    echo "$k=${v:-<not set>}"
  done
  for k in MDA_DATABASE_URL MDA_VAPID_PRIVATE_KEY_PATH MDA_VAPID_PUBLIC_KEY MDA_EMAIL_FROM_ADDRESS \
           MDA_MAILJET_API_KEY MDA_RESEND_API_KEY MDA_GOOGLE_CLIENT_ID MDA_GOOGLE_CLIENT_SECRET; do
    grep -qE "^$k=." "$ENVF" && echo "$k: set" || echo "$k: NOT set"
  done
  KEY="$(grep -E '^MDA_VAPID_PRIVATE_KEY_PATH=' "$ENVF" | cut -d= -f2-)"
  [ -n "$KEY" ] && stat -c 'vapid private key file: mode=%a owner=%U' "$KEY" 2>/dev/null
else
  echo "$ENVF not found"
fi

section "database"
if have psql; then
  sudo -u postgres psql -tAc "select version()" 2>/dev/null | cut -c1-60
  sudo -u postgres psql -tAc "select datname, pg_size_pretty(pg_database_size(datname)) from pg_database where datname not like 'template%'" 2>/dev/null
  sudo -u postgres psql -d mda -tAc "select 'alembic: '||version_num from alembic_version" 2>/dev/null
  sudo -u postgres psql -d mda -tAc "select 'activity dates from today: '||count(*) from activity_days where local_date >= current_date" 2>/dev/null
  sudo -u postgres psql -d mda -tAc "select 'users by status: '||string_agg(status||'='||n, ', ') from (select status, count(*) n from users group by status) s" 2>/dev/null
  sudo -u postgres psql -d mda -tAc "select 'outbox by status: '||coalesce(string_agg(status||'='||n, ', '),'empty') from (select status, count(*) n from notification_outbox group by status) s" 2>/dev/null
  sudo -u postgres psql -d mda -tAc "select 'push subscriptions: '||count(*) from push_subscriptions" 2>/dev/null
  ss -ltnp 2>/dev/null | grep -E ':5432' | awk '{print "postgres listens on: " $4}'
fi

section "backups"
crontab -l 2>/dev/null | grep -i -E 'pg_dump|backup' || echo "no backup entry in root crontab"
ls /etc/cron.d 2>/dev/null | tr '\n' ' '; echo
systemctl list-timers --all --no-legend 2>/dev/null | grep -i -E 'backup|pg_dump|mda' || echo "no backup timer"
for d in /var/backups/mda /var/backups/postgresql /root/backups /opt/mda/backups; do
  [ -d "$d" ] && { echo "$d:"; ls -lt "$d" | head -4; }
done
echo "DigitalOcean Droplet backups/snapshots are configured in the DO control panel (not visible from here)."

section "web server (Caddy)"
for f in /etc/caddy/Caddyfile; do
  [ -f "$f" ] && { echo "--- $f"; grep -v -E '^\s*#' "$f" | sed '/^\s*$/d' | head -40; }
done

section "security basics"
if have ufw; then ufw status 2>/dev/null | head -12; else echo "ufw not installed"; fi
sshd -T 2>/dev/null | grep -E '^(passwordauthentication|permitrootlogin|pubkeyauthentication) '
systemctl is-active unattended-upgrades 2>/dev/null | sed 's/^/unattended-upgrades: /'
[ -f /var/run/reboot-required ] && echo "REBOOT REQUIRED (pending updates)" || echo "no reboot pending"
systemctl is-active fail2ban 2>/dev/null | sed 's/^/fail2ban: /'

section "end"
