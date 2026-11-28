# Deployment — DigitalOcean Droplet (production target)

Status, 2026-11-28 (D-87). The application runs on an existing DigitalOcean **Droplet** at **https://188-166-161-195.sslip.io** (IP 188.166.161.195). This is the production target. Do not provision another server or move providers. This replaces the App Platform plan (Appendix A) and the Hetzner choice (D-83).

## What is known

From the repository docs (`docs/AUTH_SETUP.md`) and a read-only external check on 2026-11-28 (public URLs only, no login):

| Item | Finding |
|---|---|
| Web server | **Caddy** in front: automatic HTTPS (sslip.io name), HTTP → HTTPS redirect (308). Serves the built frontend; `/api/*` goes to uvicorn. |
| API | systemd service **`mda-api`** (uvicorn). `/api/health` → `{"ok": true}`. FastAPI `/docs` and `/openapi.json` are not exposed. |
| Settings | `/etc/mda/env` on the server, outside Git. Changes need `systemctl restart mda-api`. |
| Cookies | The CSRF cookie is `Secure` and `SameSite=Lax`, so `MDA_COOKIE_SECURE=true` is in effect. The session cookie uses the same setting. |
| Web Push | `/api/push/config` reports `configured: true` (VAPID keys present). Scheduling events are still not sent to phones; see "Missing". |
| Google sign-in | Not configured on the server (`/api/auth/google/start` → 404). The button is hidden until `MDA_GOOGLE_CLIENT_ID`/`SECRET` are set. |
| Email | SMTP ports are blocked on the Droplet; only HTTPS email APIs work (Mailjet committed; Resend in progress, uncommitted). |
| Deployed frontend | Same build as the local `frontend/dist` of 2026-10-29 (`index-CpXmNeIX.js`): the latest committed frontend. |
| Response headers | No `Strict-Transport-Security`, `Content-Security-Policy`, `X-Frame-Options`, `X-Content-Type-Options` or `Referrer-Policy`. `manifest.webmanifest` is served as `text/plain`. `sw.js` has no `Cache-Control`. |

Not visible from outside (run the audit below): whether a worker service exists, the deployed backend commit and migration, backups, firewall, SSH settings, NTP, disk and memory.

## Read-only server audit

```bash
ssh root@188.166.161.195 'bash -s' < scripts/droplet-audit.sh > droplet-audit.txt
```

It prints:

- services, their restart policy and the last worker passes;
- the deployed commit, and whether the auto-open feature is present;
- **names** (not values) of the settings in `/etc/mda/env`;
- database size, migration, user and outbox counts;
- backup jobs, the Caddyfile, the firewall, SSH settings, automatic updates and NTP.

It changes nothing.

## Missing or unverified on the Droplet (checklist)

Status is from the external check. Items marked "verify" need the audit output.

1. **Background worker service: verify, probably missing.** Nothing in the repository installs one, and the API never creates dates or sends reminders by itself. Without the worker:
   - registration dates never open automatically (D-85);
   - "registration opened" messages, journal reminders, publication-target and draft reminders are never created;
   - the outbox is never processed;
   - schedule retention never runs.

   Install it after deploying the new code (see "Releasing new code"):
   ```bash
   ssh root@188.166.161.195 'bash -s' < deploy/droplet/install-worker.sh
   ```
   The script derives `mda-worker.service` from the working `mda-api` unit (same user, directory, virtualenv and `/etc/mda/env`), with `Restart=always` and no start-limit lockout. It is enabled at boot. Check it with `systemctl status mda-worker` and `journalctl -u mda-worker -f`: a `pass: {...}` line about every 30 s.
2. **Deploy the current code:** the auto-open feature (D-85, D-86) and the Resend work are not committed yet, so the Droplet cannot have them.
3. **Database backups: missing (D-82 policy: daily at midnight, kept 30 days).** There is no backup job in the repository.
   - Decide the destination: DigitalOcean Droplet backups (whole-disk, set in the DO panel) and/or a nightly `pg_dump` to DigitalOcean Spaces or another bucket.
   - Do one restore test before real data.
   - Droplet-level backups alone are not a database backup policy: a disk snapshot of a running PostgreSQL may need recovery.
