# Production backup and disaster recovery: design

> **Read first (2027-01-02):** production has since moved to Aiven PostgreSQL 18 on the Droplet `mda-app-6usd` (D-105). Everything here that assumes PostgreSQL 16 running on the Droplet (peer access, roles, restore, rebuild) is outdated and must be revised before any of it is installed. The decision id was renumbered from D-98, which `main` uses for something else.

Status (2026-12-05): **Phase 1 prototype built and tested locally, with synthetic data only.** Nothing is installed on any server, no Cloudflare resource exists, no production data was uploaded, and nothing has been pushed, merged or deployed. Production use requires the Phase 2 spike, the organisation's privacy approval, and the Phase 3 installation approval (section 11).

Branch: `feature/production-backups` in worktree `~/Projects/mda/worktrees/production-backups`, based on `chore/merge-main-into-develop` (see section 10.4). Code: [`deploy/backup/`](../deploy/backup/README.md). Decision: **D-108** in [`docs/DECISIONS.md`](DECISIONS.md), which updates D-82 and replaces the storage part of D-83. Hosting stays D-87 (the existing DigitalOcean Droplet).

---

## 0. Summary

- **Data is small.** Production database `mda`: 9.7 MB on disk. Compressed `pg_dump -Fc`: about 126 KB. Storage and operations stay far inside the R2 Standard free tier (10 GB-month, 1 million Class A and 10 million Class B operations, no egress charge). Expected cost: $0.
- **Policy (D-108):** nightly backup at **03:00 Asia/Jerusalem** (daylight saving handled), **kept 30 days** by R2 native lifecycle expiration. **No weekly or monthly tiers and no long-term copies.** On-demand backups are taken before significant migrations, kept 30 days.
- **Protection:** private bucket, **explicit EU jurisdiction**, Bucket Lock for 30 days (which overrides lifecycle expiry until it ends), bucket-scoped credentials with no bucket administration and no delete code path.
- **Integrity and secrecy:** `pg_dump -Fc` → structure check → SHA-256 → **age** encryption before anything leaves the server → upload → read-back check (size and SHA-256) → **manifest last**. Plaintext exists only in tmpfs and is removed before upload; a startup sweep removes leftovers from killed runs. The server holds only the public recipient key.
- **Recovery:** database, roles (`pg_dumpall --roles-only`), an **encrypted bundle of server configuration and secrets** (separate from the database backup), and an offline key set. Restores go into a new `mda_restore_*` database, never over production.
- **Removals are not undone by old backups:** an append-only **erasure ledger** outside the database records each removal before it happens. Restoring an older copy replays later removals. A restored copy must be run with email, push and the agent off; the operator sets this by hand, and the current settings list does not yet cover the agent. Queued messages are suppressed by the restore.
- **Missed backups are detected from R2**, not only from failures, by a monitor that runs off the production host. Usage alert at 8 GB (80 % of the free allowance).
- **Recovery targets:** RPO up to 24 hours (nightly). RTO target about 4 hours. Both are unproven until a drill.

---

## 1. Audit (read-only, 2026-12-05)

### 1.1 Method
- Repository: deployment guide, decisions, open questions, compose and app spec files, migrations, and a search of every branch for backup and hosting terms.
- DigitalOcean API: droplet list only.
- Production Droplet, read-only over SSH as root: service states, disk and memory, PostgreSQL version and sizes, a streamed `pg_dump -Fc | wc -c` (nothing stored), timers and cron, firewall, environment variable **names** and file modes, and the file list under `/opt/mda`. **No secret values were printed.** The dump read the database for a few seconds and wrote nothing. The owner should know this was done.
- Not inspected: DNS provider, Resend and Google consoles, the owner's password manager, and any Cloudflare account.

### 1.2 Findings

