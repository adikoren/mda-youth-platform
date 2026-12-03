# Password reset and Google sign-in: setup

Status: 2026-12-03. Secrets live on the server in `/etc/mda/env` and on the owner's Mac in `~/mda-local-data/` (outside Git). Never paste them into a chat or a commit.

Server state is in [DEPLOYMENT.md](DEPLOYMENT.md). This file describes how the features work and how to set them up.

## 1. Email: password reset through Resend

Live reset emails are sent by **Resend** (HTTPS API) from the verified domain `youthrishon.com`. This is the only live route.

- SMTP is not used: the Droplet cannot reach SMTP ports.
- Gmail API is kept as an alternative (section 1.4). Its setup is not finished.
- Mailjet is closed and is not used. `MDA_EMAIL_MODE=mailjet` remains in `backend/app/accounts/mailer.py` as dormant code only. Do not select it.

Resend, like Gmail, answers "accepted" when it queues a message. Queued is not proof of delivery.

### 1.1 Variables

Names are read by `backend/app/core/config.py` (prefix `MDA_`).

| Name | Value |
|---|---|
| `MDA_EMAIL_MODE` | `resend` for live use. `gmail` for the Gmail route. `capture` for local development (writes files, sends nothing). `off` sends nothing. |
| `MDA_RESEND_API_KEY` | Resend API key with **sending access** only, created in the Resend dashboard. A production key, never a test key. |
| `MDA_EMAIL_FROM_ADDRESS` | `notifications@youthrishon.com` (must be on the verified domain). |
| `MDA_EMAIL_FROM_NAME` | Defaults to `נוער מדא`. |
| `MDA_PUBLIC_BASE_URL` | `https://youthrishon.com`. Reset links are built from this only, never from a request header. |
| `MDA_COOKIE_SECURE` | `true` on the public HTTPS site. |
| `MDA_GMAIL_CLIENT_ID`, `MDA_GMAIL_CLIENT_SECRET`, `MDA_GMAIL_REFRESH_TOKEN` | Gmail route only. |

With `MDA_EMAIL_MODE=resend`, the app refuses to send unless `MDA_RESEND_API_KEY` and `MDA_EMAIL_FROM_ADDRESS` are both set. A key alone does nothing; the mode must be `resend`.

When Resend accepts a message, the app logs the Resend message id (not a secret). When it refuses or cannot be reached, the reset request is still answered neutrally, no usable link is left behind, and the server logs `password reset not sent: <reason>`. The key and the link are never logged.

### 1.2 Resend setup

1. In Resend, the domain `youthrishon.com` must show as **verified**. Its DNS records are in Spaceship: DKIM TXT `resend._domainkey`, the `rsend` and `send` CNAMEs, and the `_dmarc` TXT.
2. In Resend, go to **API Keys → Create API key**. Give it **Sending access** only, restricted to `youthrishon.com` if offered. Copy it once.
3. Enter the key on the server yourself (section 1.5). Never paste it into a chat, a commit or a shared screen.

### 1.3 Test with one real message

1. Open `https://youthrishon.com/login`, choose "שכחתי סיסמה", and enter your own registered address.
2. The screen shows the same neutral message in every case.
3. Check the inbox and the spam folder.
4. If nothing arrives after a few minutes, check the Resend dashboard (**Emails**) for the status of the message. Then check the server log, which records the reason and never a secret:

   ```bash
   journalctl -u mda-api -n 50 --no-pager
   ```

### 1.4 Gmail API route (alternative, not finished)

Use only if Resend is not available. The Google steps below were not completed successfully.

1. Sign in with the dedicated Gmail account. Create a project (for example `mda-youth`).
2. **APIs & Services → Library**: enable the **Gmail API**.
3. **APIs & Services → OAuth consent screen**: user type **External**, app name `נוער מדא`, support and developer e-mail = the Gmail address. Under **Scopes**, add `https://www.googleapis.com/auth/gmail.send` only.
4. Press **Publish app** (move to "In production"). While the app stays in "Testing", Google expires refresh tokens after 7 days and reset emails stop.
5. **Credentials → Create credentials → OAuth client ID**, type **Desktop app**.
6. From the repository folder run `python3 scripts/gmail-refresh-token.py`. It writes `~/mda-local-data/gmail-oauth.env` (permissions 600) and prints only that path.
7. On the server, set `MDA_EMAIL_MODE=gmail`, `MDA_GMAIL_CLIENT_ID`, `MDA_GMAIL_CLIENT_SECRET`, `MDA_GMAIL_REFRESH_TOKEN` and `MDA_EMAIL_FROM_ADDRESS` in `/etc/mda/env`, then `systemctl restart mda-api`.

