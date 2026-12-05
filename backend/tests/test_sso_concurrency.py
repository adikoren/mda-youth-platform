"""Concurrency for Google registration and linking, with real parallel requests on the isolated test PostgreSQL.

Each thread sends its own HTTP request (its own connection and transaction). A barrier releases them together, so the
races are real. The assertions check invariants (no duplicate accounts or identities, no reuse of a consumed draft),
not a particular winner: which request wins a race is up to PostgreSQL."""
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import select

from app.accounts import google
from app.accounts.models import ExternalIdentity, SsoSignup, User
from app.accounts.security import token_hash
from app.core.db import session_factory
from tests.conftest import Client, at
from tests.test_password_reset_google import _start_sso, claims, fixed_states, google_on  # noqa: F401

PHONE = "050-7654321"
WORKERS = 8


def run_together(n, call):
    """Runs call(i) in n threads that start at the same moment. Returns the results in order."""
    barrier = threading.Barrier(n)

    def go(i):
        barrier.wait()
        return call(i)

    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(go, range(n)))


def client_with(cookie):
    c = Client()
    c.http.cookies.set("mda_sso_signup", cookie)
    return c


def count_rows(model, **filters):
    db = session_factory()()
    try:
        return len(db.scalars(select(model).filter_by(**filters)).all())
    finally:
        db.close()


# ---------- the same draft, completed by many requests at once ----------

def test_parallel_completions_with_one_draft_create_exactly_one_account(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "c-1", "same.draft@x.test", "S-c1", "N-c1")
    cookie = c.http.cookies.get("mda_sso_signup")
    statuses = run_together(WORKERS, lambda i: client_with(cookie).post(
        "/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code)
    assert statuses.count(201) == 1, statuses            # exactly one completion
    assert set(statuses) - {201} <= {400}, statuses      # every other request sees the consumed draft
    assert count_rows(User, email="same.draft@x.test") == 1
    assert count_rows(ExternalIdentity, subject="c-1") == 1
    assert count_rows(SsoSignup, subject="c-1") == 0     # consumed: nothing left to replay


def test_a_consumed_draft_cannot_be_replayed_after_a_parallel_success(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "c-2", "no.replay@x.test", "S-c2", "N-c2")
    cookie = c.http.cookies.get("mda_sso_signup")
    run_together(4, lambda i: client_with(cookie).post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}))
    later = client_with(cookie)
    assert later.post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code == 400
    assert later.get("/api/auth/sso/signup").status_code == 404
    assert count_rows(User, email="no.replay@x.test") == 1


# ---------- draft creation and token rotation ----------

def test_parallel_draft_creation_for_one_identity_leaves_one_row_and_one_live_token(world, clock):
    clock.set(at("2026-10-12", "21:00"))

    def create(i):
        db = session_factory()()
        try:
            return google._issue_draft(db, "c-3", "rotate@x.test", "Rotate", clock.now())
        finally:
            db.close()

    tokens = run_together(WORKERS, create)
    assert count_rows(SsoSignup, subject="c-3") == 1     # never a second row for the identity
    live = [t for t in tokens if client_with(t).get("/api/auth/sso/signup").status_code == 200]
    assert len(live) == 1                                 # only the token that survived the last rotation works
    assert count_rows(SsoSignup, token_hash=token_hash(live[0])) == 1


def test_an_old_token_stops_working_as_soon_as_a_new_sign_in_rotates_it(world, clock, google_on, monkeypatch):
    clock.set(at("2026-10-12", "21:00"))
    first, _ = _start_sso(monkeypatch, "c-4", "rotate.once@x.test", "S-c4a", "N-c4a")
    old = first.http.cookies.get("mda_sso_signup")
    second, _ = _start_sso(monkeypatch, "c-4", "rotate.once@x.test", "S-c4b", "N-c4b")
    assert client_with(old).get("/api/auth/sso/signup").status_code == 404
    assert client_with(old).post("/api/auth/sso/signup", {"requested_weekday": 1, "phone": PHONE}).status_code == 400
    assert second.get("/api/auth/sso/signup").status_code == 200


# ---------- registration and linking at the same time ----------

