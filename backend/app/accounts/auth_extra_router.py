"""Routes for password reset and Google sign-in. They reuse the existing session and CSRF protections."""
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.access.dependencies import get_active_actor, now_dep
from app.accounts import google, reset
from app.accounts.models import ExternalIdentity, SsoSignup, User
from app.accounts.router import EMAIL_PATTERN, _issue_session, rate_limiter
from app.accounts.security import MIN_PASSWORD_LENGTH, hash_password, normalize_email, token_hash, verify_password
from app.audit.service import record
from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import AppError, conflict, not_found

router = APIRouter(prefix="/api/auth", tags=["auth"])

RESET_MESSAGES = {
    "used": "הקישור כבר נוצל. אפשר לבקש קישור חדש.",
    "expired": "הקישור פג תוקף. אפשר לבקש קישור חדש.",
    "invalid": "הקישור אינו תקין. אפשר לבקש קישור חדש.",
}


class ForgotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=320, pattern=EMAIL_PATTERN)


class ResetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=200)


class PasswordIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(max_length=200)


@router.get("/capabilities")
def capabilities():
    """Which sign-in options are configured. Shows nothing secret."""
    return {"google": google.enabled()}


@router.post("/password/forgot")
def forgot_password(body: ForgotIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db),
                    now: datetime = Depends(now_dep)):
    ip = request.client.host if request.client else "?"
    pending = reset.request_reset(db, body.email, ip, now)
    if pending is not None:
        # The email is sent after the answer, so a registered address does not answer more slowly than an unknown one.
        background.add_task(reset.deliver, pending)
    # The same answer whatever happened: unknown address, pending or blocked account, limit reached, or no mail.
    return {"message": reset.NEUTRAL_MESSAGE}


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=20, max_length=200)


@router.post("/password/token-status")
def reset_token_status(body: TokenIn, db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    # POST: the token stays out of the URL, so browser history and Referer headers never carry it.
    return {"status": reset.token_status(db, body.token, now)}


@router.post("/password/reset")
def reset_password(body: ResetIn, db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    result = reset.reset_password(db, body.token, body.password, now)
    if result != "ok":
        raise AppError(400, f"reset_{result}", RESET_MESSAGES[result])
    # No automatic sign-in: the person signs in again with the new password.
    return {"status": "ok"}


@router.get("/google/start")
def google_start(remember: bool = True, db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    if not google.enabled():
        raise not_found()
    try:
        url = google.start(db, now, "login", remember=remember)
    except google.GoogleError:
        raise not_found() from None
    return RedirectResponse(url, status_code=302)


@router.post("/google/link/start")
def google_link_start(body: PasswordIn, request: Request, actor: Actor = Depends(get_active_actor),
                      db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    """Linking Google to an existing account requires the password again (re-authentication)."""
    if not google.enabled():
        raise not_found()
    user = db.get(User, actor.user_id)
    ip = request.client.host if request.client else "?"
    if rate_limiter.blocked(user.email, ip):
        raise AppError(429, "too_many_attempts", "יותר מדי ניסיונות. נסו שוב בעוד כמה דקות")
    if not verify_password(user.password_hash, body.password):
        rate_limiter.fail(user.email, ip)
        raise AppError(401, "bad_credentials", "הסיסמה שגויה")
    rate_limiter.reset(user.email, ip)
    try:
        url = google.start(db, now, "link", user_id=user.id)
    except google.GoogleError:
        raise not_found() from None
    return {"url": url}


@router.get("/google/callback")
def google_callback(code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db),
                    now: datetime = Depends(now_dep)):
    if not google.enabled():
        raise not_found()
    base = get_settings().public_base_url.rstrip("/")

    def back_with(reason: str) -> RedirectResponse:
        return RedirectResponse(f"{base}/login?google=error&reason={reason}", status_code=302)

    if error or not code or not state:
        return back_with("cancelled")
    try:
        outcome = google.complete(db, code, state, now)
    except google.GoogleError as exc:
        return back_with(exc.reason)
    if outcome.purpose == "link":
        return RedirectResponse(f"{base}/profile?google=linked", status_code=302)
    if outcome.purpose == "signup":
        # New Google identity: the person chooses a weekday on the next page. The cookie is single use and short-lived.
        response = RedirectResponse(f"{base}/signup/google", status_code=302)
        response.set_cookie(SSO_COOKIE, outcome.draft_token, max_age=SSO_MINUTES * 60, httponly=True,
                            secure=get_settings().cookie_secure, samesite="lax", path="/")
        return response
    response = RedirectResponse(f"{base}/", status_code=302)
    _issue_session(db, response, outcome.user, now, remember=outcome.remember)
    record(db, actor_id=outcome.user.id, action="login_google", object_type="user", object_id=outcome.user.id, now=now)
    db.commit()
    return response


# ---- SSO registration (Google): a new identity chooses a weekday, then waits for a manager's approval ----

SSO_COOKIE = "mda_sso_signup"
SSO_MINUTES = 30


class SsoSignupIn(BaseModel):
    # extra="forbid": no role, level or status can be sent. The weekday is a preference; a manager confirms it.
    model_config = ConfigDict(extra="forbid")
    requested_weekday: int = Field(ge=0, le=6)
    phone: str = Field(min_length=7, max_length=32, pattern=r"^[0-9+\-\s()]{7,32}$")  # required


def _draft(db: Session, request: Request, now: datetime) -> SsoSignup | None:
    token = request.cookies.get(SSO_COOKIE)
    if not token:
        return None
    return db.scalar(select(SsoSignup).where(SsoSignup.token_hash == token_hash(token), SsoSignup.used_at.is_(None),
                                             SsoSignup.expires_at > now))


@router.get("/sso/signup")
def sso_signup_details(request: Request, db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    draft = _draft(db, request, now)
    if draft is None:
        raise not_found("sso_signup_missing", "פג תוקף ההרשמה. נסו להתחבר שוב עם Google.")
    return {"email": draft.email, "full_name": draft.full_name}


@router.post("/sso/signup", status_code=201)
def sso_signup(body: SsoSignupIn, request: Request, db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    draft = _draft(db, request, now)
    if draft is None:
        raise AppError(400, "sso_signup_missing", "פג תוקף ההרשמה. נסו להתחבר שוב עם Google.")
    draft.used_at = now  # single use, whatever the outcome below
    response = JSONResponse({"status": "pending"}, status_code=201)
    response.delete_cookie(SSO_COOKIE, path="/")
    # The same answer whether or not an account with this address already exists, so no account is revealed.
    if db.scalar(select(User.id).where(User.email == draft.email)) is not None:
        db.commit()
        return response
    user = User(email=draft.email, full_name=draft.full_name, phone=body.phone.strip(),
                password_hash=None, status="pending", requested_weekday=body.requested_weekday, created_at=now)
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise conflict("sso_signup_conflict", "לא ניתן להשלים את ההרשמה. נסו להתחבר שוב.")
    db.add(ExternalIdentity(provider=draft.provider, subject=draft.subject, user_id=user.id, created_at=now))
    record(db, actor_id=user.id, action="sso_signup", object_type="user", object_id=user.id, now=now)
    _issue_session(db, response, user, now)
    db.commit()
    return response
