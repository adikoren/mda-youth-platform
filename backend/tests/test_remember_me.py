"""Remember Me: session lifetime, cookie policy, logout, session fixation, Google carry-through, migration round trip.

Real database; the clock is fixed and moved explicitly, so the lifetimes are checked exactly."""
import os
from datetime import timedelta

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text

from app.accounts import google
from app.accounts.models import AuthSession, ExternalIdentity, User
from app.core.config import get_settings
from tests.conftest import PASSWORD, Client, at
from tests.test_password_reset_google import claims, fixed_states, google_on  # noqa: F401  (fixtures and fakes)

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COOKIE = "mda_session"
THU = "thu.youth@x.test"


def sign_in(email=THU, remember=None):
    body = {"email": email, "password": PASSWORD}
    if remember is not None:
        body["remember"] = remember
    c = Client()
    r = c.post("/api/auth/login", body)
    assert r.status_code == 200, r.text
    return c, r


def session_of(db):
    return db.scalars(select(AuthSession).order_by(AuthSession.created_at.desc())).first()


def with_cookie(value):
    c = Client()
    c.http.cookies.set(COOKIE, value)
    return c


# ---------- the cookie and the server-side lifetime ----------

def test_remember_me_is_the_default_and_the_cookie_lasts_30_days(world, clock, db):
    clock.set(at("2026-10-12", "21:00"))
    _, r = sign_in()
    assert "Max-Age=2592000" in r.headers["set-cookie"]  # 30 days
    row = session_of(db)
    assert row.remember is True and row.expires_at == clock.now() + timedelta(days=30)


def test_without_remember_me_the_cookie_is_a_browser_session_cookie_and_the_server_ends_it_after_12_hours(world, clock, db):
    clock.set(at("2026-10-12", "21:00"))
    _, r = sign_in(remember=False)
    assert "Max-Age" not in r.headers["set-cookie"]  # gone when the browser session ends
    row = session_of(db)
    assert row.remember is False and row.expires_at == clock.now() + timedelta(hours=12)


def test_a_short_session_is_refused_after_12_hours_even_when_in_use(world, clock):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = sign_in(remember=False)
    clock.set(at("2026-10-12", "21:00") + timedelta(hours=11))
    assert c.get("/api/auth/me").status_code == 200
    clock.set(at("2026-10-12", "21:00") + timedelta(hours=13))
    assert c.get("/api/auth/me").status_code == 401


def test_a_remember_me_session_survives_a_long_gap_but_has_an_absolute_end_at_30_days(world, clock):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = sign_in()
    clock.set(at("2026-10-12", "21:00") + timedelta(days=20))
    assert c.get("/api/auth/me").status_code == 200  # still inside the 30 days
    clock.set(at("2026-10-12", "21:00") + timedelta(days=31))  # the idle timeout is not what ends it
    assert c.get("/api/auth/me").status_code == 401


def test_a_short_session_is_not_extended_by_use_beyond_12_hours(world, clock):
    # Activity refreshes the idle timer, but the absolute end set at sign-in still applies.
    clock.set(at("2026-10-12", "21:00"))
    c, _ = sign_in(remember=False)
    for hour in range(1, 12):
        clock.set(at("2026-10-12", "21:00") + timedelta(hours=hour))
        assert c.get("/api/auth/me").status_code == 200
    clock.set(at("2026-10-12", "21:00") + timedelta(hours=12, minutes=1))
    assert c.get("/api/auth/me").status_code == 401


# ---------- logout, fixation, blocked accounts ----------

def test_logout_ends_the_session_on_the_server(world, clock):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = sign_in()
    token = c.http.cookies.get(COOKIE)
    assert c.post("/api/auth/logout", {}).status_code == 200
    assert with_cookie(token).get("/api/auth/me").status_code == 401  # the old cookie value no longer works


def test_signing_in_again_ends_the_session_the_browser_already_had(world, clock):
    # Session fixation: a session id held before login must not survive the login.
    clock.set(at("2026-10-12", "21:00"))
    c, _ = sign_in()
    before = c.http.cookies.get(COOKIE)
    assert c.post("/api/auth/login", {"email": THU, "password": PASSWORD}).status_code == 200
    assert with_cookie(before).get("/api/auth/me").status_code == 401
    assert c.get("/api/auth/me").status_code == 200  # the new session works


def test_a_blocked_account_loses_its_sessions(world, clock, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = sign_in()
    user = db.scalar(select(User).where(User.email == THU))
    user.status = "inactive"
    db.commit()
    assert c.get("/api/auth/me").status_code == 401


# ---------- Google: the Remember Me choice made before the Google step is applied ----------

def _google_sign_in(monkeypatch, db, clock, remember_param, sub, state):
    user = db.scalar(select(User).where(User.email == THU))
    db.add(ExternalIdentity(provider="google", subject=sub, user_id=user.id, created_at=clock.now()))
    db.commit()
    c = Client()
    fixed_states(monkeypatch, [state, "N-" + state])
    c.get(f"/api/auth/google/start?remember={remember_param}", follow_redirects=False)
    monkeypatch.setattr(google, "exchange_code", lambda code: "raw")
    monkeypatch.setattr(google, "verify_id_token", lambda raw: claims(sub, THU, "N-" + state))
    r = c.get(f"/api/auth/google/callback?code=c-{sub}&state={state}", follow_redirects=False)
    assert r.headers["location"].endswith("/"), r.headers["location"]
    return r


def test_google_sign_in_without_remember_me_gives_a_short_session(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    r = _google_sign_in(monkeypatch, db, clock, "0", "g-short", "S-short")
    assert "Max-Age" not in r.headers["set-cookie"]
    row = session_of(db)
    assert row.remember is False and row.expires_at == clock.now() + timedelta(hours=12)


def test_google_sign_in_with_remember_me_gives_a_30_day_session(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    r = _google_sign_in(monkeypatch, db, clock, "1", "g-long", "S-long")
    assert "Max-Age=2592000" in r.headers["set-cookie"]
    row = session_of(db)
    assert row.remember is True and row.expires_at == clock.now() + timedelta(days=30)


# ---------- migration 0004: upgrade and downgrade keep every account and session ----------

def test_existing_sessions_keep_their_original_policy_through_the_upgrade(world, clock, db, engine):
    """Sessions that exist before 0004 are not converted, extended or invalidated: they keep 30 days of inactivity
    and no absolute end. Also checks the round trip of the migration (downgrade then upgrade)."""
    from app.accounts.models import AuthSession
    from app.accounts.security import new_token, token_hash
    clock.set(at("2026-10-12", "21:00"))
    user = db.scalar(select(User).where(User.email == THU))
    token = new_token()
    now = clock.now()
    db.add(AuthSession(token_hash=token_hash(token), user_id=user.id, created_at=now, last_activity_at=now))
    db.commit()
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "migrations"))
    users_before = db.query(User).count()
    db.commit()  # end the read transaction before the migration alters tables
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0003")
        command.upgrade(cfg, "head")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users")).scalar() == users_before
        row = conn.execute(text("SELECT remember, expires_at FROM sessions LIMIT 1")).first()
        assert row[0] is False and row[1] is None  # original policy, nothing backfilled
    # Still live after 29 days of use, and live 29 days later as well: the original 30-day idle rule, not a 30-day cap.
    c = with_cookie(token)
    clock.set(now + timedelta(days=29))
    assert c.get("/api/auth/me").status_code == 200
    clock.set(now + timedelta(days=58))
    assert c.get("/api/auth/me").status_code == 200
    clock.set(now + timedelta(days=89, minutes=1))
    assert c.get("/api/auth/me").status_code == 401  # idle for 30 days
