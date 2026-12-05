"""Volunteer-card notes (D-94): scheduling guidance, sensitive personal notes, Saturday sharing, and the existing
mentor feedback shown as "הערה של חונך". Access is enforced on the backend for every reader."""
import json
import uuid

import pytest
from sqlalchemy import select

from app.audit.models import AuditEvent
from app.mentoring.models import MentoringSummary
from tests.conftest import Client, at
from tests.helpers import register

NEXT = at("2026-10-19", "21:00")       # Monday
SAT = "2026-10-24"
SENSITIVE = "Hard time at home; parents separating"
GUIDANCE = "Prefer an experienced mentor"


def thu_mgr():
    return Client("thu.mgr@x.test")


def sat_mgr():
    return Client("sat.mgr@x.test")


def card(c, world, key="thu_youth"):
    return c.get(f"/api/people/{world.uid(key)}/card")


def add(c, world, body, key="thu_youth"):
    return c.post(f"/api/people/{world.uid(key)}/card/notes", body)


@pytest.fixture
def notes(world, clock):
    clock.set(NEXT)
    r = add(thu_mgr(), world, {"kind": "sensitive", "content": SENSITIVE,
                               "scheduling_guidance": {"content": GUIDANCE, "valid_until": "2026-12-31"}})
    assert r.status_code == 201, r.text
    sensitive_id, guidance_id = r.json()["ids"]
    return {"sensitive": sensitive_id, "guidance": guidance_id}


# ---------------- who sees what ----------------

def test_the_home_day_manager_and_admin_see_both_kinds_with_author_and_update(world, notes):
    for c in (thu_mgr(), Client("admin@x.test")):
        body = card(c, world).json()
        assert body["can_write"] is True
        assert [n["content"] for n in body["sensitive"]] == [SENSITIVE]
        g = body["guidance"][0]
        assert g["content"] == GUIDANCE and g["active"] is True and g["valid_until"] == "2026-12-31"
        assert g["created_by"]["id"] == world.uid("thu_mgr") and g["updated_at"]


def test_the_two_notes_from_one_form_are_not_linked(world, notes):
    body = card(thu_mgr(), world).json()
    g = body["guidance"][0]
    assert SENSITIVE not in json.dumps(g) and notes["sensitive"] not in json.dumps(g)


@pytest.mark.parametrize("who, status", [
    ("thu.youth@x.test", 200),      # the volunteer: their profile, but no notes at all
    ("youthmgr@x.test", 200),       # sees profiles, not notes
    ("thu.mentor@x.test", 404),     # another volunteer
    ("sat.mgr@x.test", 404),        # not a Saturday candidate (yet)
])
def test_other_readers_see_no_notes(world, notes, who, status):
    r = card(Client(who), world)
    assert r.status_code == status
    if status == 200:
        body = r.json()
        assert body["guidance"] == [] and body["sensitive"] == [] and body["shared_with_me"] == []
        assert SENSITIVE not in r.text and GUIDANCE not in r.text


@pytest.mark.parametrize("who, status", [("youthmgr@x.test", 403), ("sat.mgr@x.test", 403),
                                         ("thu.youth@x.test", 404), ("thu.mentor@x.test", 404)])
def test_only_the_home_day_manager_or_admin_may_write(world, notes, who, status):
    assert add(Client(who), world, {"kind": "guidance", "content": "x"}).status_code == status
    assert Client(who).put(f"/api/card-notes/{notes['guidance']}", {"version": 1, "content": "y"}).status_code == 404
    assert Client(who).post(f"/api/card-notes/{notes['sensitive']}/shares",
                            {"shared_with_id": world.uid("sat_mgr"), "activity_day_id": world.day(SAT)}
                            ).status_code == 404


def test_the_saturday_manager_reads_guidance_only_for_saturday_candidates(world, notes):
    assert card(sat_mgr(), world).status_code == 404
    assert register(Client("thu.youth@x.test"), world.day(SAT), evening=True).status_code == 200
    body = card(sat_mgr(), world).json()
    assert [g["content"] for g in body["guidance"]] == [GUIDANCE]
    assert body["sensitive"] == [] and SENSITIVE not in json.dumps(body) and body["can_write"] is False


# ---------------- validity ----------------

def test_active_and_expired_guidance(world, notes, clock):
    c = thu_mgr()
    assert add(c, world, {"kind": "guidance", "content": "old", "valid_until": "2026-10-01"}).status_code == 201
    assert add(c, world, {"kind": "guidance", "content": "later", "valid_from": "2026-11-01"}).status_code == 201
    active = {g["content"]: g["active"] for g in card(c, world).json()["guidance"]}
    assert active == {GUIDANCE: True, "old": False, "later": False}
    assert add(c, world, {"kind": "guidance", "content": "x", "valid_from": "2026-11-02",
                          "valid_until": "2026-11-01"}).json()["code"] == "bad_validity"
    assert add(c, world, {"kind": "sensitive", "content": "x", "valid_until": "2026-11-01"}
               ).json()["code"] == "dates_guidance_only"


def test_edit_keeps_who_and_when_and_refuses_a_stale_version(world, notes):
    c = thu_mgr()
    r = c.put(f"/api/card-notes/{notes['guidance']}", {"version": 1, "content": "Prefer mentor M."})
    assert r.status_code == 200 and r.json()["version"] == 2
    assert c.put(f"/api/card-notes/{notes['guidance']}", {"version": 1, "content": "z"}).json()["code"] == \
        "card_note_version"
    g = card(c, world).json()["guidance"][0]
    assert g["content"] == "Prefer mentor M." and g["updated_by"]["id"] == world.uid("thu_mgr")


