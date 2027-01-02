# Password reset and Google sign-in: setup

Status: 2026-12-04. Secrets live on the server in `/etc/mda/env` and on the owner's Mac in `~/mda-local-data/` (outside Git). Never paste them into a chat or a commit.

Server state is in [DEPLOYMENT.md](DEPLOYMENT.md). This file describes how the features work and how to set them up.

## 1. Email: password reset through Resend

**Resend is the only email provider.** Reset emails are sent through Resend's HTTPS API from the verified domain `youthrishon.com`. Mailjet, Brevo and Gmail sending have been removed from the code. SMTP is not used: the Droplet cannot reach SMTP ports.

Resend answers "accepted" when it queues a message. Queued is not proof of delivery.

### 1.1 Variables

Names are read by `backend/app/core/config.py` (prefix `MDA_`).

| Name | Value |
|---|---|
| `MDA_EMAIL_MODE` | `resend` for live use. `capture` for local development and the e2e stack (writes files, sends nothing). `off` sends nothing. |
| `MDA_RESEND_API_KEY` | Resend API key with **sending access** only, created in the Resend dashboard. A production key, never a test key. |
| `MDA_EMAIL_FROM_ADDRESS` | `notifications@youthrishon.com` (must be on the verified domain). |
| `MDA_EMAIL_FROM_NAME` | Defaults to `נוער מדא`. |
| `MDA_PUBLIC_BASE_URL` | `https://youthrishon.com`. Reset links are built from this only, never from a request header. |
| `MDA_COOKIE_SECURE` | `true` on the public HTTPS site. |
| `MDA_EMAIL_CAPTURE_DIR` | Local only: folder for captured messages. Defaults to `~/mda-local-data/outbox`. |

With `MDA_EMAIL_MODE=resend`, the app refuses to send unless `MDA_RESEND_API_KEY` and `MDA_EMAIL_FROM_ADDRESS` are both set. A key alone does nothing; the mode must be `resend`. Any other mode value sends nothing.

When Resend accepts a message, the app logs the Resend message id (not a secret). When it refuses or cannot be reached, the reset request is still answered neutrally, no usable link is left behind, and the server logs `password reset not sent: <reason>`. The key and the link are never logged.

### 1.2 Resend setup

1. In Resend, the domain `youthrishon.com` must show as **verified**. Its DNS records are in Spaceship: DKIM TXT `resend._domainkey`, the `rsend` and `send` CNAMEs, and the `_dmarc` TXT.
2. In Resend, go to **API Keys → Create API key**. Give it **Sending access** only, restricted to `youthrishon.com` if offered. Copy it once.
3. Enter the key on the server yourself (section 1.4). Never paste it into a chat, a commit or a shared screen.

### 1.3 Test with one real message

1. Open `https://youthrishon.com/login`, choose "שכחתי סיסמה", and enter your own registered address.
2. The screen shows the same neutral message in every case.
3. Check the inbox and the spam folder.
4. If nothing arrives after a few minutes, check the Resend dashboard (**Emails**) for the status of the message. Then check the server log, which records the reason and never a secret:

   ```bash
   journalctl -u mda-api -n 50 --no-pager | grep -E 'resend|password reset'
   ```

### 1.4 Switching the server to Resend (owner runs this)

Not yet applied. Run the read-only checks in DEPLOYMENT.md first, then:

1. Back up the environment file (this keeps the current values for rollback):

   ```bash
   cp -a /etc/mda/env /etc/mda/env.bak-$(date +%F-%H%M)
   ```

2. Check the current mode and sender without printing secrets:

   ```bash
   grep -E '^MDA_(EMAIL_MODE|EMAIL_FROM_ADDRESS|PUBLIC_BASE_URL|COOKIE_SECURE)=' /etc/mda/env
   ```

3. Edit the file yourself (`nano /etc/mda/env`). Set these lines, enter the key yourself, and remove any `MDA_MAILJET_*`, `MDA_GMAIL_*` or `MDA_BREVO_*`/`BREVO_*` lines:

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

If the restored file has an old mode, the new code refuses to send (it has no Mailjet, Brevo or Gmail route), and reset requests are still answered neutrally. Set `MDA_EMAIL_MODE=off` to stop attempts entirely.

## 2. Google sign-in

Enabled only when `MDA_GOOGLE_CLIENT_ID` and `MDA_GOOGLE_CLIENT_SECRET` are set. `GET /api/auth/capabilities` shows
`{"google": true}` when it is on. Scopes: `openid email profile` only.

**Identity.** Accounts are matched by Google's stable `sub` (table `external_identities`), never by email alone.

**Three cases, by design:**
1. **Linked identity:** signs in directly, if the account is active.
2. **New identity, address not registered:** a registration draft (`sso_signups`) is created for 15 minutes
   (`MDA_SSO_DRAFT_MINUTES`). The person chooses a weekday and gives a phone number, then waits for manager approval,
   as for every registration. There is at most one draft per Google identity. Each new sign-in replaces it and its cookie.
