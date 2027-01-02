"""Google sign-in (OpenID Connect, authorization code flow). Scopes: openid, email, profile only.

Identity is the provider's stable `sub`, stored in external_identities. Email is never a permanent identifier and is
never enough to sign in or link: an existing account is linked only from its own profile, after the person signs in
with the password (re-authentication), or by an explicit "switch to Google-only" confirmation (offer, see confirm_switch). A Google identity without a linked account gets no account: the existing
registration and manager approval apply.
"""
import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlencode

import httpx
from google.auth import exceptions as google_exceptions
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.accounts.models import AuthSession, ExternalIdentity, GoogleSwitchOffer, OAuthState, PasswordReset, SsoSignup, User
from app.accounts.security import normalize_email
from app.audit.service import record
from app.core.config import get_settings

PROVIDER = "google"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = ("accounts.google.com", "https://accounts.google.com")


class GoogleError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def enabled() -> bool:
    s = get_settings()
    return bool(s.google_client_id and s.google_client_secret)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _redirect_uri() -> str:
    base = get_settings().public_base_url.rstrip("/")
    if not base:
        raise GoogleError("not_configured")
    return f"{base}/api/auth/google/callback"


def start(db: Session, now: datetime, purpose: str, user_id=None, remember: bool = True) -> str:
    """Creates a single-use state and nonce and returns the Google consent URL."""
    if not enabled():
        raise GoogleError("not_configured")
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    db.add(OAuthState(state_hash=_hash(state), nonce_hash=_hash(nonce), purpose=purpose, user_id=user_id, remember=remember,
                      created_at=now, expires_at=now + timedelta(minutes=get_settings().oauth_state_minutes)))
    db.commit()
    return AUTH_URL + "?" + urlencode({
        "client_id": get_settings().google_client_id, "redirect_uri": _redirect_uri(), "response_type": "code",
        "scope": "openid email profile", "state": state, "nonce": nonce, "prompt": "select_account",
    })


def exchange_code(code: str) -> str:
    """Trades the code for the id_token at Google. Returns the raw id_token."""
    s = get_settings()
    try:
        r = httpx.post(TOKEN_URL, timeout=10, data={
            "code": code, "client_id": s.google_client_id, "client_secret": s.google_client_secret,
            "redirect_uri": _redirect_uri(), "grant_type": "authorization_code"})
    except httpx.HTTPError:
        raise GoogleError("provider_unavailable") from None
    if r.status_code != 200 or "id_token" not in r.json():
        raise GoogleError("token_exchange_failed")
    return r.json()["id_token"]


def verify_id_token(raw: str) -> dict:
    """Checks signature, issuer, audience and expiry (google-auth). Raises GoogleError on any failure."""
    try:
        claims = google_id_token.verify_oauth2_token(raw, google_requests.Request(), get_settings().google_client_id)
    except ValueError:
        raise GoogleError("invalid_token") from None
    except google_exceptions.GoogleAuthError:
        # Google's certificates could not be fetched (transport error): report it, do not crash the callback.
        raise GoogleError("provider_unavailable") from None
    if claims.get("iss") not in ISSUERS:
        raise GoogleError("invalid_token")
    return claims


def consume_state(db: Session, state: str, now: datetime) -> OAuthState:
    """Atomic single use: the state can be consumed once, even with two concurrent callbacks."""
    row = db.execute(
        update(OAuthState)
        .where(OAuthState.state_hash == _hash(state), OAuthState.used_at.is_(None), OAuthState.expires_at > now)
        .values(used_at=now)
        .returning(OAuthState.id, OAuthState.nonce_hash, OAuthState.purpose, OAuthState.user_id, OAuthState.remember)
    ).first()
    if row is None:
        db.rollback()
        raise GoogleError("state_invalid")
    db.commit()
    return row


@dataclass(frozen=True)
class Outcome:
    purpose: str
    user: User | None  # set for a sign-in or a completed link
    remember: bool = True  # Remember Me choice made before the Google step, applied to the session
    draft_token: str | None = None  # set for a new SSO registration (cookie value, single use)
    offer_token: str | None = None  # set when an existing password account can switch to Google (cookie value)