# ---------------- sharing a sensitive note with the Saturday manager ----------------

def share(world, note_id, **body):
    return thu_mgr().post(f"/api/card-notes/{note_id}/shares", {"shared_with_id": world.uid("sat_mgr"), **body})


def test_share_for_one_saturday_then_it_expires(world, notes, clock):
    r = share(world, notes["sensitive"], activity_day_id=world.day(SAT))
    assert r.status_code == 201, r.text
    got = card(sat_mgr(), world).json()["shared_with_me"]
    assert [s["text"] for s in got] == [SENSITIVE] and got[0]["shared_by"]["id"] == world.uid("thu_mgr")
    owner = card(thu_mgr(), world).json()["sensitive"][0]["shares"][0]
    assert owner["shared_with"]["id"] == world.uid("sat_mgr") and owner["saturday"] == SAT and owner["status"] == "active"
    clock.set(at("2026-10-25", "00:01"))   # the Saturday is over
    assert card(sat_mgr(), world).status_code == 404
    assert card(thu_mgr(), world).json()["sensitive"][0]["shares"][0]["status"] == "expired"


def test_share_an_excerpt_for_a_period_and_revoke_it(world, notes, clock):
    assert share(world, notes["sensitive"], excerpt="not in the note",
                 starts_on="2026-10-19", ends_on="2026-10-31").json()["code"] == "excerpt_not_in_note"
    r = share(world, notes["sensitive"], excerpt="parents separating", starts_on="2026-10-19", ends_on="2026-10-31")
    assert r.status_code == 201
    got = card(sat_mgr(), world).json()["shared_with_me"]
    assert [s["text"] for s in got] == ["parents separating"] and got[0]["is_excerpt"] is True
    assert "Hard time at home" not in card(sat_mgr(), world).text
    assert thu_mgr().post(f"/api/card-note-shares/{r.json()['id']}/revoke").status_code == 200
    assert card(sat_mgr(), world).status_code == 404
    assert card(thu_mgr(), world).json()["sensitive"][0]["shares"][0]["status"] == "revoked"


def test_share_targets_are_the_saturday_managers_for_writers_only(world, notes):
    got = thu_mgr().get(f"/api/people/{world.uid('thu_youth')}/card/share-targets").json()["items"]
    assert [x["id"] for x in got] == [world.uid("sat_mgr")]
    assert Client("thu.youth@x.test").get(f"/api/people/{world.uid('thu_youth')}/card/share-targets").status_code == 404


def test_share_rules(world, notes):
    assert thu_mgr().post(f"/api/card-notes/{notes['sensitive']}/shares",
                          {"shared_with_id": world.uid("thu_mentor"), "activity_day_id": world.day(SAT)}
                          ).json()["code"] == "not_saturday_manager"
    assert share(world, notes["guidance"], activity_day_id=world.day(SAT)).json()["code"] == "share_sensitive_only"
    assert share(world, notes["sensitive"], activity_day_id=world.day("2026-10-22")).json()["code"] == "share_saturday"
    assert share(world, notes["sensitive"], starts_on="2026-10-19").json()["code"] == "share_window"


def test_archiving_a_note_ends_its_shares(world, notes):
    assert share(world, notes["sensitive"], activity_day_id=world.day(SAT)).status_code == 201
    assert thu_mgr().post(f"/api/card-notes/{notes['sensitive']}/archive").status_code == 200
    assert card(sat_mgr(), world).status_code == 404
    assert card(thu_mgr(), world).json()["sensitive"] == []


def test_audit_rows_carry_ids_only(world, db, notes):
    assert share(world, notes["sensitive"], excerpt="parents separating", activity_day_id=world.day(SAT)
                 ).status_code == 201
    rows = db.scalars(select(AuditEvent).where(AuditEvent.action.like("card_note%"))).all()
    assert {r.action for r in rows} >= {"card_note_create", "card_note_share"}
    dumped = json.dumps([r.meta for r in rows])
    assert SENSITIVE not in dumped and GUIDANCE not in dumped and "separating" not in dumped


# ---------------- mentor feedback ("הערה של חונך"): the journal's own summaries and permissions ----------------

def test_mentor_feedback_comes_from_the_journal_with_its_permissions(world, db, clock):
    clock.set(NEXT)
    from app.days.models import Shift
    sh = db.scalar(select(Shift).where(Shift.activity_day_id == world.days["2026-10-15"].id, Shift.kind == "evening"))
    db.add(MentoringSummary(trainee_id=world.uid("thu_trainee"), shift_id=sh.id, strengths="Calm with patients",
                            improvements="History-taking", version=1, updated_at=NEXT,
                            updated_by_id=world.uid("thu_mentor")))
    db.commit()
    for who in ("thu.mgr@x.test", "admin@x.test", "thu.trainee@x.test"):
        fb = Client(who).get(f"/api/people/{world.uid('thu_trainee')}/card").json()["mentor_feedback"]
        assert [(f["strengths"], f["improvements"]) for f in fb] == [("Calm with patients", "History-taking")]
        assert fb[0]["by"]["id"] == world.uid("thu_mentor")
    r = Client("youthmgr@x.test").get(f"/api/people/{world.uid('thu_trainee')}/card")
    assert r.status_code == 200 and r.json()["mentor_feedback"] == []  # not a journal reader
    # The trainee sees their own feedback but never notes about them.
    own = Client("thu.trainee@x.test").get(f"/api/people/{world.uid('thu_trainee')}/card").json()
    assert own["guidance"] == [] and own["sensitive"] == []


def test_a_missing_volunteer_is_404(world, notes):
    assert thu_mgr().get(f"/api/people/{uuid.uuid4()}/card").status_code == 404
