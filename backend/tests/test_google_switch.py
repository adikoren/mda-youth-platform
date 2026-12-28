"""Switching an existing password account to Google-only sign-in (offered during a Google sign-in).

Google is mocked (see test_password_reset_google); the database is real. Concurrency uses real parallel requests."""
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import select

from app.accounts import google
from app.accounts.models import AuthSession, ExternalIdentity, GoogleSwitchOffer, PasswordReset, User
from app.accounts.security import reset_email_limiter, reset_ip_limiter
from app.core.config import get_settings
from tests.conftest import PASSWORD, Client, at
from tests.test_password_reset_google import capture, claims, fixed_states, google_on, sent, token_from  # noqa: F401

THU = "thu.youth@x.test"
OFFER = "mda_switch_offer"
COOKIE = "mda_session"
NEW_PASSWORD = "brand-new-pass-789"


def offer_for(monkeypatch, sub, email, state):
    """Runs the Google callback for a verified identity and returns (client holding the offer cookie, response)."""
    c = Client()
    fixed_states(monkeypatch, [state, "N-" + state])
    c.get("/api/auth/google/start", follow_redirects=False)
    monkeypatch.setattr(google, "exchange_code", lambda code: "raw")
    monkeypatch.setattr(google, "verify_id_token", lambda raw: claims(sub, email, "N-" + state))
    r = c.get(f"/api/auth/google/callback?code=c-{state}&state={state}", follow_redirects=False)
    return c, r


def password_login_ok(email=THU):
    return Client().post("/api/auth/login", {"email": email, "password": PASSWORD}).status_code == 200


def user_of(db, email=THU):
    db.expire_all()
    return db.scalar(select(User).where(User.email == email))


def with_cookie(name, value):
    c = Client()
    c.http.cookies.set(name, value)
    return c


# ---------- the offer ----------

def test_a_password_account_gets_the_offer_and_nothing_changes_yet(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, r = offer_for(monkeypatch, "sw-1", THU, "S-sw1")
    assert r.headers["location"].endswith("/switch-google")
    assert c.get("/api/auth/google/switch").json()["email"] == THU
    assert password_login_ok()                                            # the password still works
    assert user_of(db).password_hash is not None
    assert db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.subject == "sw-1")) is None


def test_the_offer_is_not_shown_to_someone_without_the_cookie(world, clock):
    clock.set(at("2026-10-12", "21:00"))
    assert Client().get("/api/auth/google/switch").status_code == 404


