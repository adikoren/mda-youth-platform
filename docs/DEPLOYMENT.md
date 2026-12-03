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
| Email provider | Decided: Resend | Mailjet is not used. Server mode not yet checked (4.5). |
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