| Area | Finding |
|---|---|
| Host | One Droplet `mda-prod`, 2 vCPU, 4 GB RAM, 80 GB disk, Ubuntu 24.04, Frankfurt, public IP `188.166.161.195`. The OS image is marked *retired* in DigitalOcean's catalogue; the running system is fine, but a rebuild must use a current LTS image. |
| DigitalOcean backups | Not enabled. No snapshots. (Per the request: not purchased.) |
| Services | `mda-api`, `mda-worker`, `caddy`, `postgresql` active. API on `127.0.0.1:8000`, PostgreSQL on `127.0.0.1` and `::1` only. |
| Database | PostgreSQL 16.15. Database `mda` 9.7 MB. Largest table about 88 kB. |
| Migrations | Production `alembic_version` = `0002`; repository head = `0002`. They match. |
| Disk and memory | 73 GB free of 77 GB; 3.1 GB of 3.9 GB memory available. |
| Firewall | `ufw` active: 22, 80, 443 only. |
| Backup jobs | **None.** No root crontab; no backup timer or script. |
| Application location | Not a Git checkout: code in `/opt/mda/app` with dated copies (`app.bak-…`, `app.pre-…`, `app.deploy-20261204…`, `app.prev`). |
| Secrets | `/etc/mda/env` (root:mda 0600) holds the database URL, Resend key, Google client secret, VAPID settings. `/etc/mda/vapid_private.pem` (mda:mda 0600). Neither is in any backup today. |
| Worker unit | Not in the repository. Caddy configuration not in the repository. |

### 1.3 Conflicts and how they are resolved
1. **D-82** (midnight, 30 days) and the request (03:00; 7/4/3). Resolved by **D-108**: 03:00, 30 days, no monthly tier. The 90-day monthly tier would have kept personal data longer than D-82; it is removed.
2. **D-83** (Hetzner, Backblaze B2) was superseded by D-87 (Droplet). Its backup storage choice is now replaced by D-108 (Cloudflare R2).
3. **`.do/app.yaml`** (App Platform plan) is obsolete under D-87. Not used for backups.
4. **Decision IDs:** D-88 is **not** available. The scheduling-agent branches (`feature/agent-ai-proposals`, `agent`) use D-87 to D-97, and D-87 is also used on the auto-open branch for a different decision. The first ID unused on every branch is **D-108**.

---

## 2. Architecture (as built in Phase 1)

```
Droplet (UTC clock; timers use Asia/Jerusalem)                  Cloudflare R2  (EU, private, Standard)
┌──────────────────────────────────────────────────────┐        ┌──────────────────────────────────────┐
│ mda-backup.timer 03:00 Asia/Jerusalem                │        │ bucket mda-backups-prod              │
│  └ mda-backup.service  User=mda-backup               │ HTTPS  │  nightly/      *.dump.age      30 d  │
│     RuntimeDirectory /run/mda-backup (tmpfs)         │───────▶│  ondemand/     *.dump.age      30 d  │
│     1 pg_dump -Fc  → plaintext (tmpfs)               │ backup │  roles/        *.roles.sql.age 30 d  │
│     2 pg_restore --list structure check              │ token  │  secrets/      *.tar.gz.age    30 d  │
│     3 SHA-256 of plaintext                           │ (write,│  manifests/…   *.json          30 d  │
│     4 age -R recipients → ciphertext (/var/backups)  │ read,  │  ledger/       *.json          60 d  │
│     5 plaintext removed                              │ no del)│  Bucket Lock 30 d (60 d ledger)      │
│     6 upload, read back size + SHA-256 (attempts)    │        └──────────────────────────────────────┘
│     7 manifest written LAST (completion marker)      │                       ▲
│ mda-secrets-bundle.timer 03:20 (root; config+secrets)│                       │ list names + size only
│ mda-backup-alert.service  (OnFailure)                │        ┌──────────────┴───────────────────────┐
└──────────────────────────────────────────────────────┘        │ monitor (OFF the Droplet, list token)│
                                                                │ missed nights, stale, bucket size    │
Restore (recovery machine; never the Droplet, never over mda)  └──────────────────────────────────────┘
  recovery token + age identity → download → sha → decrypt → sha → toc → create mda_restore_* DB
  → pg_restore → neutralise outbound → replay erasure ledger (since backup time) → verify → wipe
```

| Item | Choice | Reason |
|---|---|---|
| Language and tools | Python 3.12 standard library for the job; `pg_dump`/`pg_restore`/`psql`, `age`, `rclone` | Python 3.12 is the Ubuntu 24.04 default; `age` and `rclone` are to be confirmed as packages or pinned binaries on the server; no new runtime dependency on the app. |
| Transfer | **rclone** (S3 backend, R2 endpoint) | Mature, supports R2, `copyto` writes the final name, `serve s3` gives a local S3 mock for tests. |
| Encryption | **age** | Small, audited design, streams files, one public recipient key on the server, identity recoverable by hand. Avoids custom cryptography. |
| Retention | **R2 native lifecycle** | Requested. No script decides what to delete. |
| Rejected: restic | Deduplication is not needed at 10 MB. Its pack files and `forget --prune` need deletes that conflict with Bucket Lock and make a backup less readable without the tool. |
| Rejected: a custom retention script | Replaced by native expiration (section 7). |