4. **Monitoring and alerts: missing.**
   - An uptime check on `/api/health`, for example DigitalOcean Uptime.
   - An alert when the worker stops passing.
   - DO monitoring for disk, memory and CPU.
5. **Security headers in Caddy: missing.** Add HSTS, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` (or a CSP `frame-ancestors 'none'`) and `Referrer-Policy: same-origin`. Serve `manifest.webmanifest` as `application/manifest+json`, and `sw.js` with `Cache-Control: no-cache` so app updates reach phones. A suggested snippet is below; it is not applied automatically.
6. **Server hardening: verify.**
   - Firewall: only 22, 80 and 443 open; PostgreSQL bound to localhost.
   - SSH: keys only, no passwords.
   - Automatic security updates; pending reboots.
   - NTP synchronised: opening times depend on the clock.
   - `/etc/mda/env` and the VAPID private key readable only by root and the service user.
7. **Domain: sslip.io is a stopgap.** It depends on a third-party DNS service, and Google OAuth verification and email-sender reputation want a real domain. When a domain is chosen, update the Caddy site, `MDA_PUBLIC_BASE_URL` and the Google redirect URI.
8. **Email:** pick one live provider (Mailjet is committed; Resend is in progress), set it in `/etc/mda/env`, and send one real reset test.
9. **Google sign-in:** optional. Set the client ID and secret only if you want the button.
10. **Phone notifications for scheduling events:** not built (application work, not server work).
11. **Data:** before real users, run `python -m app.cli clean-dataset` if demo data was seeded, and make sure an admin exists (`bootstrap-admin`).

### Suggested Caddy additions (review before applying)

```caddy
188-166-161-195.sslip.io {
    header {
        Strict-Transport-Security "max-age=31536000"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
        Referrer-Policy "same-origin"
        -Server
    }
    @manifest path /manifest.webmanifest
    header @manifest Content-Type "application/manifest+json"
    @sw path /sw.js
    header @sw Cache-Control "no-cache"
    # ... keep the existing reverse_proxy /api/* and file_server lines unchanged ...
}
```

Apply with `caddy validate --config /etc/caddy/Caddyfile` and then `systemctl reload caddy`.

## Release 2026-11-28: automatic date opening (D-85) and Saturday morning (D-86)

`deploy/droplet/deploy-auto-open.sh` is a self-contained release. It runs on the Droplet as root and embeds the three changed backend files, built from 903d603 plus this change; the uncommitted Resend work is not included. It also embeds `install-worker.sh`. No migration is needed: the release head is `0002`, the same as production. The frontend is unchanged.

```bash
# On the Mac, in the project folder:
ssh root@188.166.161.195 'MODE=preflight bash -s' < deploy/droplet/deploy-auto-open.sh   # read-only
ssh root@188.166.161.195 'MODE=deploy bash -s'    < deploy/droplet/deploy-auto-open.sh
# Only if needed:
ssh root@188.166.161.195 'MODE=rollback BACKUP=/var/backups/mda/predeploy-<stamp> bash -s' < deploy/droplet/deploy-auto-open.sh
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

- Openings from the last 2 days create in-app "ההרשמה נפתחה" messages for eligible users.
- Queued outbox rows are marked `simulated`. No phone or email is sent: there is no phone channel, and there are 0 push subscriptions.

## Releasing new code

How code reaches the Droplet (git pull on the server, or copying a build) is not recorded in the repository; the audit shows whether the API directory is a git checkout. Whatever the method, keep this order:

1. Commit and push.
2. Update the code on the server.
3. Install backend dependencies in the same virtualenv.
4. Run `alembic upgrade head` from the backend directory, with `/etc/mda/env` loaded.
5. Build the frontend (`npm ci && npm run build`) and place `dist/` where Caddy serves it.
6. `systemctl restart mda-api mda-worker`.
7. Check `/api/health`, then the worker log (a `pass:` line).

Publication of schedules stays manual; nothing here publishes anything.

## Operating rules

- **One API process:** the login rate limit (D-09) and the password-hashing limit (D-52) live in process memory.
- **One worker is enough.** A second one is safe: there is an advisory lock and the outbox dedup keys are unique.
- **Server time** must be NTP-synchronised. Opening times are computed in Asia/Jerusalem from UTC.
- **Secrets** live only in `/etc/mda/env` and key files on the server; never in Git or chat.