### 1.5 Switching the server to Resend (owner runs this)

Not yet applied. Run the read-only checks in DEPLOYMENT.md first, then:

1. Back up the environment file (this keeps the current values for rollback):

   ```bash
   cp -a /etc/mda/env /etc/mda/env.bak-$(date +%F-%H%M)
   ```

2. Check the current mode and sender without printing secrets:

   ```bash
   grep -E '^MDA_(EMAIL_MODE|EMAIL_FROM_ADDRESS|PUBLIC_BASE_URL|COOKIE_SECURE)=' /etc/mda/env
   ```

3. Edit the file yourself (`nano /etc/mda/env`). Set or change only these lines, and enter the key yourself:

   ```
   MDA_EMAIL_MODE=resend
   MDA_RESEND_API_KEY=<the Resend key>
   MDA_EMAIL_FROM_ADDRESS=notifications@youthrishon.com
   MDA_PUBLIC_BASE_URL=https://youthrishon.com
   MDA_COOKIE_SECURE=true
   ```

4. Restart the API and confirm it is running:

   ```bash
   systemctl restart mda-api && systemctl is-active mda-api
   ```

   The worker does not send reset email, so it needs no restart for this change.

5. Confirm the public address answers:

   ```bash
   curl -sI https://youthrishon.com/api/health | head -1
   ```

   Expected: `HTTP/2 200`.

**Rollback:**

```bash
cp -a /etc/mda/env.bak-<the-stamp> /etc/mda/env && systemctl restart mda-api
```

If the restored file still has `MDA_EMAIL_MODE=mailjet`, sending is refused (Mailjet is not used) and reset requests are still answered neutrally. Set `MDA_EMAIL_MODE=off` to stop attempts entirely.

## 2. Google sign-in (deferred, not a priority)

Not configured on the server. `GET /api/auth/capabilities` returns `{"google": false}` and `GET /api/auth/google/start` returns 404 (checked 2026-12-03). The button is hidden until both variables are set.

Variables: `MDA_GOOGLE_CLIENT_ID`, `MDA_GOOGLE_CLIENT_SECRET`. The redirect URI is built from `MDA_PUBLIC_BASE_URL`.

When this is picked up again, in Google Cloud Console:

1. Create (or choose) a project, then **APIs & Services → OAuth consent screen**. Choose External, add the app name, and add the owner's address as a test user while the app is in testing.
2. Under **Scopes**, add only `openid`, `email` and `profile`.
3. **Credentials → Create credentials → OAuth client ID**, type **Web application**.
4. Add these **Authorized redirect URIs**:
   - Local: `http://localhost:5173/api/auth/google/callback`
   - Public: `https://youthrishon.com/api/auth/google/callback`
   - Old address, while old links exist: `https://188-166-161-195.sslip.io/api/auth/google/callback`
5. Add the client ID and secret to `/etc/mda/env` (or `secrets.env` locally). **Add the redirect URI before any change to `MDA_PUBLIC_BASE_URL`**, or sign-in breaks.

Linking an existing account: sign in with email and password, open **החשבון שלי** (`/profile`), enter the password again, then press "קישור Google". The Google address must match the account's email. Signing in with Google alone never links an account by email.

## 3. Automated tests

The tests use a capture folder, a fake HTTP layer for Resend, Gmail and Google, and mocked Google responses. Nothing is sent to real people during testing. The real Resend send, the real Google token exchange and the real consent flow are checked by hand, as above.

```bash
cd backend
MDA_TEST_DATABASE_URL=postgresql+psycopg://<user>@localhost:5432/mda_test \
  python -m pytest tests/test_password_reset_google.py -q
```

The test database name must end in `_test`; the suite drops and recreates its schema.