Concurrency: an exclusive non-blocking `flock` on the lock file; a second run exits with code 75. `Type=oneshot` adds a second guard.

---

## 3. Backup run (implemented in `deploy/backup/mda_backup/backup.py`)

1. **Refuse unsafe configuration:** the recipient file must hold only public `age1…` keys; any `AGE-SECRET-KEY-` line in the recipient folder stops the run (exit 2).
2. **Lock** (exit 75 if busy). **Sweep** the work area of leftovers from killed runs.
3. **Credentials check** (`rclone lsjson` on the bucket). Failure: exit 3, no data produced, status recorded.
4. **Space check:** free space in the work area must be at least 1 GB by default. Failure: nothing dumped.
5. **Dump:** `pg_dump -Fc -Z 6` to the work area (tmpfs in production). The database role is `mda_backup` with `pg_read_all_data`, using a `pgpass` file.
6. **Structure check:** `pg_restore --list` must succeed, and its number of `TABLE DATA` entries must equal the number of public tables in the database.
7. **Roles:** `pg_dumpall --roles-only` (role definitions and password hashes; encrypted like everything else).
8. **SHA-256** of the plaintext dump. **Encrypt** both files with age to the local ciphertext folder. **Remove the plaintext** before any upload starts.
9. **Upload with verification:** each attempt uses a **new object name** (`….dump.age`, then `….dump.age.r2`, …). Verification reads the size and streams the object to compare SHA-256 with the local ciphertext. Retries use backoff (default 30 s × attempt). Locked objects are never overwritten.
10. **Manifest last:** JSON with schema, kind, UTC creation time, local scheduled date (nightly), database, Alembic version, table counts, object names, SHA-256 and sizes of both ciphertext and plaintext, recipient count, code commit. Uploaded to `manifests/<kind>/<name>.json` and verified the same way. **A backup without its manifest is not a backup.**
11. **Status and cleanup:** `status.json` records the result and reason. On any failure, this run's partial ciphertext and manifest are removed. The plaintext work folder is removed in `finally`. Local ciphertext is kept 3 days.

Scheduling: `systemd` timer with `OnCalendar=*-*-* 03:00:00 Asia/Jerusalem` (to be verified on the server with `systemd-analyze calendar`). The arithmetic is tested in `policy.py` across the daylight-saving changes of 2026 (27 March and 25 October).

**Pre-deployment and pre-migration backups:** `python -m mda_backup backup --kind ondemand --label pre-deploy-<commit>` runs before `alembic upgrade head`. A failed run stops the release. The auth release's own verified backup remains a separate mandatory step (section 5.5).

---

## 4. Cloudflare R2