def complete(db: Session, code: str, state: str, now: datetime) -> Outcome:
    st = consume_state(db, state, now)
    claims = verify_id_token(exchange_code(code))
    if _hash(claims.get("nonce", "")) != st.nonce_hash:
        raise GoogleError("nonce_mismatch")
    if claims.get("email_verified") is not True or not claims.get("email") or not claims.get("sub"):
        raise GoogleError("email_not_verified")
    sub, email = str(claims["sub"]), normalize_email(claims["email"])
    linked = db.scalar(select(ExternalIdentity).where(ExternalIdentity.provider == PROVIDER,
                                                      ExternalIdentity.subject == sub))

    if st.purpose == "link":
        owner = db.get(User, st.user_id)
        if owner is None or owner.email != email:
            raise GoogleError("link_email_mismatch")
        if linked is not None and linked.user_id != owner.id:
            raise GoogleError("identity_in_use")
        if linked is None:
            # One Google identity per account. The unique constraint on (provider, subject) settles a race between
            # two link attempts for the same Google account: the loser gets identity_in_use and changes nothing.
            other = db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.provider == PROVIDER,
                                                                ExternalIdentity.user_id == owner.id))
            if other is not None:
                raise GoogleError("already_linked")
            db.add(ExternalIdentity(provider=PROVIDER, subject=sub, user_id=owner.id, created_at=now))
            record(db, actor_id=owner.id, action="google_linked", object_type="user", object_id=owner.id, now=now)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                raise GoogleError("identity_in_use") from None
        return Outcome(purpose="link", user=owner)

    if linked is None:
        # Not linked. Nothing is linked by email. An existing account is never registered again and never linked
        # here: its owner links Google from the profile after signing in with the password.
        existing = db.scalar(select(User).where(User.email == email))
        if existing is not None:
            if existing.status == "inactive":
                raise GoogleError("account_inactive")
            if existing.status != "active" or existing.password_hash is None:
                raise GoogleError("existing_account")
            # An active password account with this address: offer the switch to Google-only sign-in. Nothing is
            # changed until the person confirms. An account that already has a Google identity cannot get a second one.
            if db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.user_id == existing.id)) is not None:
                raise GoogleError("already_linked")
            token = _issue_switch_offer(db, existing.id, sub, now)
            return Outcome(purpose="switch_offer", user=None, offer_token=token)
        name = (claims.get("name") or "").strip() or email.split("@")[0]
        token = _issue_draft(db, sub, email, name[:120], now)
        return Outcome(purpose="signup", user=None, draft_token=token)
    user = db.get(User, linked.user_id)
    if user is None or user.status == "inactive":
        raise GoogleError("account_inactive")
    return Outcome(purpose="login", user=user, remember=st.remember)


def _issue_draft(db: Session, sub: str, email: str, full_name: str, now: datetime) -> str:
    """Creates or replaces the single sign-up draft for this Google identity and returns its new cookie value.
    One atomic statement: two concurrent callbacks for the same identity cannot create two drafts. The conflict
    branch rotates the token, so the cookie from an earlier attempt stops working at once."""
    token = secrets.token_urlsafe(32)
    fields = {
        "email": email,
        "full_name": full_name,
        "token_hash": _hash(token),
        "created_at": now,
        "expires_at": now + timedelta(minutes=get_settings().sso_draft_minutes),
    }
    stmt = pg_insert(SsoSignup).values(provider=PROVIDER, subject=sub, **fields)
    stmt = stmt.on_conflict_do_update(index_elements=["provider", "subject"], set_=fields)
    db.execute(stmt)
    db.commit()
    return token


def _issue_switch_offer(db: Session, user_id, sub: str, now: datetime) -> str:
    token = secrets.token_urlsafe(32)
    db.add(GoogleSwitchOffer(provider=PROVIDER, subject=sub, user_id=user_id, token_hash=_hash(token), created_at=now,
                             expires_at=now + timedelta(minutes=get_settings().switch_offer_minutes)))
    db.commit()
    return token


def open_offer(db: Session, token: str, now: datetime) -> GoogleSwitchOffer | None:
    """The offer named by the cookie, if it is still open (not used, not expired) and its account can still switch."""
    offer = db.scalar(select(GoogleSwitchOffer).where(GoogleSwitchOffer.token_hash == _hash(token),
                                                      GoogleSwitchOffer.used_at.is_(None),
                                                      GoogleSwitchOffer.expires_at > now))
    if offer is None:
        return None
    user = db.get(User, offer.user_id)
    if user is None or user.status != "active" or user.password_hash is None:
        return None
    return offer


def confirm_switch(db: Session, token: str, now: datetime) -> User:
    """Turns the offered account into a Google-only account, in one transaction. Single use: the offer is marked
    used by a conditional UPDATE, so two confirmations cannot both succeed. Any failure rolls everything back."""
    row = db.execute(
        update(GoogleSwitchOffer)
        .where(GoogleSwitchOffer.token_hash == _hash(token), GoogleSwitchOffer.used_at.is_(None),
               GoogleSwitchOffer.expires_at > now)
        .values(used_at=now)
        .returning(GoogleSwitchOffer.user_id, GoogleSwitchOffer.provider, GoogleSwitchOffer.subject)
    ).first()
    if row is None:
        db.rollback()
        raise GoogleError("offer_invalid")
    user = db.get(User, row.user_id)
    if user is None or user.status != "active" or user.password_hash is None:
        db.rollback()
        raise GoogleError("offer_invalid")
    if db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.provider == row.provider,
                                                   ExternalIdentity.subject == row.subject)) is not None:
        db.rollback()
        raise GoogleError("identity_in_use")
    if db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.user_id == user.id)) is not None:
        db.rollback()
        raise GoogleError("already_linked")
    db.add(ExternalIdentity(provider=row.provider, subject=row.subject, user_id=user.id, created_at=now))
    user.password_hash = None
    user.password_disabled_at = now
    # Every session and every outstanding reset link of the account stops working; the person signs in again with Google.
    db.execute(update(AuthSession).where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
               .values(revoked_at=now))
    db.execute(update(PasswordReset).where(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None))
               .values(used_at=now))
    record(db, actor_id=user.id, action="password_switched_to_google", object_type="user", object_id=user.id, now=now)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise GoogleError("identity_in_use") from None
    return user


def decline_offer(db: Session, token: str) -> None:
    db.execute(delete(GoogleSwitchOffer).where(GoogleSwitchOffer.token_hash == _hash(token)))
    db.commit()


def purge_expired_drafts(db: Session, now: datetime) -> int:
    """Removes drafts whose time has run out. Called by the worker. Returns how many were removed."""
    result = db.execute(delete(SsoSignup).where(SsoSignup.expires_at <= now))
    db.commit()
    return result.rowcount or 0
