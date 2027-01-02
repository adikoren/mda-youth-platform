# Deployment: DigitalOcean Droplet (production)

Status: 2026-12-31. The application runs on the DigitalOcean **Droplet** `mda-app-6usd` (IP 165.22.16.233). The database is on **Aiven PostgreSQL** since 2026-12-28 (D-105). Public address: **https://youthrishon.com** (`www` is served by the same site). Do not provision another server or change providers without a new decision.

> **Do not release `main` to this database yet.** Production does not run `main`. Since 2026-12-31 08:55 UTC it runs commit `d47ee0b` (branch `feature/remove-private-summaries`, remove private summaries), which is one commit on top of `266e8fb` (in `main`) and is itself not in `main`. Its migration `0005_drop_personal_notes` uses the same revision id as `main`'s `0005_volunteer_participation`. The database records `0005`, so Alembic run from `main` would treat `main`'s 0005 as already applied and skip it: the `volunteer_participation` table would never be created. `main` also still has the private-summary code, whose table has been dropped. The two histories have to be reconciled first, by an owner decision.

This file replaces the earlier App Platform plan (D-87). That plan is in git history (`git show e9869a3^:docs/DEPLOYMENT.md`).

Each status is one of:
- **Verified**: checked on the date given, by a command, a public request or the provider's API.
- **Open**: checked on the date given, and found missing or wrong.
- **Unknown**: not checked, or cannot be checked with the access used here.

This repository is public, so host hardening details (SSH settings, patch level, locations of data copies) are not recorded here. Read them on the server with section 4.

## 1. Current state

State of production at 2026-12-31, after the 08:55 UTC release.