def test_an_inactive_account_is_refused_not_offered(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    user = user_of(db)
    user.status = "inactive"
    db.commit()
    _, r = offer_for(monkeypatch, "sw-2", THU, "S-sw2")
    assert "reason=account_inactive" in r.headers["location"]


def test_an_account_with_no_password_keeps_the_old_refusal(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    user = user_of(db)
    user.password_hash = None
    db.commit()
    _, r = offer_for(monkeypatch, "sw-3", THU, "S-sw3")
    assert "reason=existing_account" in r.headers["location"]


def test_an_account_that_already_has_another_google_identity_is_refused(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    db.add(ExternalIdentity(provider="google", subject="already-there", user_id=user_of(db).id, created_at=clock.now()))
    db.commit()
    _, r = offer_for(monkeypatch, "sw-4", THU, "S-sw4")
    assert "reason=already_linked" in r.headers["location"]


# ---------- yes ----------

def test_yes_turns_the_account_into_google_only_and_signs_the_person_in(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    old = Client()
    old.post("/api/auth/login", {"email": THU, "password": PASSWORD})   # a session that already exists
    old_token = old.http.cookies.get(COOKIE)
    c, _ = offer_for(monkeypatch, "sw-5", THU, "S-sw5")
    r = c.post("/api/auth/google/switch/confirm", {})
    assert r.status_code == 200 and r.json() == {"status": "active"}
    assert COOKIE in r.headers["set-cookie"]                              # a new session for this person
    assert c.get("/api/auth/me").status_code == 200
    user = user_of(db)
    assert user.password_hash is None and user.password_disabled_at is not None
    assert db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.subject == "sw-5")) is not None
    assert not password_login_ok()                                        # the password no longer works
    assert with_cookie(COOKIE, old_token).get("/api/auth/me").status_code == 401   # other sessions ended


def test_the_offer_cannot_be_used_twice(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = offer_for(monkeypatch, "sw-6", THU, "S-sw6")
    token = c.http.cookies.get(OFFER)
    assert c.post("/api/auth/google/switch/confirm", {}).status_code == 200
    assert with_cookie(OFFER, token).post("/api/auth/google/switch/confirm", {}).status_code == 400


def test_an_expired_offer_is_refused_and_changes_nothing(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = offer_for(monkeypatch, "sw-7", THU, "S-sw7")
    clock.set(at("2026-10-12", "21:00") + timedelta(minutes=get_settings().switch_offer_minutes + 1))
    assert c.post("/api/auth/google/switch/confirm", {}).status_code == 400
    assert password_login_ok()
    assert user_of(db).password_hash is not None


def test_a_google_identity_taken_after_the_offer_refuses_the_switch(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = offer_for(monkeypatch, "sw-8", THU, "S-sw8")
    other = User(email="other.holder@x.test", full_name="Other", password_hash=None, status="active", created_at=clock.now())
    db.add(other)
    db.commit()
    db.add(ExternalIdentity(provider="google", subject="sw-8", user_id=other.id, created_at=clock.now()))
    db.commit()
    r = c.post("/api/auth/google/switch/confirm", {})
    assert r.status_code == 409 and r.json()["code"] == "identity_in_use"
    assert password_login_ok()                                            # nothing changed
    assert user_of(db).password_hash is not None


def test_parallel_confirms_switch_the_account_once(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = offer_for(monkeypatch, "sw-9", THU, "S-sw9")
    token = c.http.cookies.get(OFFER)
    barrier = threading.Barrier(6)

    def confirm(_):
        barrier.wait()
        return with_cookie(OFFER, token).post("/api/auth/google/switch/confirm", {}).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(confirm, range(6)))
    assert statuses.count(200) == 1, statuses
    assert set(statuses) - {200} <= {400, 409}, statuses
    db.expire_all()
    assert db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.subject == "sw-9")) is not None


# ---------- no ----------

def test_no_keeps_the_password_and_discards_the_offer(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = offer_for(monkeypatch, "sw-10", THU, "S-sw10")
    token = c.http.cookies.get(OFFER)
    r = c.post("/api/auth/google/switch/decline", {})
    assert r.status_code == 200
    assert password_login_ok()
    assert db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.subject == "sw-10")) is None
    assert db.scalar(select(GoogleSwitchOffer.id).where(GoogleSwitchOffer.token_hash == google._hash(token))) is None


# ---------- after the switch: password reset ----------

def test_after_the_switch_the_person_cannot_reset_the_password_themselves(world, clock, google_on, monkeypatch, db, capture):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = offer_for(monkeypatch, "sw-11", THU, "S-sw11")
    c.post("/api/auth/google/switch/confirm", {})
    before = len(sent(capture))
    assert Client().post("/api/auth/password/forgot", {"email": THU}).status_code == 200
    assert len(sent(capture)) == before                                   # neutral answer, no link sent


def test_a_link_issued_before_the_switch_stops_working_at_the_switch(world, clock, google_on, monkeypatch, db, capture):
    clock.set(at("2026-10-12", "21:00"))
    reset_ip_limiter.clear()
    reset_email_limiter.clear()
    Client().post("/api/auth/password/forgot", {"email": THU})
    link_token = token_from(capture)
    c, _ = offer_for(monkeypatch, "sw-12", THU, "S-sw12")
    c.post("/api/auth/google/switch/confirm", {})
    r = Client().post("/api/auth/password/reset", {"token": link_token, "password": NEW_PASSWORD})
    assert r.status_code >= 400
    assert user_of(db).password_hash is None


# ---------- admin: the way back ----------

def test_an_admin_sends_a_reset_that_turns_the_password_back_on(world, clock, google_on, monkeypatch, db, capture):
    clock.set(at("2026-10-12", "21:00"))
    reset_ip_limiter.clear()
    reset_email_limiter.clear()
    c, _ = offer_for(monkeypatch, "sw-13", THU, "S-sw13")
    c.post("/api/auth/google/switch/confirm", {})
    admin = Client("admin@x.test")
    r = admin.post(f"/api/admin/users/{user_of(db).id}/password-reset", {})
    assert r.status_code == 202
    link_token = token_from(capture)
    assert Client().post("/api/auth/password/reset", {"token": link_token, "password": NEW_PASSWORD}).status_code == 200
    user = user_of(db)
    assert user.password_disabled_at is None
    assert Client().post("/api/auth/login", {"email": THU, "password": NEW_PASSWORD}).status_code == 200


def test_only_an_admin_can_send_that_reset(world, clock, db):
    clock.set(at("2026-10-12", "21:00"))
    r = Client("thu.mgr@x.test").post(f"/api/admin/users/{user_of(db).id}/password-reset", {})
    assert r.status_code in (403, 404)


def test_no_reset_for_an_account_that_is_not_active(world, clock, db):
    clock.set(at("2026-10-12", "21:00"))
    pending = db.scalar(select(User).where(User.email == "pending@x.test"))
    r = Client("admin@x.test").post(f"/api/admin/users/{pending.id}/password-reset", {})
    assert r.status_code == 409
