# MDA backup tooling (Phase 1 prototype)

Status: **local prototype only.** Nothing here is installed on any server, nothing talks to Cloudflare,
and no production data is used. The design and approval gates are in
[`docs/PRODUCTION_BACKUP_DESIGN.md`](../../docs/PRODUCTION_BACKUP_DESIGN.md).

## What is here

| Path | Purpose |
|---|---|
| `mda_backup/policy.py` | Schedule (03:00 Asia/Jerusalem), 30-day retention, object prefixes, R2 lock and lifecycle definition, missed-backup rules |
| `mda_backup/config.py` | Environment configuration; refuses a private age identity on the server |
| `mda_backup/backup.py` | dump → structure check → SHA-256 → age → verified upload → manifest last; lock; cleanup |
| `mda_backup/restore.py` | download → verify → decrypt → verify → new `mda_restore_*` database → neutralise outbound → replay ledger → verify |
| `mda_backup/erasure.py` | Append-only erasure ledger and its allow-listed replay |
| `mda_backup/monitor.py` | Missed-backup and storage-usage check (reads object names only) |
| `mda_backup/secrets.py` | Encrypted recovery bundle of server configuration |
| `mda_backup/storage.py` | rclone (S3 backend) wrapper. **No delete operation exists** |
| `r2/r2-policy.json` | Generated lock and lifecycle policy (`python -m mda_backup policy --write r2/r2-policy.json`) |
| `systemd/` | Units for production. Not installed; reviewed in Phase 3 |
| `tests/` | Pytest suite (synthetic data, local S3 mock, real PostgreSQL 16, real age and rclone) |

## Requirements for the tests

- Python 3.12 with the backend dependencies (`backend/requirements.txt`) and `pytest`
- rclone (tested with 1.76), age (1.4) and PostgreSQL 16 client and server tools
- A PostgreSQL 16 server reachable with `MDA_BACKUP_TEST_PG_HOST`, `MDA_BACKUP_TEST_PG_PORT`,
  `MDA_BACKUP_TEST_PG_USER` (default `127.0.0.1:55432 postgres`, trust authentication), and client tools in
  `MDA_BACKUP_TEST_PG_BIN` (default `/opt/homebrew/opt/postgresql@16/bin`). Use a **scratch** server only.

Run:

```bash
cd deploy/backup
python -m pytest
```

Tests skip with a clear message when a tool or the PostgreSQL server is missing.

## Local commands (never run against production)

```bash
export MDA_BACKUP_BUCKET=mda-test MDA_BACKUP_RCLONE_REMOTE=r2test MDA_BACKUP_PG_DATABASE=mda_scratch
python -m mda_backup backup --kind nightly
python -m mda_backup backup --kind ondemand --label pre-migration-0003
python -m mda_backup restore --latest --identity /path/to/recovery/identity.txt --target-db mda_restore_check
python -m mda_backup monitor --with-usage
python -m mda_backup policy
```

Exit codes: `0` ok · `1` operation failed · `2` configuration unsafe · `3` credentials or remote unreachable ·
`75` another run holds the lock. `monitor`: `0` ok · `1` warning · `2` critical.

## What is tested locally versus what needs real Cloudflare R2

**Tested locally (this prototype, synthetic data):**

- backup creation and age encryption; SHA-256 of plaintext and ciphertext; table-of-contents check
- upload with read-back verification; manifest written last; manifest-less objects ignored
- successful restore into a new database; neutralisation of outbound messages, push subscriptions and sessions
- corrupted ciphertext, mismatched manifest, wrong identity: each fails closed, no database created
- interrupted upload (SIGKILL), retry under a new name after a transient failure, permanent failure cleanup
- plaintext removed after success and after failure; stale plaintext swept on the next run
- concurrent run refused (exit 75); lock released when the holder dies
- credentials missing or wrong: no data produced; low disk: stops before dumping
- retention and schedule boundaries (30-day window, DST, 26-hour staleness, missed nights)
- erasure replay: a removal after the backup is reapplied; removals before it are not; only allow-listed operations
- secrets bundle: round trip, backup credentials and private keys refused
- restored environment: real application settings and mailer refuse email and push (`app.core.config`, `app.accounts.mailer`)

**Not tested locally (requires Cloudflare R2, Phase 2 with approval and an empty test bucket):**

- Bucket Lock enforcement: refused deletes and overwrites under the 30-day rule
- Lifecycle expiration: whether objects expire at 30 days, and the delay before deletion
- Lock and lifecycle interaction (the documented rule is that the lock takes precedence)
- Lifecycle and lock request bodies: the field names in `r2/r2-policy.json` are intent, not verified API shapes
- R2 retry and consistency behaviour under real network faults; rate limits
- EU jurisdiction endpoint and token scoping (no admin permissions, no delete permission under lock)
- Usage and billing alerts in the Cloudflare account

**Not tested locally at all (Phase 3, on a separate machine):**

- Network isolation of a restored environment (no outbound route); a Docker or VM check is planned
- The systemd units, timers and `RuntimeDirectory` cleanup on the real host
- A real restore drill on a new Droplet, and measured RTO