## Appendix A — earlier DigitalOcean App Platform plan (not used)

> Superseded on 2026-11-28 (D-87): production runs on a DigitalOcean **Droplet**, described above. Nothing below was created. Kept for the sizing measurements and the reasoning; `.do/app.yaml` is not used by the Droplet.

Status: configuration prepared on 2026-10-13. **Nothing has been created or deployed.** Creating the database cluster or the app starts billing; that needs Adi's explicit go-ahead.

Spec: [`.do/app.yaml`](../.do/app.yaml). Region: Frankfurt (`fra` / `fra1`), the closest App Platform region to Israel and where the account's existing apps already run.

### Proposed resources and monthly cost (lower-cost plan, 2026-10-13)

Prices come from DigitalOcean's pricing docs, read 2026-10-13 (App Platform page updated 2026-07-13, PostgreSQL page updated 2026-09-30). Prices are USD per month, excluding VAT.

| Component | What it runs | Size | Price / month |
|---|---|---|---|
| Managed PostgreSQL 16 `mda-youth-db` | The database (daily backups and point-in-time recovery included) | 1 node, `db-s-1vcpu-1gb` (1 vCPU, 1 GiB RAM, 10 GiB disk) | **$15.00** |
| Service `api` | FastAPI on uvicorn, `/api/*` | `apps-s-1vcpu-0.5gb` (1 shared vCPU, 512 MiB), 1 instance | **$5.00** |
| Worker `worker` | Reminders and the notification outbox, a pass every 30 s | `apps-s-1vcpu-0.5gb` (512 MiB), 1 instance | **$5.00** |
| Static site `web` | The built React app (CDN), `/` | — | **$0**, at worst $3 (see notes) |
| Pre-deploy job `migrate` | `alembic upgrade head` before every release | `apps-s-1vcpu-0.5gb`, only while running | ≈ $0.01 per deploy |
| **Fixed monthly total** | | | **$25.00** (+ $3.00 if the static site is billed — confirm at creation) |

**Usage-based charges (on top of the fixed total; not capped)**

These depend on usage, so no monthly figure is a hard maximum.
- **Outbound bandwidth:** $0.02/GiB beyond the team allowance. The two $5 containers include 50 GiB each, pooled per team, so about 100 GiB. The app transfers little (the JS bundle is about 76 KB gzipped), so normal use should stay well inside the allowance. Database traffic is free.
- **Database storage** beyond the included 10 GiB: $0.215/GiB/month. Not expected at this data volume.
- **Pre-deploy migration job:** billed per second at the $5 rate while it runs. Each deploy costs a fraction of a cent.
- **Taxes:** VAT/sales tax as applicable.
- **Not used, so no charge:** dedicated egress IP, standby or read-only database nodes, extra API instances.

**Billing rules:** App Platform bills per second, up to 28 days a month per component; renaming a component restarts its 28-day count. Databases bill hourly. The account's 4 existing Frankfurt apps (`sea-lion-app`, `monkfish-app`, `starfish-app`, `lionfish-app`) are not touched and are billed separately.

**Alternatives**
- **≈ $30:** the API on `apps-s-1vcpu-1gb-fixed` ($10). It is needed only if measured memory grows past about 400 MiB; see below.
- **≈ $75:** a high-availability PostgreSQL cluster (primary plus standby, $30 + $30).

### Memory measurement behind the 512 MiB choice (2026-10-13)

The API was run exactly as deployed: one uvicorn process with `--proxy-headers`, on PostgreSQL. Its resident memory (RSS) was sampled every 100 ms. Script: a scripted load test run in the working session (not committed). Measured on macOS (Apple M3), not inside a Linux container, so the numbers indicate scale rather than exact container values.

