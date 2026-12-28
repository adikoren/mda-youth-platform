# Deployment: DigitalOcean Droplet (production)

Status: 2026-12-03. The application runs on an existing DigitalOcean **Droplet** (IP 188.166.161.195). Public address: **https://youthrishon.com** (`www` is served by the same site). The old `https://188-166-161-195.sslip.io` address redirects to `https://youthrishon.com` with HTTP 308. Do not provision another server or move providers.

This file replaces the earlier App Platform plan (D-87). That plan is in git history on `develop`.

Each item below is marked:
- **Verified**: checked by a command or public request, with the date.
- **Reported**: stated by the owner; not yet checked here. Section 4 has the commands that check it.
- **Open**: known to be missing or wrong.
- **Unknown**: not checked yet.

## 1. Current state

| Item | Status | Evidence |
|---|---|---|
| Public site and HTTPS | Verified | `https://youthrishon.com/api/health` → 200 `{"ok":true}` (2026-12-03) |
| Old sslip.io address | Verified | `https://188-166-161-195.sslip.io/api/health` → 308, `location: https://youthrishon.com/api/health` |
| Background worker (`mda-worker`) | Reported | Owner says installed and running. Not checked here; see 4.1. The unit file is not in the repository (see 3). |
| Google sign-in | Verified off | `/api/auth/capabilities` → `{"google":false}`; `/api/auth/google/start` → 404 |
| Deployed frontend build | Verified old | Public files have `last-modified: Thu, 29 Oct 2026`. The frontend has not been republished since then. |
| Deployed API code | Unknown | Check with 4.3. The Resend code is not on the server and exists only on the feature branch. |
| Email provider | Resend, the only provider | Not yet on the server; mode not yet checked (4.5). Mailjet, Brevo and Gmail sending are removed from the code. |
| Resend sending domain | Reported | Owner says `youthrishon.com` is verified in Resend. |
| Security headers | Open | Verified absent on `https://youthrishon.com/`: no `Strict-Transport-Security`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`. `server: Caddy` is exposed. |
| `sw.js` cache header | Open | Verified: no `Cache-Control`. |
| `manifest.webmanifest` type | Open | Verified: no `Content-Type` header at all (an earlier note said `text/plain`; that was wrong). |
| Database backups | Unknown / open | No backup job in the repository. Check with 4.8. |
| Monitoring and alerts | Open | No uptime check or worker alert is documented. |
| Firewall, SSH, NTP, updates | Unknown | Check with 4.7. |

## 2. Caddy

### 2.1 Current layout (as documented; confirm with `cat /etc/caddy/Caddyfile`)

```caddy
188-166-161-195.sslip.io {
    redir https://youthrishon.com{uri} 308
}

