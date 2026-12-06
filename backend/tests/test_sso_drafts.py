"""Google registration drafts: lifecycle, expiry, replay, retry, cleanup, migration safety.

Runs against the real test database. The helpers and Google fakes come from test_password_reset_google, so both files
exercise the same sign-in path."""
import os
from datetime import timedelta

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.accounts import google
from app.accounts.models import ExternalIdentity, SsoSignup, User
from app.core.config import get_settings
from tests.conftest import Client, at
from tests.test_password_reset_google import (  # noqa: F401  (fixtures and helpers shared with the Google tests)
    _start_sso,
    capture,
    claims,
    fixed_states,
    google_on,
)

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PHONE = "050-7654321"


def _draft_row(db, sub):
    return db.scalar(select(SsoSignup).where(SsoSignup.subject == sub))


# ---------- one draft per Google identity, rotated on every new sign-in ----------

def test_a_new_sign_in_replaces_the_draft_and_its_cookie(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    first, _ = _start_sso(monkeypatch, "900", "repeat@x.test", "S-1", "N-1")
    old_cookie = first.http.cookies.get("mda_sso_signup")
    assert old_cookie
    second, _ = _start_sso(monkeypatch, "900", "repeat@x.test", "S-2", "N-2")  # same Google account, fresh sign-in

    rows = db.scalars(select(SsoSignup).where(SsoSignup.subject == "900")).all()
    assert len(rows) == 1  # at most one draft per identity, never a second row
    # The earlier cookie no longer works; the new one does.
    stale = Client()
    stale.http.cookies.set("mda_sso_signup", old_cookie)
    assert stale.get("/api/auth/sso/signup").status_code == 404
    assert stale.post("/api/auth/sso/signup", {"requested_weekday": 1, "phone": PHONE}).status_code == 400
    assert second.get("/api/auth/sso/signup").json()["email"] == "repeat@x.test"


def test_the_draft_row_stores_only_a_hash_of_the_cookie(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "901", "hash.only@x.test", "S-h", "N-h")
    cookie = c.http.cookies.get("mda_sso_signup")
    row = _draft_row(db, "901")
    assert cookie not in (row.token_hash,) and row.token_hash != cookie
    assert len(row.token_hash) == 64


def test_the_database_refuses_a_second_draft_for_the_same_identity(world, clock, db):
    clock.set(at("2026-10-12", "21:00"))
    now = clock.now()
    db.add(SsoSignup(provider="google", subject="902", email="a@x.test", full_name="A", token_hash="a" * 64,
                     created_at=now, expires_at=now + timedelta(minutes=15)))
    db.commit()
    db.add(SsoSignup(provider="google", subject="902", email="a@x.test", full_name="A", token_hash="b" * 64,
                     created_at=now, expires_at=now + timedelta(minutes=15)))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_concurrent_drafts_for_one_identity_collapse_into_one_row(world, clock, db):
    # The draft is written with a single INSERT .. ON CONFLICT statement. Two callbacks racing on the same identity
    # therefore cannot both insert: the second one updates the first row. Simulated here by two back-to-back writes.
    clock.set(at("2026-10-12", "21:00"))
    t1 = google._issue_draft(db, "903", "race@x.test", "Race", clock.now())
    t2 = google._issue_draft(db, "903", "race@x.test", "Race", clock.now())
    assert t1 != t2
    assert len(db.scalars(select(SsoSignup).where(SsoSignup.subject == "903")).all()) == 1


# ---------- expiry and cleanup ----------

def test_an_expired_draft_cannot_be_used_and_is_purged(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "904", "late.person@x.test", "S-x", "N-x")
    assert get_settings().sso_draft_minutes == 15
    clock.set(at("2026-10-12", "21:00") + timedelta(minutes=16))
    assert c.get("/api/auth/sso/signup").status_code == 404
    assert c.post("/api/auth/sso/signup", {"requested_weekday": 1, "phone": PHONE}).status_code == 400
    assert db.scalar(select(User.id).where(User.email == "late.person@x.test")) is None  # no account from an expired draft
    assert google.purge_expired_drafts(db, clock.now()) == 1
    assert _draft_row(db, "904") is None


def test_a_live_draft_is_not_purged(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    _start_sso(monkeypatch, "905", "still.here@x.test", "S-l", "N-l")
    assert google.purge_expired_drafts(db, clock.now()) == 0
    assert _draft_row(db, "905") is not None


def test_a_later_sign_in_revives_an_expired_draft_safely(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    _start_sso(monkeypatch, "906", "again.person@x.test", "S-a", "N-a")
    clock.set(at("2026-10-12", "21:00") + timedelta(hours=1))
    c, _ = _start_sso(monkeypatch, "906", "again.person@x.test", "S-b", "N-b")
    assert c.get("/api/auth/sso/signup").status_code == 200
    assert len(db.scalars(select(SsoSignup).where(SsoSignup.subject == "906")).all()) == 1


# ---------- completion: atomic, single use, no personal data kept ----------

def test_completing_the_registration_removes_the_draft(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "907", "done.person@x.test", "S-d", "N-d")
    assert c.post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code == 201
    assert _draft_row(db, "907") is None  # the email and name are not kept once the account exists
    user = db.scalar(select(User).where(User.email == "done.person@x.test"))
    assert user.status == "pending" and user.phone == PHONE


def test_a_completed_registration_cannot_be_replayed(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "908", "replay.person@x.test", "S-r", "N-r")
    cookie = c.http.cookies.get("mda_sso_signup")
    assert c.post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code == 201
    replay = Client()
    replay.http.cookies.set("mda_sso_signup", cookie)
    assert replay.post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code == 400
    assert len(db.scalars(select(User).where(User.email == "replay.person@x.test")).all()) == 1


def test_a_validation_error_keeps_the_draft_so_the_person_can_retry(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "909", "retry.person@x.test", "S-t", "N-t")
    assert c.post("/api/auth/sso/signup", {"requested_weekday": 2}).status_code == 422  # no phone
    assert c.post("/api/auth/sso/signup", {"requested_weekday": 9, "phone": PHONE}).status_code == 422  # bad weekday
    assert _draft_row(db, "909") is not None
    assert c.post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code == 201


def test_a_conflict_rolls_back_completely(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "910", "rollback.person@x.test", "S-k", "N-k")
    db.add(User(email="rollback.person@x.test", full_name="Other", password_hash=None, status="pending",
                created_at=clock.now()))
    db.commit()
    assert c.post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code == 409
    assert db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.subject == "910")) is None
    assert _draft_row(db, "910") is not None  # the draft was not consumed by the failed attempt


# ---------- linking: one Google identity per account, race-safe ----------

def test_an_account_with_a_google_identity_cannot_take_a_second_one(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    user = db.scalar(select(User).where(User.email == "thu.youth@x.test"))
    db.add(ExternalIdentity(provider="google", subject="s-first", user_id=user.id, created_at=clock.now()))
    db.commit()
    me = Client("thu.youth@x.test")
    fixed_states(monkeypatch, ["S-2nd", "N-2nd"])
    me.post("/api/auth/google/link/start", {"password": "test-password-123"})
    monkeypatch.setattr(google, "exchange_code", lambda code: "raw")
    monkeypatch.setattr(google, "verify_id_token", lambda raw: claims("s-second", "thu.youth@x.test", "N-2nd"))
    assert "reason=already_linked" in Client().get(
        "/api/auth/google/callback?code=l2&state=S-2nd", follow_redirects=False).headers["location"]
    assert db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.subject == "s-second")) is None