def test_a_registration_and_a_link_for_the_same_google_identity_never_duplicate_it(world, clock, google_on, monkeypatch, db):
    """A new identity is registered while, at the same moment, another account is linked to that same Google identity.
    Whatever wins, the identity exists once and belongs to exactly one account."""
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "c-5", "race.link@x.test", "S-c5", "N-c5")
    cookie = c.http.cookies.get("mda_sso_signup")
    other = User(email="other.holder@x.test", full_name="Other", password_hash=None, status="active", created_at=clock.now())
    db.add(other)
    db.commit()
    other_id = other.id

    def link(i):
        db2 = session_factory()()
        try:
            db2.add(ExternalIdentity(provider="google", subject="c-5", user_id=other_id, created_at=clock.now()))
            db2.commit()
            return "linked"
        except Exception:  # noqa: BLE001  (IntegrityError: the identity already exists)
            db2.rollback()
            return "refused"
        finally:
            db2.close()

    def register(i):
        return client_with(cookie).post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code

    results = run_together(2, lambda i: link(i) if i == 0 else register(i))
    assert count_rows(ExternalIdentity, subject="c-5") == 1
    identity = session_factory()()
    try:
        owner = identity.scalar(select(ExternalIdentity.user_id).where(ExternalIdentity.subject == "c-5"))
    finally:
        identity.close()
    assert owner is not None
    assert sorted(map(str, results)) in (["201", "refused"], ["409", "linked"]), results
    created = count_rows(User, email="race.link@x.test")
    assert created in (0, 1)
    if created == 1:
        # The registration won: its account owns the identity, so the link must not have succeeded.
        new_user = session_factory()()
        try:
            new_id = new_user.scalar(select(User.id).where(User.email == "race.link@x.test"))
        finally:
            new_user.close()
        assert owner == new_id


# ---------- two identities, one address ----------

def test_parallel_registrations_for_two_identities_with_one_address_create_one_account(world, clock, google_on, monkeypatch):
    clock.set(at("2026-10-12", "21:00"))
    a, _ = _start_sso(monkeypatch, "c-6a", "twins@x.test", "S-c6a", "N-c6a")
    b, _ = _start_sso(monkeypatch, "c-6b", "twins@x.test", "S-c6b", "N-c6b")
    ca = a.http.cookies.get("mda_sso_signup")
    cb = b.http.cookies.get("mda_sso_signup")
    statuses = run_together(2, lambda i: client_with(ca if i == 0 else cb).post(
        "/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code)
    assert sorted(statuses) == [201, 409], statuses      # one account; the other is told to sign in and link
    assert count_rows(User, email="twins@x.test") == 1
    assert count_rows(ExternalIdentity, subject="c-6a") + count_rows(ExternalIdentity, subject="c-6b") == 1


# ---------- cleanup racing a registration ----------

def test_cleanup_racing_a_registration_never_leaves_a_half_made_account(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "c-7", "cleanup.race@x.test", "S-c7", "N-c7")
    cookie = c.http.cookies.get("mda_sso_signup")
    later = at("2026-10-12", "21:00") + timedelta(minutes=16)

    def purge(i):
        db2 = session_factory()()
        try:
            return google.purge_expired_drafts(db2, later)
        finally:
            db2.close()

    def register(i):
        return client_with(cookie).post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code

    results = run_together(2, lambda i: purge(i) if i == 0 else register(i))
    status = results[1]
    assert status in (201, 400), status
    accounts = count_rows(User, email="cleanup.race@x.test")
    identities = count_rows(ExternalIdentity, subject="c-7")
    assert accounts == identities                       # an account exists only together with its identity
    assert count_rows(SsoSignup, subject="c-7") == 0    # nothing left behind either way


# ---------- recoverable failure, then retry ----------

def test_a_failed_completion_keeps_the_draft_and_a_retry_succeeds_after_the_conflict_is_gone(world, clock, google_on, monkeypatch, db):
    clock.set(at("2026-10-12", "21:00"))
    c, _ = _start_sso(monkeypatch, "c-8", "retry.race@x.test", "S-c8", "N-c8")
    cookie = c.http.cookies.get("mda_sso_signup")
    blocker = User(email="retry.race@x.test", full_name="Blocker", password_hash=None, status="pending", created_at=clock.now())
    db.add(blocker)
    db.commit()
    assert client_with(cookie).post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code == 409
    assert count_rows(SsoSignup, subject="c-8") == 1     # the draft survived the recoverable failure
    db.delete(blocker)
    db.commit()
    assert client_with(cookie).post("/api/auth/sso/signup", {"requested_weekday": 2, "phone": PHONE}).status_code == 201
    assert count_rows(ExternalIdentity, subject="c-8") == 1
