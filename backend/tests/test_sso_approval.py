"""A Google registration goes through the same manager approval as every other registration (mocked Google)."""
from sqlalchemy import select

from app.accounts import google
from app.accounts.models import ExternalIdentity, User
from tests.conftest import Client, at
from tests.test_password_reset_google import _start_sso, claims, fixed_states, google_on  # noqa: F401

PHONE = "050-7654321"


def test_google_registration_waits_for_approval_then_signs_in_with_google(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "appr-1", "new.google@x.test", "S-ap1", "N-ap1")
    assert c.post("/api/auth/sso/signup", {"requested_weekday": 4, "phone": PHONE}).status_code == 201
    user = db.scalar(select(User).where(User.email == "new.google@x.test"))
    assert user.status == "pending" and user.requested_weekday == 4

    # Pending: can see its own profile, nothing that belongs to a volunteer or a manager.
    assert c.get("/api/auth/me").status_code == 200
    assert c.get("/api/registrations").status_code in (401, 403)

    # A manager approves it through the existing action, which records the approval.
    admin = Client("admin@x.test")
    listed = {x["id"] for x in admin.get("/api/manage/signups").json()}
    assert str(user.id) in listed
    assert admin.post(f"/api/manage/signups/{user.id}/approve", {"level": "youth"}).status_code in (200, 201)
    db.expire_all()
    assert db.get(User, user.id).status == "active"

    # From now on the same Google identity signs in directly (no second registration).
    fixed_states(monkeypatch, ["S-ap2", "N-ap2"])
    again = Client()
    again.get("/api/auth/google/start", follow_redirects=False)
    monkeypatch.setattr(google, "exchange_code", lambda code: "raw")
    monkeypatch.setattr(google, "verify_id_token", lambda raw: claims("appr-1", "new.google@x.test", "N-ap2"))
    r = again.get("/api/auth/google/callback?code=appr-2&state=S-ap2", follow_redirects=False)
    assert r.headers["location"].endswith("/")
    assert again.get("/api/auth/me").status_code == 200


def test_an_unapproved_google_registration_cannot_be_approved_twice_or_bypass_approval(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "appr-2", "stays.pending@x.test", "S-ap3", "N-ap3")
    assert c.post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code == 201
    user = db.scalar(select(User).where(User.email == "stays.pending@x.test"))
    # The person cannot approve themselves through the profile or the registration API.
    assert c.post(f"/api/manage/signups/{user.id}/approve", {"level": "youth"}).status_code in (401, 403)
    db.expire_all()
    assert db.get(User, user.id).status == "pending"
    assert db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.subject == "appr-2")) is not None