| Flow | Before the fix | After the fix (D-52) |
|---|---|---|
| Idle after start | 147 MiB | 147 MiB |
| Home screen; registration (5 concurrent); manager board (10 concurrent, 100 loads); publish; published schedule views (10 concurrent) | up to 414 MiB* | up to 225 MiB |
| Journal: 60 rides with assessments (4 concurrent), then 100 journal views (10 concurrent) | 424 MiB | 236 MiB |
| Signups (5 concurrent) | 414 MiB | 222 MiB |
| Login burst, 10 at once | **733 MiB** | 236 MiB |
| Login burst, 40 at once | **808 MiB** | **237 MiB (peak)** |
| Worker (3 passes, 44 reminders, 54 messages) | 80 MiB peak | 80 MiB peak |

\*The "before" figures in the first row include memory already held after the 5 concurrent signups.

**Why it was unsafe before:** every password hash or check (argon2id defaults) allocates 64 MiB. Sync endpoints run in a thread pool, so N simultaneous logins needed N × 64 MiB. About 6 at once would exceed a 512 MiB container, and DigitalOcean would restart it mid-request. A 1 GiB container only moves that point to about 13 at once.

**The fix (D-52):** at most 2 password operations run at a time (`MDA_PASSWORD_HASH_CONCURRENCY=2`); the rest queue. This does not weaken the password parameters. On the plan's single shared vCPU, hashing is CPU-bound, so extra parallelism would not have made logins faster anyway; the 40-login burst took 2.5 s locally both before and after.

**Result:**
- **API:** peak 237 MiB out of 512 MiB, more than 50% headroom. The scheduling and journal flows themselves add only about 10–20 MiB.
- **Worker:** 80 MiB out of 512 MiB.
- **Linux setting:** `MALLOC_ARENA_MAX=2` is set to keep glibc from multiplying malloc arenas per thread.

**Expected login latency on a 1-vCPU container:** about 30 ms per check was measured on the M3 with 4 lanes, so expect around 300 ms on one shared vCPU. If 20 people log in in the same second, the last waits roughly 6 s. Sessions last 30 days, so logins are rare. The $10 plan would not change this: it has the same single shared vCPU.

**Re-check after the first deploy:** read the `api` memory graph in App Platform Insights. Move to the $10 plan if the steady peak goes above about 400 MiB.

### Linux container test, 512 MiB and 1 CPU (2026-10-13)