3. **New identity, address already registered:** nothing is created or linked. If the account is active and has a
   password, the person is offered the switch to Google-only sign-in (below). Otherwise the answer says to sign in with
   the password and link Google from the profile; an inactive account is refused.

**Linking an existing account.** From the profile, the person enters the password again (re-authentication), then
completes the Google step. One Google identity per account. A Google account already linked elsewhere is refused.
Linking never happens from an email match.

**Switching a password account to Google-only sign-in (D-109).** During a Google sign-in whose verified address
belongs to an active password account, the person is asked on `/switch-google` whether to switch. The offer is kept in
`google_switch_offers` (hashed one-time token in the cookie `mda_switch_offer`, lifetime `MDA_SWITCH_OFFER_MINUTES`,
default 15). Nothing changes until the person confirms; no password is asked for, because the Google sign-in is the
proof. On confirm, in one transaction: the Google identity is linked, `password_hash` is cleared,
`users.password_disabled_at` is set, all sessions and open reset links of the account are ended, the audit log gets
`password_switched_to_google`, and the person is signed in. Decline discards the offer. The switch is refused if the
account already has another Google identity, or if the identity is taken after the offer was made.
- A switched account cannot reset its password itself: the self-service reset gives the neutral answer and sends nothing.
- An admin can send a reset for the account from the admin user card (`POST /api/admin/users/{id}/password-reset`).
  Completing that reset clears `password_disabled_at` and turns the password back on. This is the way back if the
  Google account is lost.

**Google-only accounts** have no password. They can set one through the password reset link (sent to the registered
address). That link is single use, lasts one hour and revokes the account's sessions when used.

**Cleanup.** The worker deletes expired drafts on every pass (`sso_drafts_purged` in its log line). A completed draft
is deleted at once, so no name or address is kept after the account exists.

## 3. Automated tests

The tests use a capture folder, a fake HTTP layer for the Resend API, and mocked Google responses. Nothing is sent to real people during testing. The real Resend send and the real Google consent flow are checked by hand, as above.

The Playwright e2e test (`frontend/e2e/password-reset.spec.ts`) runs against the disposable e2e stack, which captures mail to a folder (`scripts/e2e-stack.sh`).

```bash
cd backend
MDA_TEST_DATABASE_URL=postgresql+psycopg://<user>@localhost:5432/mda_test \
  python -m pytest tests/test_password_reset_google.py -q
```

The test database name must end in `_test`; the suite drops and recreates its schema.

## 4. Remember Me and session policy

**What the checkbox does.** "זכור אותי" is on by default on the login screen. The choice is sent with the password
login, and it is carried through Google sign-in (`/api/auth/google/start?remember=1|0`), so both methods behave the same.

| | Remember Me on (default) | Remember Me off |
|---|---|---|
| Cookie | persistent, Max-Age 30 days | browser-session cookie (no Max-Age) |
| Absolute end (`sessions.expires_at`) | 30 days after sign-in | 12 hours after sign-in |
| Idle timeout | 30 days without activity | 12 hours without activity |

The lifetime is enforced on the server (`session_is_live`). A cookie that outlives the server-side session does
nothing. Settings: `MDA_SESSION_REMEMBER_DAYS` (30), `MDA_SESSION_SHORT_HOURS` (12).

**Existing sessions are not changed.** A session created before this release keeps its original policy (30 days of
inactivity, no absolute end). The new lifetimes apply only to sessions created by a login after the upgrade, when
the person makes their Remember Me choice. Nothing is extended or invalidated automatically.

**Decisions in this release (approved):**
- The 12-hour "normal" session is a configuration value (`MDA_SESSION_SHORT_HOURS`).
- Remember Me sessions also end 30 days after sign-in even when used. This is stricter than the earlier rule
  ("30 days of inactivity"), and it matches "up to 30 days" in the product requirement.
- Manager accounts use the same policy. Stricter rules for managers (a shorter remember-me window, or a password
  prompt before sensitive actions) are a product decision and are not implemented.

**Session safety:**
- Logging in ends any session the browser already held (session fixation).
- Logout ends the session on the server, so a copied cookie stops working.
- A password reset ends every session of that account (existing behaviour, still tested).
- A blocked (inactive) account is refused on its next request.
- Passwords are never stored in the browser (no localStorage or sessionStorage use for credentials).
- Cookies: HttpOnly, SameSite=Lax, and Secure when `MDA_COOKIE_SECURE=true` (required behind HTTPS).

**Not in scope:** passkeys, biometric sign-in and device management.
## 5. Backlog: session revocation for account deletion and blocking (not implemented)

These are separate backlog items. When they are built, they must meet these requirements:
- **Account deletion:** revoke every session of the account (`sessions.revoked_at`) in the same transaction that
  removes or anonymises the account; keep Google identities and drafts from being reused (delete `external_identities`
  rows and any `sso_signups` for the account's identities).
- **Blocking (status `inactive`):** revoke every session at the moment of blocking, not only refuse them on the next
  request. The next-request refusal already exists as a backstop.
- **Both:** write an audit row, and add a test that a copied cookie stops working immediately.
