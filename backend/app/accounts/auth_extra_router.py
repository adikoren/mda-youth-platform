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
    if outcome.purpose == "switch_offer":
        # An existing password account has this verified Google email. The person chooses on the next page; nothing
        # changes and nobody is signed in until they confirm.
        response = RedirectResponse(f"{base}/switch-google", status_code=302)
        response.set_cookie(SWITCH_COOKIE, outcome.offer_token, max_age=get_settings().switch_offer_minutes * 60,
                            httponly=True, secure=get_settings().cookie_secure, samesite="lax", path="/")
        return response
    if outcome.purpose == "signup":
        # New Google identity: the person chooses a weekday on the next page. The cookie is short-lived; the draft
        # behind it is single use and is replaced on every new sign-in.
        response = RedirectResponse(f"{base}/signup/google", status_code=302)
        response.set_cookie(SSO_COOKIE, outcome.draft_token, max_age=get_settings().sso_draft_minutes * 60, httponly=True,
                            secure=get_settings().cookie_secure, samesite="lax", path="/")
        return response
    response = RedirectResponse(f"{base}/", status_code=302)
    _issue_session(db, response, outcome.user, now, remember=outcome.remember)
    record(db, actor_id=outcome.user.id, action="login_google", object_type="user", object_id=outcome.user.id, now=now)
    db.commit()
    return response


# ---- Switch an existing password account to Google-only sign-in (offered during a Google sign-in) ----

SWITCH_COOKIE = "mda_switch_offer"
SWITCH_INVALID = ("offer_invalid", "ההצעה פגה או כבר נוצלה. התחברו שוב עם Google.")


def _offer_for_request(db: Session, request: Request, now: datetime):
    token = request.cookies.get(SWITCH_COOKIE)
    if not token:
        return None, None
    return token, google.open_offer(db, token, now)


@router.get("/google/switch")
def google_switch_details(request: Request, db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    """The account the open offer is for (only the address that Google just verified)."""
    _, offer = _offer_for_request(db, request, now)
    if offer is None:
        raise not_found("offer_not_found", SWITCH_INVALID[1])
    user = db.get(User, offer.user_id)
    return {"email": user.email, "full_name": user.full_name}


@router.post("/google/switch/confirm")
def google_switch_confirm(request: Request, db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    """Yes: the account moves to Google-only sign-in and the person is signed in. No password is asked for: the
    Google sign-in that created the offer is the proof."""
    token = request.cookies.get(SWITCH_COOKIE)
    if not token:
        raise AppError(400, *SWITCH_INVALID)
    try:
        user = google.confirm_switch(db, token, now)
    except google.GoogleError as exc:
        if exc.reason == "identity_in_use":
            raise conflict("identity_in_use", "חשבון Google זה כבר משויך לחשבון אחר.") from None
        if exc.reason == "already_linked":
            raise conflict("already_linked", "לחשבון הזה כבר מקושר חשבון Google אחר.") from None
        raise AppError(400, *SWITCH_INVALID) from None
    response = JSONResponse({"status": user.status})
    response.delete_cookie(SWITCH_COOKIE, path="/")
    _issue_session(db, response, user, now)
    record(db, actor_id=user.id, action="login_google", object_type="user", object_id=user.id, now=now)
    db.commit()
    return response


@router.post("/google/switch/decline")
def google_switch_decline(request: Request, db: Session = Depends(get_db)):
    token = request.cookies.get(SWITCH_COOKIE)
    if token:
        google.decline_offer(db, token)
    response = JSONResponse({"ok": True})
    response.delete_cookie(SWITCH_COOKIE, path="/")
    return response


# ---- SSO registration (Google): a new identity chooses a weekday, then waits for a manager's approval ----

SSO_COOKIE = "mda_sso_signup"
ACCOUNT_EXISTS = ("account_exists", "כבר יש חשבון עם כתובת המייל הזו. התחברו עם מייל וסיסמה, ואז קשרו את Google מהפרופיל.")


class SsoSignupIn(BaseModel):
    # extra="forbid": no role, level or status can be sent. The weekday is a preference; a manager confirms it.
    model_config = ConfigDict(extra="forbid")
    requested_weekday: int = Field(ge=0, le=6)
    phone: str = Field(min_length=7, max_length=32, pattern=r"^[0-9+\-\s()]{7,32}$")  # required


def _draft_for_request(db: Session, request: Request, now: datetime, lock: bool = False) -> SsoSignup | None:
    """The draft named by the cookie, if it is still valid. Only a SHA-256 hash of the cookie is compared.
    lock=True takes a row lock that lasts until the transaction ends, so two completions cannot both succeed."""
    token = request.cookies.get(SSO_COOKIE)
    if not token:
        return None
    stmt = select(SsoSignup).where(SsoSignup.token_hash == token_hash(token), SsoSignup.expires_at > now)
    if lock:
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


@router.get("/sso/signup")
def sso_signup_details(request: Request, db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    draft = _draft_for_request(db, request, now)
    if draft is None:
        raise not_found("sso_signup_missing", "פג תוקף ההרשמה. נסו להתחבר שוב עם Google.")
    return {"email": draft.email, "full_name": draft.full_name}


@router.post("/sso/signup", status_code=201)
def sso_signup(body: SsoSignupIn, request: Request, db: Session = Depends(get_db), now: datetime = Depends(now_dep)):
    """Completes the registration in ONE transaction: the account, the Google identity, the audit row and the
    draft's deletion commit together or not at all. A refusal leaves the draft in place, so the person can retry
    (validation errors, conflicts) without repeating Google sign-in. A completed draft is deleted, so it can't be replayed."""
    draft = _draft_for_request(db, request, now, lock=True)
    if draft is None:
        db.rollback()
        raise AppError(400, "sso_signup_missing", "פג תוקף ההרשמה. נסו להתחבר שוב עם Google.")
    if db.scalar(select(User.id).where(User.email == draft.email)) is not None:
        db.rollback()  # the draft stays: the person can sign in with the password and link Google instead
        raise conflict(ACCOUNT_EXISTS[0], ACCOUNT_EXISTS[1])
    user = User(email=draft.email, full_name=draft.full_name, phone=body.phone.strip(),
                password_hash=None, status="pending", requested_weekday=body.requested_weekday, created_at=now)
    db.add(user)
    try:
        db.flush()  # a concurrent account with this address is caught by the unique constraint
        db.add(ExternalIdentity(provider=draft.provider, subject=draft.subject, user_id=user.id, created_at=now))
        db.delete(draft)  # consumed: its personal details are not kept
        record(db, actor_id=user.id, action="sso_signup", object_type="user", object_id=user.id, now=now)
        response = JSONResponse({"status": "pending"}, status_code=201)
        response.delete_cookie(SSO_COOKIE, path="/")
        _issue_session(db, response, user, now)
        db.commit()
    except IntegrityError:
        db.rollback()  # nothing was created; the draft is still there
        raise conflict(ACCOUNT_EXISTS[0], ACCOUNT_EXISTS[1])
    return response