| Item | Status | Evidence |
|---|---|---|
| Public site and HTTPS | Verified 2026-12-31 | `/api/health` → 200 `{"ok":true}` on `youthrishon.com`, `www` and `165-22-16-233.sslip.io`. HTTP answers 308 to HTTPS. |
| Host | Verified 2026-12-31 | `mda-app-6usd`, `s-1vcpu-1gb`, Frankfurt, Ubuntu 24.04.5. No swap. Disk 14% used. |
| Old Droplet `mda-prod` (188.166.161.195) | Open 2026-12-31 | D-105 calls it stopped, but DigitalOcean reports it `active`, and it answers with a redirect to `youthrishon.com`. |
| `mda-api`, `mda-worker`, `caddy` | Verified 2026-12-31 | All active and enabled. 29 worker passes in 15 minutes, no API error lines in 24 hours. |
| Deployed API code | Verified 2026-12-31 | `app/`, `migrations/`, `alembic.ini` and `requirements.txt` in `/opt/mda` match `d47ee0b` by SHA-256 (command in 4.3). |
| Deployed frontend build | Verified 2026-12-31 | `/opt/mda/web` matches a build of `d47ee0b` file for file, apart from the macOS files in the next row. Published 08:54 UTC. |
| macOS `._*` files in the web root | Open 2026-12-31 | Copied with the build and publicly served (`/._index.html` → 200). `scripts/build-release.sh` leaves them out. |
| `main` compared with production | Open 2026-12-31 | `main` has migrations up to 0012 and none of them after 0004 is applied. See the warning above. |
| Database | Verified 2026-12-31 | Aiven, PostgreSQL 18.7, alembic `0005` (`drop_personal_notes`). No `personal_notes` table. An active admin exists. No local PostgreSQL is running. |
| Release marker | Open 2026-12-31 | No `/opt/mda/RELEASE`: the release script (section 6) has not been used on this server. |
| Email provider | Verified 2026-12-31 | `MDA_EMAIL_MODE=resend`, API key and sender address are set, and the Resend code is deployed. |
| Resend sending domain | Verified 2026-12-31 | Resend reports `youthrishon.com` verified, sending enabled. |
| Password-reset email from this server | Unknown | Resend shows reset emails delivered on 2026-12-04 and 2026-12-05, before the move, and no email since. |
| Google sign-in | Verified 2026-12-31 (on) | `/api/auth/capabilities` → `{"google":true}`; `/api/auth/google/start` → 302. Client id and secret are set. |
| A complete Google sign-in | Unknown | Not tried. |
| Scheduling notifications | Verified 2026-12-31 (not sent) | `MDA_PUSH_CHANNEL` is not set; all 110 outbox rows are `simulated`. |
| Security headers | Open 2026-12-31 | Absent on `https://youthrishon.com/`: `Strict-Transport-Security`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`. `server: Caddy` is exposed. |
| `sw.js` cache header | Open 2026-12-31 | No `Cache-Control`. |
| `manifest.webmanifest` type | Open 2026-12-31 | No `Content-Type` header. |
| Database dump from before the 2026-12-31 release | Verified 2026-12-31 (exists) | On the Droplet, readable by root only. It includes the dropped table. |
| Restoring that dump | Unknown | Not restore-tested here. |
| Scheduled database backups | Open 2026-12-31 | No cron job or timer dumps the database. |
| Aiven's own backups | Unknown | Needs the Aiven console. |
| Droplet backups and snapshots | Open 2026-12-31 | DigitalOcean reports none, and no backup window. |
| Monitoring and alerts | Open 2026-12-31 | DigitalOcean has no uptime check, alert rule or notification channel. |
| External monitoring elsewhere | Unknown | Not checked. |
| Firewall | Verified 2026-12-31 | DigitalOcean firewall `mda-app-web`: inbound 22, 80 and 443 from anywhere. `ufw` is inactive. The API listens on 127.0.0.1 only. |
| SSH settings | Verified 2026-12-31 | Password login is off. Other settings: 4.7. |
| Time and updates | Verified 2026-12-31 | NTP synchronised. `unattended-upgrades` active. |
| Pending updates | Open 2026-12-31 | See 4.7. |
| `/etc/mda/env` | Verified 2026-12-31 | Mode 640, `root:mda`. |

## 2. Caddy

### 2.1 Current layout (read from the server, 2026-12-31)

```caddy
youthrishon.com, www.youthrishon.com, 165-22-16-233.sslip.io {
    encode gzip

    handle /api/* {
        reverse_proxy 127.0.0.1:8000
    }

    handle {
        root * /opt/mda/web
        try_files {path} /index.html
        file_server
    }
}
```

One block serves all three names. There is no redirect block on this server.

### 2.2 Security and caching headers: the correct place

Add these to that single block:

```caddy
youthrishon.com, www.youthrishon.com, 165-22-16-233.sslip.io {
    encode gzip

    header {
        Strict-Transport-Security "max-age=300"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
        Referrer-Policy "same-origin"
        -Server
    }
    @manifest path /manifest.webmanifest
    header @manifest Content-Type "application/manifest+json"
    @sw path /sw.js
    header @sw Cache-Control "no-cache"

    handle /api/* {
        reverse_proxy 127.0.0.1:8000
    }

    handle {
        root * /opt/mda/web
        try_files {path} /index.html
        file_server
    }
}
```

HSTS starts at `max-age=300` (five minutes). Raise it to `31536000` only after HTTPS has been stable for a while, because browsers keep HSTS for the stated time.

Apply only after review and a backup of the file:

```bash
cp -a /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak-$(date +%F-%H%M)
caddy validate --config /etc/caddy/Caddyfile && systemctl reload caddy
```

Then re-check the headers with the public command in 4.9.

## 3. Scripts in the repository

All of these are on `main` (checked 2026-12-31).

| Script | What it does | Limits |
|---|---|---|
| `scripts/build-release.sh` | Builds one commit (backend, migrations, frontend) into a `.tar.gz` with a checksum. Runs on the Mac. | Needs Node and npm. |
| `deploy/droplet/deploy-release.sh` | Preflight, backup, deploy and rollback on the Droplet (section 6). | Stops at preflight today: the database is at `0005` and it expects `0004`. |
| `deploy/droplet/install-worker.sh` | Creates the `mda-worker` unit from the `mda-api` unit. | Leaves an existing unit alone unless `FORCE=1`. |
| `deploy/droplet/deploy-auto-open.sh` | The 2026-11-28 release script. | Obsolete; see the note in that release's section. |
| `scripts/droplet-audit.sh` | Read-only server check. | Its database section reads a local PostgreSQL, so it prints nothing now that the database is on Aiven. Use 4.4. |

The installed `mda-worker` unit (read 2026-12-31) has the same user, directory, environment file and command that `install-worker.sh` would write. It lacks that script's header comment and `After=postgresql.service`.

## 4. Read-only verification

Nothing below modifies the server. Commands run as root on the Droplet (`ssh root@165.22.16.233`) unless marked otherwise. They do not print secret values; still check the output before sharing it. `scripts/droplet-audit.sh` covers most of them in one run, from the Mac:

```bash
ssh root@165.22.16.233 'bash -s' < scripts/droplet-audit.sh > droplet-audit.txt
```

### 4.1 Services and the worker

```bash
systemctl is-active mda-api mda-worker caddy
systemctl status mda-worker --no-pager | head -15
journalctl -u mda-worker --since "10 min ago" --no-pager | grep -c 'pass:'   # about 20 expected (one about every 30 s)
journalctl -u mda-worker -n 5 --no-pager
systemctl cat mda-worker --no-pager
```

### 4.2 API unit and working directory

```bash
systemctl cat mda-api --no-pager
systemctl show mda-api -p WorkingDirectory -p ExecStart -p User --no-pager
```

### 4.3 Deployed code (on the Mac, in the project folder)

`/opt/mda` is not a git checkout, so compare file checksums with a commit. Set `C` to the commit to compare with:

```bash
C=d47ee0b
tmp=$(mktemp -d) && git archive "$C" backend | tar -x -C "$tmp"
diff <(ssh root@165.22.16.233 'cd /opt/mda && find app migrations alembic.ini requirements.txt -type f ! -path "*__pycache__*" -exec sha256sum {} + | LC_ALL=C sort -k2' | awk '{print $1,$2}') \
     <(cd "$tmp/backend" && find app migrations alembic.ini requirements.txt -type f -exec shasum -a 256 {} + | LC_ALL=C sort -k2 | awk '{print $1,$2}') && echo "server matches $C"
```

### 4.4 Database revision and admins

The database is on Aiven. This connects as the service user, in a read-only transaction:

```bash
bash <<'OUTER'
export PYTHONDONTWRITEBYTECODE=1
export MDA_DATABASE_URL="$(sed -n 's/^MDA_DATABASE_URL=//p' /etc/mda/env | sed "s/^[\"']//; s/[\"']$//")"
cd /opt/mda && runuser -u mda -- env HOME="$(getent passwd mda | cut -d: -f6)" venv/bin/python - <<'PY'
import os, psycopg
url = os.environ["MDA_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
try:
    c = psycopg.connect(url, connect_timeout=10, options="-c default_transaction_read_only=on")
    print("PostgreSQL", c.info.server_version // 10000, "| alembic", c.execute("select version_num from alembic_version").fetchone()[0])
    print("active admins:", c.execute("select count(distinct r.user_id) from authority_roles r join users u on u.id = r.user_id where r.role = 'admin' and r.valid_to is null and u.status = 'active'").fetchone()[0])
except Exception as e:
    print("check failed:", type(e).__name__)  # the message is not printed: it can contain connection details
PY
OUTER
```

### 4.5 Environment: names and non-secret settings

```bash
awk -F= '/^[A-Z_]+=/{print $1}' /etc/mda/env | sort          # names only
grep -E '^MDA_(EMAIL_MODE|EMAIL_FROM_ADDRESS|PUBLIC_BASE_URL|COOKIE_SECURE)=' /etc/mda/env
grep -cE '^MDA_RESEND_API_KEY=.+' /etc/mda/env                # 1 = set, 0 = not set (value is not shown)
stat -c '%A %U:%G %n' /etc/mda/env
```

### 4.6 Caddy

```bash
systemctl is-active caddy
caddy validate --config /etc/caddy/Caddyfile
cat /etc/caddy/Caddyfile
ss -ltnp | grep -E ':(80|443)\b'
```

### 4.7 Firewall, SSH, time, updates

```bash
ufw status verbose 2>/dev/null || nft list ruleset 2>/dev/null | head -40
sshd -T 2>/dev/null | grep -E '^(passwordauthentication|permitrootlogin|pubkeyauthentication) '
timedatectl show -p NTPSynchronized --value
[ -f /var/run/reboot-required ] && cat /var/run/reboot-required || echo "no reboot pending"
```

The DigitalOcean cloud firewall is not visible from inside the Droplet. Check it in the DigitalOcean panel.

### 4.8 Backups and scheduled jobs

```bash
systemctl list-timers --all --no-pager
crontab -l 2>/dev/null; ls /etc/cron.d /etc/cron.daily 2>/dev/null
ls -la /var/backups /var/backups/mda 2>/dev/null
df -h / && free -m && uptime
```

Droplet snapshots and backups are visible only in the DigitalOcean panel, and database backups of the Aiven service only in the Aiven console.

### 4.9 Public checks (any machine)

```bash
curl -sS https://youthrishon.com/api/health
curl -sI https://youthrishon.com/api/health | head -3
curl -sS https://youthrishon.com/api/auth/capabilities
curl -sI https://youthrishon.com/ | grep -iE '^(strict-transport|x-content-type|x-frame|referrer-policy|server):'
curl -sI https://youthrishon.com/sw.js | grep -i '^cache-control'
```

## 5. Checklist

Update this list from the section 4 output, not from older documents.

1. **Reconcile `main` with production.** Open (2026-12-31). Bring the private-summaries removal into `main` and settle the two `0005` migrations. Whatever is chosen has to work on a database that already records `0005`, has no `personal_notes` table and has no `volunteer_participation` table. The label D-104 is also used twice: `docs/DECISIONS.md` gives it to the OpenRouter testing model.
2. **Worker running.** Verified 2026-12-31.
3. **Current `main` on the server.** Open (2026-12-31). Blocked by item 1.
4. **Email mode `resend` on the server.** Verified 2026-12-31.
5. **One real reset email from this server.** Unknown. Follow 8.2, sending to the owner's own address.
6. **Security headers and `Server` header.** Open (2026-12-31). Apply section 2.2 after review.
7. **`sw.js` no-cache and manifest type.** Open (2026-12-31). Same change as 6.
8. **Scheduled database backups.** Open (2026-12-31). Decide the destination (Aiven's backups, a nightly `pg_dump` to Spaces, or both).
9. **Restore test of a backup.** Unknown. Do one before real data.
10. **Monitoring.** Open (2026-12-31). An uptime check on `https://youthrishon.com/api/health`, and an alert when the worker stops passing.
11. **Firewall, SSH, updates, NTP.** Verified 2026-12-31. Applying the pending updates is Open (2026-12-31).
12. **Google sign-in.** Verified 2026-12-31 (on). A complete sign-in is Unknown.
13. **Phone notifications for scheduling events.** Open (2026-12-31). Not configured; application work, not server work.
14. **Demo data removed.** Unknown. An active admin exists (verified 2026-12-31).
15. **Old Droplet.** Open (2026-12-31). Still powered on; destroying it needs the owner's approval (D-105).
16. **macOS `._*` files in `/opt/mda/web`.** Open (2026-12-31).

## Release 2026-11-28: automatic date opening (D-85) and Saturday morning (D-86)

> **Historical. Do not run it against production.** Automatic opening is already on the server (`app/days/auto_open.py` is deployed and the worker runs; verified 2026-12-31). The script expects migration `0002` and files built from commit `903d603`, so it does not fit the current server. Releases now follow section 6.

The script runs on the Droplet as root and embeds the three changed backend files and `install-worker.sh`. The steps below describe what it did.

```bash
# On the Mac, in the project folder:
ssh root@165.22.16.233 'MODE=preflight bash -s' < deploy/droplet/deploy-auto-open.sh   # read-only
ssh root@165.22.16.233 'MODE=deploy bash -s'    < deploy/droplet/deploy-auto-open.sh
# Only if needed:
ssh root@165.22.16.233 'MODE=rollback BACKUP=/var/backups/mda/predeploy-<stamp> bash -s' < deploy/droplet/deploy-auto-open.sh
```

### Preflight

Preflight changes nothing. It reports:

- the service paths and API health; an unhealthy API fails preflight;
- that each deployed file matches the expected base by checksum (deploy refuses to overwrite anything else);
- the migration revision;
- the current registration templates, and any weekday without one;
- future dates, users, push subscriptions and outbox counts;
- how many old schedules the worker's retention step would purge.

### Deploy

1. **Backup:**
   - `pg_dump -Fc` runs inside an exported **snapshot**, and row counts of 12 main tables are read in that same snapshot.
   - The dump is restored into a scratch database, the scratch counts must equal the snapshot counts, and the scratch database is dropped.
   - Concurrent writes during the backup therefore cannot cause a false mismatch; the live database is never compared.
   - The code folder, `/etc/mda/env`, the unit files and the Caddyfile are archived, together with the worker's prior state (exists / enabled / running), to `/var/backups/mda/predeploy-<stamp>/` (root only).
2. **Snapshot:** existing future dates and template rows are recorded.
3. **Install:** the release files are installed with the original owner and mode, after a compile check.
4. **Templates:** `app.cli init` adds only missing weekday templates. Deploy stops if any existing row changed.
5. **API:** restarted. The health check must answer `{"ok": true}` within 30 s, otherwise deploy stops.
6. **Worker:** installed (or restarted) with `Restart=always` and enabled at boot. It must be active, and at least 2 passes of the newly started worker must appear with no error.
7. **Verification:**
   - every date whose window is open now exists;
   - auto-created dates have evening only, or morning and evening on Saturday, all open;
   - eligible active users are counted with the same predicate `GET /api/registrations` uses;
   - there are no duplicate dates;
   - previously existing dates are unchanged;
   - further passes create nothing.
8. **Final checks:** API healthy and worker active again.

Deploy stops if the retention step would purge anything (D-64), unless `ALLOW_RETENTION=1` is set.

**Exit status:** `0` only if every check passed. Any failed check stops the script with status `1` and a `STOPPED:` line. `OK` is printed only for passed checks, and `DEPLOYED` / `ROLLED BACK` / `BACKUP VERIFIED` only at the end of a fully successful run.

`MODE=backup` makes the same verified backup on its own (to `/var/backups/mda/manual-<stamp>/`) and changes nothing else.

### Rollback

1. Stops any running worker **first**, so it never runs half-restored code.
2. Restores the three files.
3. Restores the worker to its state before the release: removed if it did not exist; otherwise its unit file, enabled/disabled and running/stopped exactly as recorded.
4. Restarts the API and checks that it is healthy and that the worker state matches. Otherwise it exits 1.

The database is not touched; dates that were created automatically, and templates that were added, remain. A full database restore command is printed. Use it only if really needed.

### Tested failure paths (simulated production, 2026-11-28)

| Scenario | Result |
|---|---|
| Backup while about 70 000 rows were inserted concurrently | exit 0; snapshot 2 843 rows = restored 2 843, while live already had 5 204 |
| Restore step fails | exit 1, `STOPPED: restore test failed`, no scratch database left |
| API does not come back after the deploy restart | exit 1 at step 5, no `DEPLOYED`; a following rollback exits 0 |
| Worker does not start | exit 1, `mda-worker is not active`; rollback removes the new worker |
| Pre-existing worker (enabled, running old code) | deploy exit 0; rollback stops it first, restores the old code, and leaves it enabled and running |
| Rollback while the API stays down | exit 1, no `ROLLED BACK`; a second rollback exits 0 |
| Rollback when the worker had been stopped and disabled | stays stopped and disabled, exit 0 |
| Preflight with the API down | exit 1 |

### Side effects to expect

- (Recorded on 2026-11-28.) Openings from the last 2 days create in-app "ההרשמה נפתחה" messages for eligible users.
- Queued outbox rows are marked `simulated`. No phone or email is sent: there is no phone channel, and there were 0 push subscriptions on 2026-11-28.

## 6. Releasing new code

> **Blocked (2026-12-31)** until checklist item 1 is done. Preflight stops with `migration revision is 0005, expected 0004`, which is correct. Do not set `EXPECTED_MIGRATION=0005` for an artifact built from `main`.

A release is one commit, built on the Mac and installed by `deploy/droplet/deploy-release.sh`. Production changes need the owner's approval.

```bash
bash scripts/build-release.sh <commit>
```

```bash
ssh root@165.22.16.233 'mkdir -p /root/releases'
```

```bash
scp release-out/mda-release-<sha>.tar.gz release-out/mda-release-<sha>.tar.gz.sha256 root@165.22.16.233:/root/releases/
```

```bash
ssh root@165.22.16.233 'MODE=preflight ARTIFACT=/root/releases/mda-release-<sha>.tar.gz bash -s' < deploy/droplet/deploy-release.sh
```

```bash
ssh root@165.22.16.233 'MODE=deploy ARTIFACT=/root/releases/mda-release-<sha>.tar.gz bash -s' < deploy/droplet/deploy-release.sh
```

| Mode | Effect |
|---|---|
| `preflight` (default) | Read-only: services, migration revision, `pg_dump` version, retention, disk, artifact checksum. |
| `backup` | Verified database dump plus copies of code, web, env file, Caddyfile and units, in `/var/backups/mda/predeploy-<stamp>/`. |
| `deploy` | Preflight and backup, then stops the services, installs requirements, swaps code, runs `alembic upgrade head`, swaps the web build, starts and checks. There is downtime. |
| `rollback` | `BACKUP=<dir>`: code and web back to the backup. The database is not touched. |
| `rollback-db` | `BACKUP=<dir> CONFIRM=restore-db`: restores the database. Everything written since the backup is lost. |

`EXPECTED_MIGRATION` must be the revision the database is at before the release. Change it only after checking by hand (4.4).

The 2026-12-31 release was not made with these scripts: there is no `/opt/mda/RELEASE`, `/var/backups/mda` or `/root/releases`. It left a database dump and the previous folders beside the new ones (`app.pre-d104-*`, `migrations.pre-d104-*`, `web.pre-d104-*`, `web.replaced-*`). Its steps are not recorded in the repository.

Publication of schedules stays manual. Nothing here publishes anything.

## 7. Operating rules

- **One API process.** The login rate limit (D-09) and the password-hashing limit (D-52) live in process memory.
- **One worker is enough.** A second one is safe: there is an advisory lock, and the outbox dedup keys are unique.
- **Server time** must be NTP-synchronised. Opening times are computed in Asia/Jerusalem from UTC.
- **Secrets** live only in `/etc/mda/env` and key files on the server. Never in Git or chat.

## 8. Password reset through Resend

Merged into `main` and deployed (verified 2026-12-31). Resend is the only email provider, and no Mailjet, Gmail or Brevo variable is in `/etc/mda/env`.

### 8.1 Production environment (`/etc/mda/env`)

Values are entered by the owner on the server, never in chat or Git:

```
MDA_EMAIL_MODE=resend
MDA_RESEND_API_KEY=<production Resend key, sending access only>
MDA_EMAIL_FROM_ADDRESS=notifications@youthrishon.com
MDA_PUBLIC_BASE_URL=https://youthrishon.com
MDA_COOKIE_SECURE=true
```

### 8.2 End-to-end test (owner). Not yet done from this server

1. Open `https://youthrishon.com/login`, choose "שכחתי סיסמה", enter the owner's registered address. The screen shows the neutral message.
2. Within a few minutes, the email arrives from `notifications@youthrishon.com` with the reset link. Check the inbox and spam.
3. Open the link, set a new password, and sign in with it. The old password must fail.
4. Check the Resend dashboard (**Emails**): the message shows as delivered, and its id matches the id in the server log:

   ```bash
   journalctl -u mda-api --since "15 min ago" --no-pager | grep -E 'resend|password reset'
   ```

5. Negative check: enter an address that is not registered. The screen shows the same neutral message, and no new email appears in Resend.

### 8.3 Undoing an environment change

`cp -a /etc/mda/env.bak-<stamp> /etc/mda/env && systemctl restart mda-api mda-worker`. An old mode value in the environment is refused by the code, so this never sends through a closed provider.

## Worker and automatic registration dates (D-85)

The worker (`app.notifications.worker`, service `mda-worker`) opens registration dates at their configured time, sends reminders and delivers the outbox. Registration opens automatically only while the worker runs. Check its log after every deploy: a `pass:` line means it is running. `MDA_WORKER_POLL_SECONDS` is limited to 5 to 60 seconds.

## Migration history and rollback (Google sign-in and password reset release)

**Revisions and who has applied them** (production checked 2026-12-31)

| Revision | Content | In `main` | Applied to production |
|---|---|---|---|
| 0001 | initial schema | yes | yes |
| 0002 | password reset tokens, Google identities, OAuth attempt states | yes | yes |
| 0003 | password_hash nullable, first `sso_signups` table | yes | yes |
| 0004 | corrective: one draft per Google identity, drops `used_at`, downgrade refused while password-less accounts exist | yes | yes |
| 0005 `drop_personal_notes` | drops `personal_notes`; downgrade recreates the table empty | **no** | yes (2026-12-31, current revision) |
| 0005 `volunteer_participation` | permanent participation history | yes | no |
| 0006 to 0011 | schedule proposals, shift exceptions, card notes, proposal versions, confirmed attendance, review workflow | yes | no |
| 0012 | Remember Me: `sessions.remember`, `sessions.expires_at`, `oauth_states.remember` | yes | no |

0003 is never edited again; a database that ran the earlier 0003 is upgraded by 0004, so no database has to be
recreated. To roll forward, follow section 6, including its warning.

**Rollback:** do not run a schema downgrade as a routine step.
- These notes describe the revisions on `main`.
- Downgrade of 0012 only drops three columns. Existing sessions fall back to 30 days of inactivity; nothing is
  deleted or revoked.
- Downgrade of 0004 (and anything below it) is refused while any account has no password. The refusal happens before
  anything is changed, and the transaction is rolled back. It is refused on purpose: restoring NOT NULL would mean
  deleting Google-only accounts or inventing passwords.
- Application rollback to the previous release is compatible with the new schema for password accounts and for
  Google-only accounts: the previous release answers a Google-only password login with 401 and does not crash. This is
  checked by `backend/tests/test_previous_release_compat.py` (set `MDA_PREVIOUS_BACKEND`).

**Recovery from a bad release:** restore the pre-release backup into a new database, verify it, and switch
`MDA_DATABASE_URL` only with the owner's approval. Do not restore over a running database.

**Automated checks:** `test_sso_drafts.py` (refusal, corrective upgrade from the merged 0003),
`test_previous_release_compat.py` (previous release against the new schema).