# ---------- migration 0003: the downgrade refuses while Google-only accounts exist ----------

def test_the_downgrade_refuses_while_google_only_accounts_exist(world, clock, google_on, monkeypatch, db, engine):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "911", "only.google@x.test", "S-g", "N-g")
    assert c.post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code == 201
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "migrations"))
    # End the test session's open transaction first: downgrading to 0002 also runs the later migrations' downgrades
    # (0010 alters activity_days), which would otherwise wait forever on that session's read lock.
    db.commit()
    # The refusal must roll back the whole attempt, including the later migrations' downgrades that ran before it.
    with pytest.raises(RuntimeError, match="Downgrade refused"):
        with engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.downgrade(cfg, "0002")
    # Nothing changed: the table, the Google-only account and its identity are all still there, at the same head.
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == ScriptDirectory.from_config(cfg).get_current_head()
        assert conn.execute(text("SELECT to_regclass('public.sso_signups') IS NOT NULL")).scalar()
        assert conn.execute(text("SELECT count(*) FROM users WHERE password_hash IS NULL")).scalar() >= 1
        assert conn.execute(text("SELECT count(*) FROM external_identities WHERE subject = '911'")).scalar() == 1


# ---------- corrective migration 0004: upgrade from the merged 0003 keeps live drafts and removes consumed ones ----------

def test_corrective_0004_upgrades_a_database_that_applied_the_merged_0003(world, engine, db):
    """A database that ran the merged 0003 (with used_at and no identity constraint) must upgrade cleanly. Consumed
    drafts are removed, duplicates keep only the newest draft, and the new constraint is then enforced."""
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "migrations"))
    db.commit()  # see above: the later migrations' downgrades need locks the test session would otherwise hold
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0003")
        conn.execute(text("DELETE FROM sso_signups"))
        conn.execute(text("""
            INSERT INTO sso_signups (id, provider, subject, email, full_name, token_hash, created_at, expires_at, used_at)
            VALUES
              (gen_random_uuid(), 'google', 'old-1', 'a@x.test', 'A', repeat('1', 64),
               now() - interval '20 min', now() - interval '5 min', NULL),
              (gen_random_uuid(), 'google', 'old-1', 'a@x.test', 'A', repeat('2', 64),
               now() - interval '2 min', now() + interval '10 min', NULL),
              (gen_random_uuid(), 'google', 'done', 'b@x.test', 'B', repeat('3', 64),
               now() - interval '1 min', now() + interval '10 min', now())
        """))
        command.upgrade(cfg, "head")
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT subject, token_hash FROM sso_signups ORDER BY subject")).all()
        assert [r[0] for r in rows] == ["old-1"]           # the consumed draft is gone; one draft per identity remains
        assert rows[0][1] == "2" * 64                      # the newest one was kept
        assert conn.execute(text("""SELECT count(*) FROM pg_indexes
                                    WHERE indexname = 'ix_sso_signups_expires_at'""")).scalar() == 1