The API was built from `backend/` into a `python:3.12-slim` image that approximates the buildpack: the same pinned `requirements.txt`, the same uvicorn command with `--workers 1`, and `MALLOC_ARENA_MAX=2`.
- **Limits:** `--memory=512m --memory-swap=512m --cpus=1`, matching the `apps-s-1vcpu-0.5gb` plan.
- **Database:** PostgreSQL 16 in a second container, reached with a plain `postgresql://` URL as App Platform provides.
- **Measurement:** memory from cgroup v2 (`memory.current`, `memory.stat` anon, and the kernel's `memory.peak` and `oom_kill` counters). Latency was measured by the load client.

Results with the production setting, `MDA_PASSWORD_HASH_CONCURRENCY=2`:

| Load (all requests at once) | OK | p50 | p95 | max | Container memory peak |
|---|---|---|---|---|---|
| 10 signups | 10/10 | 1.9 s | 2.8 s | 2.8 s | 202 MiB |
| 20 signups | 20/20 | 2.9 s | 4.9 s | 4.9 s | 203 MiB |
| 40 signups | 40/40 | 5.6 s | 10.2 s | 10.2 s | 205 MiB |
| 10 logins | 10/10 | 1.7 s | 2.6 s | 2.6 s | 205 MiB |
| 20 logins | 20/20 | 3.1 s | 4.7 s | 4.7 s | 205 MiB |
| 40 logins | 40/40 | 5.4 s | 9.5 s | 9.6 s | 206 MiB |
| 80 logins | 80/80 | 10.1 s | 19.0 s | 19.5 s | 207 MiB |
| 60 mixed signups and logins | 60/60 | 8.8 s | 14.0 s | 14.3 s | 207 MiB |
| 100 manager-board loads (10 concurrent) | 100/100 | 84 ms | 110 ms | 144 ms | 78 MiB |
| 60 rides + assessments (4 concurrent) | 60/60 | 42 ms | 109 ms | 122 ms | 80 MiB |
| 100 journal views (10 concurrent) | 100/100 | 194 ms | 252 ms | 303 ms | 87 MiB |

**Summary:**
- **Memory:** idle 63 MiB; the kernel `memory.peak` was **208 MiB of 512 MiB**.
- **OOM:** `oom_kill` events **0**; the container was never restarted. Memory returned to about 80 MiB after the bursts.
- **Login and signup speed:** each password operation takes about 250 ms of CPU on 1 vCPU, and the 2-slot limit queues the rest. A burst of N simultaneous logins therefore finishes in roughly N × 0.25 s, the same as without the limit, because the CPU is the bottleneck. With 30-day sessions, real login bursts should be far smaller than these tests.
- **Other flows:** schedule and journal requests stay well under 0.3 s.

**Control run (limit raised to 40):** the same container was OOM-killed by the kernel during the signup and login bursts (exit 137, `OOMKilled=true`). The limit is what makes 512 MiB safe.

**Other Linux checks:**
- The pre-deploy command `alembic upgrade head` reached `0004 (head)`.
- The worker completed a pass (44 reminders, 54 messages).
- A clean `npm ci && npm run build` on `node:20-slim` produced `dist/`, including `sw.js` and the logo.

### Why this shape

- **One origin:** the frontend and API share a domain (ingress `/api` → api, `/` → web). The HttpOnly session cookie and the CSRF cookie stay first-party, so no CORS is needed. `MDA_COOKIE_SECURE=true` is set for the API.
- **API instance count:** exactly 1 instance and exactly 1 process (`--workers 1` is explicit, so a platform `WEB_CONCURRENCY` cannot start more). The login rate limit (D-09) and the password-hashing limit (D-52) both live in process memory. Scaling out first needs a shared store for the rate limit.
- **Worker:** a separate component, so reminders and outbox delivery keep running independently of web traffic. A duplicate run would still be safe, because the outbox dedup keys are unique in the database.
- **Migrations:** run as a pre-deploy job. A failed migration stops the release, and the previous version keeps serving.
- **Real client IP:** uvicorn runs with `--proxy-headers`, so the rate limit sees the client IP rather than DigitalOcean's proxy.
- **Database URL:** App Platform hands out `postgresql://…?sslmode=require`; `Settings` converts it to `postgresql+psycopg://` automatically, with a test. TLS stays required.
- **Builds:** the Python buildpack reads `backend/requirements.txt` (pinned to the tested versions) and `backend/runtime.txt` (`python-3.12.13`, the documented way to choose the version; the default would be 3.13). The frontend builds with `npm ci && npm run build`.
- **Releases:** deploys come from `main`, with `deploy_on_push: false`, so every release is a manual decision.

### Steps when Adi approves (in order)

1. **Merge `develop` into `main` on GitHub.** The spec deploys `main`, which is currently behind `develop`.
2. **GitHub access:** in DigitalOcean, connect GitHub and grant the DigitalOcean app access to `adikoren/mda-youth-platform`.
3. **Database cluster (starts billing $15/month):** create managed PostgreSQL 16, `db-s-1vcpu-1gb`, 1 node, region `fra1`, named `mda-youth-db`, with database `mda` and user `mda`.
4. **App (starts billing ≈ $10/month):** create it from `.do/app.yaml`. Then restrict the cluster's *trusted sources* to this app only.
5. **First setup**, from the App Platform console of the `api` component:
   ```bash
   python -m app.cli init
   python -m app.cli generate-days --start <today> --end <today+60>
   python -m app.cli create-admin --email <admin email> --name "<name>"   # password is prompted, never stored in files
   ```
   Do **not** run `seed-demo` there unless the deployment is a demo with synthetic data only.
6. **Smoke test:** open `https://<app>.ondigitalocean.app/api/health`, then log in, register, and publish a test schedule.

### Not covered yet (before any real-data pilot)

- **Custom domain** and email for password recovery (password recovery is not built yet).
- **Phone notifications:** no push provider, so messages remain in-app only and are labelled "simulated".
- **Backups:** the restore drill, retention policy and who may access backups.
- **Monitoring and alerts:** App Platform alerts on failed deploys and on the worker restarting.
- **Real-data authorization:** importing real volunteer data, or inviting real users, needs a separately authorized rollout (CLAUDE.md).