youthrishon.com, www.youthrishon.com {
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

The sslip.io block only redirects. Anything added there does not reach the public site.

### 2.2 Security and caching headers: the correct place

Add these to the **`youthrishon.com, www.youthrishon.com` block**, not the sslip.io block:

```caddy
youthrishon.com, www.youthrishon.com {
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

## 3. Worker and repository gaps

- **The worker is referenced but not in the repository.** An earlier version of this file pointed to `deploy/droplet/install-worker.sh`. That path does not exist in the repository, and there is no `deploy/` directory. The only record of the installed unit is on the server. Capture it with `systemctl cat mda-worker` (4.1) and commit it, without secrets, so the server can be rebuilt.
- **The audit script is referenced but not in the repository.** `scripts/droplet-audit.sh` does not exist. The commands in section 4 replace it.

## 4. Read-only verification (run and paste results back before changing anything)

Nothing below modifies the server. Run section 4.1 to 4.9 as root over SSH, for example `ssh root@188.166.161.195`. Paste the output, but **remove any secret before sharing**. The commands print names and modes, never values.

### 4.1 Services and the worker

```bash
systemctl is-active mda-api mda-worker caddy postgresql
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

### 4.3 Deployed code

```bash
WD=$(systemctl show mda-api -p WorkingDirectory --value)
echo "$WD"
git -C "$WD" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "not a git checkout"
git -C "$WD" log --oneline -3 2>/dev/null
git -C "$WD" status --short 2>/dev/null | head -20
```

### 4.4 Database migration version

```bash
grep -E '^MDA_DATABASE_URL=' /etc/mda/env | sed -E 's#(://)[^@]*@#\1***@#'   # shows the database name, not the password
sudo -u postgres psql -d <database name from above> -Atc "select version_num from alembic_version"
ss -ltnp | grep -E ':(5432|8000)\b'     # PostgreSQL and uvicorn should be on 127.0.0.1 only
```

### 4.5 Environment: names and mode only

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

### 4.8 Backups and scheduled jobs

```bash
systemctl list-timers --all --no-pager
crontab -l 2>/dev/null; ls /etc/cron.d /etc/cron.daily 2>/dev/null
ls -la /var/backups 2>/dev/null | head
df -h / && free -m && uptime
```

Droplet snapshots or backups, if enabled, are visible only in the DigitalOcean panel. Check them there.

### 4.9 Public checks (any machine)

```bash
curl -sS https://youthrishon.com/api/health
curl -sI https://188-166-161-195.sslip.io/api/health | head -3
curl -sS https://youthrishon.com/api/auth/capabilities
curl -sI https://youthrishon.com/ | grep -iE '^(strict-transport|x-content-type|x-frame|referrer-policy|server):'
curl -sI https://youthrishon.com/sw.js | grep -i '^cache-control'
```

## 5. Checklist

Update this list from the section 4 output, not from older documents.

1. **Worker running.** Reported. Verify with 4.1. Then capture the unit file into the repository.
2. **Current code on the server.** Open. Compare 4.3 with the commit to be released. The Resend work is on `feature/password-reset-resend` and must be merged and released first.
3. **Email mode `resend` on the server.** Open. Check with 4.5. Then follow [AUTH_SETUP.md](AUTH_SETUP.md) section 1.5.
4. **One real reset email.** Open. Only after step 3. Send to the owner's own address and check the inbox and spam folder.
5. **Security headers and `Server` header.** Open. Apply section 2.2 to the `youthrishon.com` block after review.
6. **`sw.js` no-cache and manifest type.** Open. Same change as 5.
7. **Database backups.** Unknown. Decide the destination (DigitalOcean backups, a nightly `pg_dump` to Spaces, or both). Restore once before real data. A whole-disk snapshot of a running PostgreSQL is not a substitute for a database dump.
8. **Monitoring.** Open. An uptime check on `https://youthrishon.com/api/health`, and an alert when the worker stops passing.
9. **Firewall, SSH, updates, NTP.** Unknown. Check with 4.7.
10. **Google sign-in.** Deferred. Not a priority. See AUTH_SETUP.md section 2.
11. **Phone notifications for scheduling events.** Not built. Application work, not server work.
12. **Data.** Unknown. Before real users: confirm that demo data has been removed and that an admin exists (`bootstrap-admin`).

## 6. Releasing new code

How code reaches the Droplet is not recorded in the repository. Use the same order whatever the method:

1. Commit and push.
2. Update the code on the server.
3. Install backend dependencies in the same virtualenv (`requirements.txt`).
4. Run `alembic upgrade head` from the backend directory with `/etc/mda/env` loaded.
5. Build the frontend (`npm ci && npm run build`) and place `dist/` where Caddy serves it.
6. `systemctl restart mda-api mda-worker`.
7. Check `/api/health`, then the worker log (a `pass:` line).

Publication of schedules stays manual. Nothing here publishes anything.

## 7. Operating rules

- **One API process.** The login rate limit (D-09) and the password-hashing limit (D-52) live in process memory.
- **One worker is enough.** A second one is safe: there is an advisory lock, and the outbox dedup keys are unique.
- **Server time** must be NTP-synchronised. Opening times are computed in Asia/Jerusalem from UTC.
- **Secrets** live only in `/etc/mda/env` and key files on the server. Never in Git or chat.

## 8. Release: password reset through Resend

Scope: the feature branch `feature/password-reset-resend` only. It removes every other email provider, keeps Google sign-in and local capture testing, and adds nothing to the database (no migration). Nothing here is merged or deployed until the owner approves each step.

### 8.1 Before merging

1. Review the change: `git diff develop..feature/password-reset-resend`.
2. Run the backend suite against a local `*_test` database:

   ```bash
   cd backend
   MDA_TEST_DATABASE_URL=postgresql+psycopg://<user>@localhost:5432/mda_test python -m pytest -q
   ```

3. Run the password-reset e2e test on the disposable stack (capture mode, nothing sent):

   ```bash
   scripts/e2e-stack.sh up
   # then, from frontend/: npx playwright test e2e/password-reset.spec.ts
   scripts/e2e-stack.sh down
   ```

4. **Merge path (owner approves each step).** Workflow: `feature/password-reset-resend` → `develop` → `main`. Never skip `develop`.
   - Step 1, feature → `develop`: the trial merge is clean.
   - Step 2, `develop` → `main`: six files conflict, because `main` carries the Brevo password-reset commit `6ccdddc` (PR #5). Resolve each conflict by taking the `develop` side: `backend/app/accounts/mailer.py`, `backend/app/core/config.py`, `backend/requirements.txt`, `backend/tests/test_password_reset_google.py`, `docs/AUTH_SETUP.md`, `docs/DECISIONS.md`. The result has no Brevo code or env vars, and `main` gets `httpx` and `google-auth` back in its dependencies (`main` currently lacks `httpx` in `requirements.txt`).
   - Before merging step 2, check: `git grep -i brevo` must show only the historical D-84 line in `docs/DECISIONS.md`.

### 8.2 Production environment (`/etc/mda/env`)

Set, with values entered by the owner on the server (never in chat or Git):

```
MDA_EMAIL_MODE=resend
MDA_RESEND_API_KEY=<production Resend key, sending access only>
MDA_EMAIL_FROM_ADDRESS=notifications@youthrishon.com
MDA_PUBLIC_BASE_URL=https://youthrishon.com
MDA_COOKIE_SECURE=true
```

Remove if present: `MDA_MAILJET_API_KEY`, `MDA_MAILJET_API_SECRET`, `MDA_GMAIL_CLIENT_ID`, `MDA_GMAIL_CLIENT_SECRET`, `MDA_GMAIL_REFRESH_TOKEN`, and any `BREVO_*` / `MDA_BREVO_*` line. Keep `MDA_GOOGLE_*` only if Google sign-in is enabled.

### 8.3 Deploy (after approval)

1. Back up `/etc/mda/env` (AUTH_SETUP.md 1.4, step 1).
2. Update the code on the server, following section 6 (commit, update, `pip install -r requirements.txt`, `alembic upgrade head` which is a no-op for this change, `npm ci && npm run build`).
3. Set the environment as in 8.2.
4. `systemctl restart mda-api && systemctl is-active mda-api`.
5. `curl -sS https://youthrishon.com/api/health` → `{"ok":true}`.

### 8.4 End-to-end test (owner, after deployment)

1. Open `https://youthrishon.com/login`, choose "שכחתי סיסמה", enter the owner's registered address. The screen shows the neutral message.
2. Within a few minutes, the email arrives from `notifications@youthrishon.com` with the reset link. Check the inbox and spam.
3. Open the link, set a new password, and sign in with it. The old password must fail.
4. Check the Resend dashboard (**Emails**): the message shows as delivered, and its id matches the id in the server log:

   ```bash
   journalctl -u mda-api --since "15 min ago" --no-pager | grep -E 'resend|password reset'
   ```

5. Negative check: enter an address that is not registered. The screen shows the same neutral message, and no new email appears in Resend.

### 8.5 Rollback

- Environment: `cp -a /etc/mda/env.bak-<stamp> /etc/mda/env && systemctl restart mda-api`.
- Code: revert the merge commit on the server's release branch, then repeat 8.3 steps 2 to 4. An old mode value in the environment is refused by the code, so rollback never sends through a closed provider.


## Worker and automatic registration dates (D-85)

The worker (`app.notifications.worker`, service `mda-worker`) opens registration dates at their configured time, sends reminders and delivers the outbox. Registration opens automatically only while the worker runs. Check its log after every deploy: a `pass:` line means it is running. `MDA_WORKER_POLL_SECONDS` is limited to 5 to 60 seconds.

## Migration history and rollback (Google sign-in and password reset release)

**Revisions and who has applied them**

| Revision | Content | Applied where |
|---|---|---|
| 0001 | initial schema | production |
| 0002 | password reset tokens, Google identities, OAuth attempt states | production (current production revision) |
| 0003 | password_hash nullable, first `sso_signups` table (as merged into develop) | develop; not production; disposable e2e database |
| 0004 | corrective: one draft per Google identity, drops `used_at`, downgrade refused while password-less accounts exist | this release |

Production was checked read-only before this release: revision `0002`. Nothing is applied to production until the owner
approves the deploy. 0003 is never edited again; a database that ran the earlier 0003 is upgraded by 0004, so no
database has to be recreated.

**Deploy (roll forward):**
1. Back up first: `pg_dump -Fc mda > mda-before-auth-<date>.dump`, stored outside the application folders.
2. Deploy the code, then `alembic upgrade head` (runs 0003 and 0004 in order, each in one transaction).
3. Restart `mda-api` and `mda-worker`. Check `GET /api/health` and `GET /api/auth/capabilities`.

**Rollback:** do not run a schema downgrade as a routine step.
- Downgrade of 0004 (and anything below it) is refused while any account has no password. The refusal happens before
  anything is changed, and the transaction is rolled back. It is refused on purpose: restoring NOT NULL would mean
  deleting Google-only accounts or inventing passwords.
- Application rollback to the previous release is compatible with the new schema for password accounts and for
  Google-only accounts: the previous release answers a Google-only password login with 401 and does not crash. This is
  checked by `backend/tests/test_previous_release_compat.py` (set `MDA_PREVIOUS_BACKEND`).

**Recovery from a bad release:** restore the backup from step 1 into a new database, verify it, and switch
`MDA_DATABASE_URL` only with the owner's approval. Do not restore over a running database.

**Automated checks:** `test_sso_drafts.py` (refusal, corrective upgrade from the merged 0003),
`test_previous_release_compat.py` (previous release against the new schema).

## 9. Database on Layerbase (decided 2026-12-06: database only)

Scope: the production PostgreSQL moves to a Layerbase managed database. The Droplet (188.166.161.195) keeps Caddy, the static frontend, `mda-api` and `mda-worker`. Nothing else moves. Layerbase is a database service; the application is not deployed there.

Status: **not started.** Nothing below has run against production. Every step needs the owner's go-ahead on the day.

### 9.1 Facts to confirm before the window

Record the answers here, not the secrets.

| Item | Value | How to check |
|---|---|---|
| Layerbase PostgreSQL major version | must be 16 (dev and deploy use 16) | Layerbase dashboard, or `select version();` |
| Layerbase region | as close to Frankfurt as Layerbase offers | Layerbase dashboard |
| Layerbase IP allowlist | allow `188.166.161.195` (the Droplet's public IP) | Layerbase dashboard |
| Layerbase backups | schedule and retention | Layerbase dashboard |
| Production alembic revision | record it; the Droplet was at `0002` on 2026-12-03 | section 4.4 on the Droplet |
| Deployed code revision | must match the revision the migration targets | section 4.3 on the Droplet |

Do not start the window until the Droplet's revision is known and matches the code being deployed.

### 9.2 Create the Layerbase databases

- `mda`: production.
- `mda_dev`: optional, for shared development.
- `mda_test`: for the test suite only. The suite wipes any database whose name does not end in `_test`, so the name must end in `_test`.

Create one role per database. The password is entered by the owner and stored only in `/etc/mda/env` on the Droplet and in the local `.env`. It is never committed and never pasted in chat.

### 9.3 Connection string

The application reads `MDA_DATABASE_URL`. `backend/app/core/config.py` accepts `postgres://` and `postgresql://` URLs and adds the psycopg driver itself, so this form works:

```
MDA_DATABASE_URL=postgresql://<user>:<password>@<layerbase-host>:<port>/mda?sslmode=require
```

`sslmode=require` is required: Layerbase is reached over the internet, not over a private network. `psql` does not accept the `+psycopg` form, so strip it when using `psql`:

```bash
set -a; . /etc/mda/env; set +a
SRC="$(printf '%s' "$MDA_DATABASE_URL" | sed 's#+psycopg##')"          # current Droplet database (keep as is)
```

### 9.4 Test the connection from the Droplet (read-only)

Set `DST` to the Layerbase URL in the same way, in your own shell, without printing it:

```bash
psql "$DST" -Atc 'select version();'
psql "$DST" -Atc 'select 1;'
```

If this fails, stop. Fix the allowlist or the SSL setting first. The production service has not been touched.

### 9.5 Cutover window

Plan about 30 minutes. Writes stop for the duration.

1. Stop writers: `systemctl stop mda-worker mda-api`. Caddy keeps serving the static frontend, which shows errors while the API is down. Put a maintenance note in the window or accept it.
2. Dump the current production database:

   ```bash
   install -d -m 700 /var/backups/mda
   STAMP=$(date +%F-%H%M)
   pg_dump -Fc --no-owner --no-privileges -d "$SRC" -f /var/backups/mda/layerbase-cutover-$STAMP.dump
   pg_restore --list /var/backups/mda/layerbase-cutover-$STAMP.dump | grep -c ' TABLE DATA '   # must be > 0
   ```

3. Restore into Layerbase:

   ```bash
   pg_restore --no-owner --no-privileges -d "$DST" --exit-on-error /var/backups/mda/layerbase-cutover-$STAMP.dump
   ```

   Use PostgreSQL 16 client tools on the Droplet (`pg_dump` and `pg_restore` must be at least as new as the server).

4. Verify before switching. Both checks must match:

   ```bash
   psql "$SRC" -Atc 'select version_num from alembic_version'
   psql "$DST" -Atc 'select version_num from alembic_version'

   for t in $(psql "$SRC" -Atc "select table_name from information_schema.tables where table_schema='public' order by 1"); do
     a=$(psql "$SRC" -Atc "select count(*) from \"$t\""); b=$(psql "$DST" -Atc "select count(*) from \"$t\"")
     [ "$a" = "$b" ] && echo "ok   $t $a" || echo "DIFF $t source=$a target=$b"
   done
   ```

   Any `DIFF` line stops the cutover. Do not switch.

5. Switch the application:

   ```bash
   cp -a /etc/mda/env /etc/mda/env.bak-$STAMP          # keep the old value for rollback
   # edit /etc/mda/env: replace the MDA_DATABASE_URL line with the Layerbase URL (9.3)
   systemctl restart mda-api mda-worker
   systemctl is-active mda-api mda-worker
   curl -sS https://youthrishon.com/api/health          # expect {"ok":true}
   journalctl -u mda-worker --since "-2 min" --no-pager | grep -c 'pass:'   # expect at least 1
   ```


### 9.6 Rollback

- Before writes have gone to Layerbase: restore the old environment file and restart:

  ```bash
  cp -a /etc/mda/env.bak-$STAMP /etc/mda/env && systemctl restart mda-api mda-worker
  ```

- After writes have gone to Layerbase: the Droplet database no longer has the newer data. Rolling back then loses everything written on Layerbase since the cutover. Decide with the owner which data to keep before rolling back; do not switch back silently.

Keep the Droplet's PostgreSQL running and unused until the owner has confirmed the new database for a set period. Then remove it, with the owner's approval.

### 9.7 Development

- `docker-compose.yml` and the local development setup are unchanged. A developer keeps the local database unless they choose to point `MDA_DATABASE_URL` at `mda_dev`.
- `MDA_TEST_DATABASE_URL` must point at a database whose name ends in `_test`. Never point it at production or `mda_dev`: the suite drops the schema.
- Migrations: run `alembic upgrade head` against Layerbase only through the cutover steps above, never from a development machine against `mda`.

### 9.8 Still open after this move

- Backups: the Layerbase schedule and a tested restore are required before real data is stored. Section 5, item 7.
- Monitoring and the worker alert: section 5, item 8.
- Google sign-in: still registered to the old `sslip.io` address. Update it if sign-in is enabled.
