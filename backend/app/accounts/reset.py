"""Password reset (שכחתי סיסמה). Decisions: neutral answers, single-use tokens stored as hashes, one hour,
atomic consumption, all sessions revoked on success. A reset never changes status, roles or approval, and never
signs the person in. Rate limits are per IP and per account identifier, without locking out normal logins."""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.accounts import mailer
from app.accounts.models import AuthSession, PasswordReset, User
from app.accounts.security import hash_password, new_token, normalize_email, reset_email_limiter, reset_ip_limiter, token_hash
from app.audit.service import record
from app.core.config import get_settings
from app.core.db import get_engine

log = logging.getLogger("mda.reset")

NEUTRAL_MESSAGE = "אם קיים חשבון עם כתובת המייל הזו, יישלח אליו קישור לאיפוס סיסמה."


def _reset_link(token: str) -> str:
    base = get_settings().public_base_url.rstrip("/")
    if not base:
        raise mailer.MailNotConfigured("MDA_PUBLIC_BASE_URL is not set")
    return f"{base}/reset?token={token}"


@dataclass(frozen=True)
class PendingReset:
    """A saved reset link that still has to be emailed. The token itself is never stored in this form."""
    user_id: object
    email: str
    token: str


def request_reset(db: Session, email: str, ip: str, now: datetime) -> PendingReset | None:
    """Saves a new link for a known, active account and returns it. The caller answers neutrally and sends the
    email afterwards with deliver(), so the response time does not depend on the mail provider."""
    email = normalize_email(email)
    if not reset_ip_limiter.allow(ip) or not reset_email_limiter.allow(email):
        return None
    user = db.scalar(select(User).where(User.email == email))
    # Google-only accounts (no password yet) get the same link: the mailbox proves ownership, and the reset is how such
    # a person chooses a password. Inactive accounts never get one.
    if user is None or user.status == "inactive":
        return None
    # An account that switched to Google-only sign-in cannot reset its password itself. Only an admin can send a reset
    # (create_admin_reset), and completing that reset turns the password back on.
    if user.password_disabled_at is not None:
        return None
    return _new_link(db, user, now)


def create_admin_reset(db: Session, user: User, now: datetime) -> PendingReset:
    """A reset link started by an admin. Allowed for any active account, including one that switched to Google-only."""
    return _new_link(db, user, now)


def _new_link(db: Session, user: User, now: datetime) -> PendingReset:
    # A new request replaces any earlier unused link for this account.
    db.execute(update(PasswordReset).where(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None))
               .values(used_at=now))
    token = new_token()
    db.add(PasswordReset(user_id=user.id, token_hash=token_hash(token), created_at=now,
                         expires_at=now + timedelta(minutes=get_settings().reset_token_minutes)))
    db.commit()
    return PendingReset(user_id=user.id, email=user.email, token=token)


def deliver(pending: PendingReset) -> None:
    """Sends the saved link. Runs after the response. If the mail cannot be sent, the link is revoked so it cannot
    be used without the person having received it. Only the reason is logged, never the token."""
    try:
        link = _reset_link(pending.token)
        mailer.send(
            to=pending.email,
            subject="איפוס סיסמה — נוער מדא",
            text=f"לאיפוס הסיסמה פתחו את הקישור (תקף לשעה אחת):\n{link}\n\nאם לא ביקשתם, אפשר להתעלם.",
            html=f'<p dir="rtl">לאיפוס הסיסמה לחצו על הקישור (תקף לשעה אחת):</p>'
                 f'<p dir="rtl"><a href="{link}">איפוס סיסמה</a></p>'
                 f'<p dir="rtl">אם לא ביקשתם, אפשר להתעלם.</p>',
        )
    except mailer.MailNotConfigured as exc:
        log.error("password reset email not sent; link revoked (reason: %s)", exc)
        with Session(get_engine()) as db:
            db.execute(update(PasswordReset).where(PasswordReset.token_hash == token_hash(pending.token))
                       .values(used_at=datetime.now(timezone.utc)))
            db.commit()
        return
    with Session(get_engine()) as db:
        record(db, actor_id=pending.user_id, action="password_reset_requested", object_type="user",
               object_id=pending.user_id, now=datetime.now(timezone.utc))
        db.commit()


def token_status(db: Session, token: str, now: datetime) -> str:
    row = db.scalar(select(PasswordReset).where(PasswordReset.token_hash == token_hash(token)))
    if row is None:
        return "invalid"
    if row.used_at is not None:
        return "used"
    if row.expires_at <= now:
        return "expired"
    return "valid"


def reset_password(db: Session, token: str, new_password: str, now: datetime) -> str:
    """Returns "ok" or the reason the link cannot be used: "used", "expired" or "invalid"."""
    user_id = db.execute(
        update(PasswordReset)
        .where(PasswordReset.token_hash == token_hash(token), PasswordReset.used_at.is_(None),
               PasswordReset.expires_at > now)
        .values(used_at=now)
        .returning(PasswordReset.user_id)
    ).scalar()
    if user_id is None:
        db.rollback()
        return token_status(db, token, now)
    user = db.get(User, user_id)
    user.password_hash = hash_password(new_password)
    user.password_disabled_at = None  # a completed reset turns the password back on (after an admin's reset)
    # Every session and every other outstanding link for this account stops working.
    db.execute(update(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
               .values(revoked_at=now))
    db.execute(update(PasswordReset).where(PasswordReset.user_id == user_id, PasswordReset.used_at.is_(None))
               .values(used_at=now))
    record(db, actor_id=user_id, action="password_reset_completed", object_type="user", object_id=user_id, now=now)
    db.commit()
    return "ok"