### 4.1 Verified and to be verified
- **Free tier (official pricing page, https://developers.cloudflare.com/r2/pricing/):** Standard storage 10 GB-month; Class A 1 million; Class B 10 million per month; no charge for internet egress. Not a hard spending cap: usage above the allowance is billed.
- **Bucket Lock versus lifecycle (official Bucket Lock documentation, https://developers.cloudflare.com/r2/buckets/bucket-locks/):** lock rules take precedence over lifecycle rules; an object covered by both is kept until the lock period ends. Overlapping rules: the longest applies. A bucket with lock rules cannot be emptied until they are removed.
- **Not yet verified (Phase 2):** whether an object is deleted at the first moment its lock and lifecycle both allow (the documentation does not say; expiry may lag by about a day); the request bodies of the lifecycle and lock APIs (the lock example uses `condition: {type: "Age", maxAgeSeconds}`, the lifecycle schema was not in the search results; `deploy/backup/r2/r2-policy.json` states intent only); whether a PUT over a locked name is refused; the behaviour of R2 under transient 5xx errors and retry timing.

### 4.2 Bucket
- Name `mda-backups-prod`. Standard storage only. **Explicit EU jurisdiction**, set when the bucket is created (the endpoint is the EU endpoint, not a location hint). Private: no public access, no custom domain.
- **Bucket Lock:** one rule per prefix, 30 days (ledger 60 days). Object expiry is a native lifecycle rule with the same length, so the lock and the expiry end together. Lock never ends before expiry (enforced in `policy.validate_policy`, tested).
- **Lifecycle:** `expire-<kind>` rules for each prefix; `abort incomplete multipart uploads after 1 day`. No tier logic.

### 4.3 Credentials (names only; values stay in the password manager and root-only files)

| Credential | Permissions | Held by | Purpose |
|---|---|---|---|
| Backup token | Object read and write in `mda-backups-prod`; list the bucket. **No delete is needed by the code; no bucket administration.** | Droplet, `/etc/mda-backup/rclone.conf` (root 0600, read by the service user) | Nightly upload and read-back |
| Monitor token | List only | Monitoring machine, never the Droplet | Missed-backup and usage check |
| Recovery token | Read only | Password manager; recovery machine | Restore drill and real recovery |
| Account administration | Owner's Cloudflare login with 2FA | Owner only | Bucket, lock, lifecycle, tokens, billing alert |

Rotation: backup token every six months and on suspicion; recovery token after each drill that used it.

### 4.4 Monitoring and alerts
- **Missed backups** (section 8). **Usage:** `rclone size` every run of the monitor; warning at 8 GB; the free allowance is 10 GB-month. **Billing:** a Cloudflare billing notification at a low threshold, set by the owner. **Failures:** `OnFailure` unit; no alert channel has been chosen yet (open decision).

---

## 5. Encryption, keys, recovery and PostgreSQL

### 5.1 Strategy
- Client-side encryption with age before upload. Database dumps and the secrets bundle are encrypted. Manifests and erasure ledger entries are uploaded as plain JSON: they contain server file paths, file hashes, and the ids of removed accounts with an operation and reason code. Encrypting them is open. Object names contain timestamps and kinds.
- The **server holds the public recipient key only** (`/etc/mda-backup/recipients.txt`). The code refuses to run if a private identity is in that folder. The restore path refuses an identity stored under the server's configuration, backup, or local folders.
- Limitation (tested): the check looks only at the folders it is given. The Phase 3 audit must also search `/etc/mda`, `/opt/mda` and the home directories.

### 5.2 Key custody (the most important risk)
- **Identity (private key):** generated on the owner's workstation, never on the Droplet. Stored in **two places outside the Droplet**: the owner's password manager (secure note), and a **sealed printed copy** kept at a second location (for example a safe or a trusted person). The owner names the second location (open decision).
- **Loss of both copies makes every backup unreadable.** There is no recovery without them.
- **Recovery needs:** the identity, the recovery token, the age binary, and the bucket. Nothing from the Droplet.

### 5.3 Rotation
Generate a second identity; add its public key as a second recipient on the server; run one backup; keep the old identity until every backup encrypted only to it has expired (30 days); remove the old recipient. Each manifest records the number of recipients. Rotation with two recipients has no test yet.

### 5.4 Encrypted recovery bundle (server configuration and secrets)
- Implemented in `mda_backup/secrets.py`. Explicit file list (default: `/etc/mda/env`, `/etc/mda/vapid_private.pem`, Caddy configuration, the three service units). Backup credentials (`rclone.conf`, `pgpass`) and any file containing a private identity are **refused**.
- Encrypted with age, uploaded to `secrets/`, and recorded in a manifest with **file paths and hashes only**. Runs as root (its inputs are root-only). 30-day retention.
- Keeping the VAPID private key in the bundle means existing push subscriptions keep working after a rebuild.

### 5.5 PostgreSQL roles and grants
- `pg_dump -Fc` contains schema, data and grants, not cluster roles. Each run also writes `pg_dumpall --roles-only` to `roles/`, encrypted (role password hashes are secrets).
- Rebuild: restore roles on the new PostgreSQL 16 (the role file is applied by the owner with the runbook; **the apply step is not yet tested**), create database `mda`, then `pg_restore --no-owner`, then `alembic current` must equal the manifest value.
- Interim manual copy before the auth release (until the job is installed): run on the Droplet as the database owner:

```bash
install -d -m 0700 /var/backups/mda-pg/manual
sudo -u postgres pg_dump -Fc -Z 6 mda > /var/backups/mda-pg/manual/mda-$(date -u +%Y%m%dT%H%M%SZ)-manual.dump
sudo -u postgres pg_restore --list /var/backups/mda-pg/manual/mda-*-manual.dump > /dev/null && echo "structure ok"
```

This is local only and is not an off-site backup.

### 5.6 Restore drill (never the production database)
1. New machine or container, **no outbound network route** for the restored application (planned for Phase 3; not yet tested).
2. Download the manifest and ciphertext with the recovery token; verify SHA-256.
3. Decrypt with the identity; verify plaintext SHA-256 and table-of-contents count.
4. `mda_backup restore --latest --identity … --target-db mda_restore_<suffix>`. The target name must match `mda_restore_[a-z0-9_]{1,40}`; the production name is refused.
5. The restore neutralises outbound channels, replays the erasure ledger (section 9), and verifies the Alembic version and table count against the manifest.
6. Start the API only, with the restore environment (section 9.3). Do not start the worker. Record date, object, durations and results in a drill log (no personal data).
7. Destroy the restored data.

---

## 6. Full server recovery (Droplet lost)

| Item | Source | In Git? |
|---|---|---|
| Application code | GitHub, a **tagged** release (recorded in a manifest's `code_commit` only if `MDA_BACKUP_CODE_COMMIT` is set; no unit sets it yet) | Yes |
| Deployment scripts, unit files, Caddy template | Repository (Phase 3 adds `deploy/`) | Yes, without secrets |
| Database and grants | Nightly `pg_dump` in R2 | No |
| Roles | `roles/` in R2 | No |
| Environment and VAPID key | `secrets/` bundle (R2) and the password manager | No, never |
| TLS certificates | Issued again by Caddy | Nothing to back up |
| DNS records, Resend domain, Google OAuth redirects | Provider consoles; owner keeps a written copy in the password manager | No |
| SSH access | Owner's key plus a second key | No |

Rebuild order: access (2FA, identity, recovery token) → new current-LTS Droplet in `fra1` with SSH key only, `ufw` 22/80/443 → PostgreSQL 16 bound to localhost → roles → database restore and verification → code at the recorded tag, dependencies, frontend build → secrets bundle decrypted into `/etc/mda/` with the same modes → systemd units and Caddy → DNS (lower TTL in advance) → one manual backup on the new host → smoke test with email to an owner address only → worker last.

**RPO:** up to 24 hours. Pre-deployment backups reduce loss around releases. **RTO target:** about 4 hours, unproven until the first drill.

---

## 7. Retention (replaces the 7/4/3 policy)

- **Nightly, on-demand, roles, secrets bundles and manifests:** 30 days, by native R2 lifecycle expiration. Bucket Lock holds each object for the same 30 days.
- **Erasure ledger:** 60 days (section 9). It must outlive every backup it is replayed onto, so it is kept longer than 30 days.
- **No monthly, weekly or other long-term copies.** Personal data therefore stays for at most about 30 days plus the expiry lag (to be measured on R2).
- **Local ciphertext on the server:** 3 days (for fast restore without a download), removed by the job.
- **Recovery consequence:** a restore can only go back 30 days. Anything older is not recoverable. This is the trade-off the owner accepted with D-108.

---

## 8. Monitoring: missed backups, not only explicit failures

- **Failures** are reported by the `OnFailure` unit and by `status.json`.
- **Missed runs** are found by `mda_backup monitor`, which reads **object names in R2** with the monitor (list-only) token, from a machine other than the Droplet. It compares the expected nights (03:00 local, plus a 2-hour grace, for the last 30 days) with manifests, and reports **critical** for a missed night or a newest backup older than 26 hours (24 h + grace). It therefore reports when the Droplet is down, the timer is disabled, or the job never started. Tested with fixed clocks, including the daylight-saving days.
- **Usage:** `rclone size` on the bucket; warning at 8 GB.
- **Exit codes:** 0 ok, 1 warning, 2 critical. Scheduling of the off-host monitor is an owner decision (example unit in `deploy/backup/systemd/`).
- **Alert channel:** not chosen. Options include email from a dedicated sender, or an external dead-man's switch (which would be a new external service and needs approval).

---

## 9. Restores must not undo deletions, and restored copies must stay silent

### 9.1 Erasure ledger
- Each removal of personal data, starting with account deactivation (D-81 item 8), is recorded as an **append-only object** in `ledger/` **before** the database change. The record holds an operation, the subject's UUID, a time and a reason code. It holds no names or text.
- Only allow-listed operations are replayed: `deactivate_user`, `revoke_sessions_for_user`, `delete_push_subscriptions_for_user`. Each maps to one fixed SQL statement, and the subject must be a canonical UUID. No operation sets a user active.
- On restore, the ledger entries made **after the backup's creation time** are replayed. Earlier entries are already in the backup and are not replayed.
- **Tested:** a deactivation made after the backup is reapplied on restore; without the ledger the old copy reactivates the account (the reason the ledger is mandatory); removals before the backup are not replayed; unknown operations and SQL injection attempts are refused; a ledger write that is not confirmed raises an error, so the caller must not change the database.

### 9.2 What is not yet guaranteed (must be closed before production)
- **The application does not write ledger entries yet.** Until it does, any removal that is not in the ledger will reappear after an older restore. Phase 2 must add the write to the deactivation path, with the ordering "ledger confirmed, then database change".
- **The allow-list covers only what exists today.** Every other personal-data removal path (password-reset rows, identities, any future journal or photo deletions) needs an inventory and a matching operation with a test. The inventory is a Phase 2 task.
- **Credentials for ledger writes** belong to the application, as a write-only token scoped to `ledger/`. This is not yet provisioned.

### 9.3 Restored environments cannot send anything
- `RESTORE_ENV` (in `restore.py`): email mode `off`, capture disabled, push channel `none`, Resend, VAPID and Google settings blank, public base URL `https://restore.invalid` (a reserved name, so no link can point at the real site). The database URL points at the `mda_restore_*` database.
- Database neutralisation after every restore: queued messages become `failed` with reason "restore: outbound suppressed"; push subscriptions are deleted; sessions are revoked.
- **Tested** with the **real application settings and mailer** (`app.core.config`, `app.accounts.mailer`, `app.notifications.worker`): email is refused, no push channel is created, and no Resend or VAPID setting survives, even when leaky production-like values are supplied.
- **Not yet tested:** the network route. The restore machine must have no outbound route to the internet or to the mail and push providers. Phase 3 adds this check.

---

## 10. Repository hygiene

### 10.1 Ancestry
- `feature/production-backups` was created from `chore/merge-main-into-develop` (d21a4fa). `develop` is an ancestor of that branch, but **14 commits are on the base and not on `develop`**: the password-reset and Google sign-in work from `main` (`6ccdddc`, PR #5), the Resend password-reset release (PR #7 and its review fixes), and the `main` merges. These are the authentication release changes.
- **Consequence:** a pull request from this branch into `develop` today would bring those 14 commits with it. That is unrelated to backups and would bypass the separate authentication release.
- **Superseded (2027-01-02):** `develop` no longer exists; this branch merged `main` and its pull request targets `main`.
- `main` was not modified. Other branches and worktrees were not modified. No commit has been made yet on this branch.

### 10.2 Local verification
- Production not touched by Phase 1. The only production access in the audit was the read-only session in section 1.1.
- Local test infrastructure: an isolated PostgreSQL 16 cluster in the session scratch area on port 55432, not the developer's existing server.

---

## 11. Phases and approval gates

| Phase | Scope | Status |
|---|---|---|
| 0 | Approvals: privacy and minors' data (section 12), Cloudflare account owner, decision D-108 accepted | Waiting (owner) |
| **1** | **Local prototype and tests (synthetic data, local S3 mock)** | **Done (63 tests)** |
| 2 | **R2 spike on an empty test bucket with synthetic data only:** lock refusals, lifecycle expiry and its timing, request bodies for lock and lifecycle, overwrite behaviour, retry behaviour, token scopes (no delete under lock), EU endpoint. Then the application ledger write and a privacy-approved inventory of removals. | Next, after owner approval |
| 3 | Production installation on the Droplet: audit of every config location for identities, capture units and Caddy into the repository, deployment-tag discipline, network-isolated restore test, first manual backup, restore drill with measured RTO, timers enabled after two good runs | Requires approval |
| 4 | Monitoring live (off-host), alert channel, monthly drill schedule | Requires approval |

**Production upload** of any personal data requires the organisation's approval (section 12) before phase 3.

---

## 12. Privacy, security and organisational review (not legal advice)

1. **Data:** volunteers, mentors and records about youth. Backups copy everything, including deactivated accounts (D-81 item 8). The privacy notice must describe backups and their 30-day life.
2. **Minors:** storing minors' personal data off-site needs the organisation's approval. CLAUDE.md requires a separately authorised rollout for real data.
3. **Processor contract:** accept Cloudflare's Data Processing Addendum before any upload.
4. **Jurisdiction:** EU bucket plus client-side encryption. The provider holds encrypted dumps and bundles, and plain-text manifests and erasure entries (section 5.1). Cross-border legal access to a US-headquartered provider remains a risk the EU setting does not remove; the organisation decides whether this is acceptable.
5. **Erasure:** a removed record stays in backups for up to 30 days; restores replay the ledger (section 9). The notice must say so.
6. **Access:** least-privilege tokens (section 4.3); named people only; identity access limited to the owner and, if decided, a second named person.
7. **Israeli law:** counsel to confirm whether the security regulations require particular encryption, a documented risk assessment, or breach steps covering backup providers.

**Approval checklist before production upload:**
- [ ] Organisation approves off-site storage of personal data, including minors' data
- [ ] Organisation approves Cloudflare R2 with EU jurisdiction (or chooses another)
- [ ] Cloudflare DPA accepted and filed
- [ ] 30-day retention approved (D-108) and privacy notice updated
- [ ] Ledger write implemented and the removal inventory approved (section 9.2)
- [ ] Identity stored in two places outside the Droplet, confirmed
- [ ] Phase 2 spike passed; Phase 3 restore drill passed

---

## 13. Decisions and open questions

| # | Item | Status |
|---|---|---|
| 1 | Time 03:00 Asia/Jerusalem; 30-day retention; no monthly tier | **Decided (D-108)**; updates D-82 |
| 2 | Cloudflare R2, Standard, EU jurisdiction, private, Bucket Lock 30 d with coordinated lifecycle | **Decided (D-108)**; Phase 2 verifies |
| 3 | age, rclone, manifest-last, read-back verification | Decided (D-108) |
| 4 | On-demand backups kept 30 days under `ondemand/` | Proposed; owner confirms |
| 5 | Secrets bundle, 30 days, run as root | Proposed; owner confirms |
| 6 | Erasure ledger, 60 days, allow-listed operations | Proposed; owner confirms; application write is Phase 2 |
| 7 | RPO 24 h; RTO target 4 h | Owner to accept |
| 8 | Where the second copy of the identity lives | **Owner to name** |
| 9 | Alert channel; optional external dead-man's switch | **Owner to choose**; switch needs approval |
| 10 | Off-host monitor location and token | Owner to choose |
| 11 | Cloudflare billing threshold | Owner |
| 12 | DNS provider for `youthrishon.com` | Owner to confirm (not verified) |
| 13 | Privacy approval for minors' data | **Required before production** |
| 14 | Base branch for the pull request (section 10.1) | Closed: `main` |
| 15 | Cleanup of `/opt/mda/app.*` copies on the Droplet, after checking for secrets | Later |

---

## 14. Phase 1 implementation report

### 14.1 Files
```
deploy/backup/
  README.md                      what is tested locally and what is not
  pytest.ini
  mda_backup/                    policy, config, proc, storage, backup, restore, erasure, monitor, secrets, cli
  r2/r2-policy.json              generated lock and lifecycle intent (checked by a test)
  systemd/                       units for phase 3 (not installed)
  tests/                         conftest, faulty_proxy, fixtures/synthetic_seed.sql, four test modules
docs/PRODUCTION_BACKUP_DESIGN.md this document
docs/DECISIONS.md                D-82 note; D-108
```
No tracked file in `backend/` or `frontend/` was changed. The application was used only read-only (its settings and mailer were imported by the guard tests, and its Alembic history was applied to a scratch database).

### 14.2 Test results (local, 2026-12-05)

| Module | Tests | What it covers |
|---|---|---|
| `test_policy_config_monitor.py` | 28 | DST schedule, 30-day window, staleness boundary, missed nights, lock-versus-expiry validation, generated policy matches the shipped file, configuration refusals, monitor findings |
| `test_backup_restore.py` | 16 | Verified upload and manifest-last, no plaintext after success, on-demand prefix, roundtrip restore with neutralisation, refused target names and identity locations, corrupted ciphertext, manifest mismatch, wrong identity, latest manifest, low disk, missing credentials, CLI exit codes, no delete path in code |
| `test_faults.py` | 8 | Transient failure retried under a new name, permanent failure leaves no manifest and no plaintext, orphan ciphertext without manifest ignored and reported, SIGKILL during upload leaves no plaintext and no manifest, next run sweeps stale plaintext, concurrent run refused (exit 75), lock released, restore on a fresh machine |
| `test_erasure_secrets_guard.py` | 11 | Erasure reapplied after restore, not for earlier removals, minimal ledger content, injection and forged operations refused, no statement sets a user active, unconfirmed ledger write raises, secrets bundle round trip and refusals, restored settings and mailer refuse email and push, neutralisation |
| **Total** | **63 passed** (about 23 s) | |

**Mutation check:** disabling the push-subscription deletion in the restore step makes the roundtrip test fail, so the neutralisation test is effective.

Notes from the run: the proxy in front of the S3 mock needed two fixes that were test-harness bugs, not product bugs (chunked request bodies; HEAD responses must keep the object's real size). Tests use the local PostgreSQL 16 client tools (`MDA_BACKUP_TEST_PG_BIN`); PostgreSQL 14 tools on the PATH fail against a 16 server, which is why the pin exists.

### 14.3 Tested locally versus needs Cloudflare
- **Locally tested:** every item in section 14.2, against PostgreSQL 16 with the application's real Alembic history and synthetic rows, rclone 1.76 against `rclone serve s3`, and age 1.4.
- **Needs R2 (Phase 2):** Bucket Lock refusals; lifecycle expiry and its timing; lock and lifecycle request bodies; overwrite refusal under lock; R2 retry behaviour; token scopes; EU endpoint; billing alerts.
- **Needs the Droplet or a separate machine (Phase 3):** systemd timers and `RuntimeDirectory` cleanup; `systemd-analyze calendar` with Asia/Jerusalem; network-isolated restore; the `pg_dumpall` role application; the off-host monitor; real timing for RTO.

### 14.4 Outstanding risks
1. **Ledger not yet written by the application.** Until it is, an older restore can reactivate removed accounts or restore removed data. This is the most important gap; it is a Phase 2 application change.
2. **Removal inventory incomplete.** Only three operations are allow-listed.
3. **Identity loss** makes all backups unreadable. Mitigated only by two physical or account locations, which the owner must confirm.
4. **Killed runs** can leave plaintext in tmpfs until the next run or reboot. Mitigated by the sweep (tested), `RuntimeDirectoryPreserve=no`, and by removing plaintext before upload.
5. **Lifecycle timing** may keep objects a day or so beyond 30 days; unmeasured.
6. **Bucket Lock** cannot be shortened after it is set, and mistakes stay for 30 days. Test on an empty bucket first.
7. **Single host and single operator.** Recovery depends on the owner's accounts and 2FA recovery codes.
8. **Restore window is 30 days.** Older state is not recoverable by design.
9. **Secrets bundle** holds production secrets encrypted with the same identity. Its custody matters as much as the database's.
10. **Off-host monitor and alert channel** are not deployed; until they are, a silent failure is detected only at the next manual check.
11. **Droplet image** is marked retired by DigitalOcean; the rebuild must use a current LTS image.
12. **Code on the server is not a Git checkout.** The tagged-release rule in section 6 is required before recovery can be trusted.

### 14.5 Proposed next phase (Phase 2, after approval)
1. Create an **empty test bucket** in R2 with EU jurisdiction and the lock and lifecycle rules in `r2-policy.json` (translated to the verified API bodies). Use a **synthetic** dump only.
2. Measure: deletion refusal under lock; expiry timing at 30 days; overwrite refusal; retry behaviour for injected 5xx (where possible); token scope (delete refused under lock; list allowed).
3. Pin `rclone` and `age` versions; record them in the manifest.
4. Application: add the ledger write to account deactivation, ordered before the database change, with a test; inventory every personal-data removal path and extend the allow-list with tests.
5. Re-run the 63 tests and add the R2 spike results to section 14.3.

No Phase 2 step touches production, creates a paid resource, or uploads real data before the approvals in section 12.
