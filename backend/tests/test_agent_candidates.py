"""Scheduling-proposal agent, Step 1 (docs/SCHEDULING_AGENT_PLAN.md): the facts the model sees for one date, and
the matching volunteer-card facts (R-8, R-9). Participation is confirmed attendance only (D-97), read through the
same reader as the card; boarding-only places, late cancellations and pending attendance cover the retained 60
days. Purge and correction behaviour: tests/test_attendance.py."""
import json
import re

from app.mentoring.service import progress_for
from tests.conftest import Client, at
from tests.helpers import assign, board, publish, register, shift
from tests.test_journal import NEXT_THU, SAT, THU

PUB = at("2026-10-12", "21:00")       # THU registration open, nothing published yet
NEXT = at("2026-10-19", "21:00")      # NEXT_THU registration open, THU is in the past
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def admin():
    # The day manager's card scope (can_view_profile) needs a retained registration or seat; admin sees all.
    return Client("admin@x.test")


def mgr():
    return Client("thu.mgr@x.test")


def candidates(world, date=NEXT_THU, client=None):
    r = (client or mgr()).get(f"/api/manage/days/{world.day(date)}/agent/candidates")
    assert r.status_code == 200, r.text
    return r.json()


def by_uid(world, payload, key):
    """(short id, person entry) for a world user. The short-id map is server-side only, so it is read from the
    service directly; numbering depends only on the user ids, so it matches the endpoint's payload."""
    from app.agent.candidates import get_day_candidates
    from app.access.context import load_actor
    from app.core.db import session_factory
    s = session_factory()()
    try:
        actor = load_actor(s, world.users["thu_mgr"].id)
        dc = get_day_candidates(s, actor, world.days[payload["date"]].id, NEXT)
        sid = next(k for k, v in dc.ids.items() if v == world.users[key].id)
    finally:
        s.close()
    return sid, payload["people"][sid]


def shift_of(payload, kind):
    return next(s for s in payload["shifts"] if s["kind"] == kind)


def publish_thu(world, crew=("thu_mentor", "thu_trainee"), boarding=()):
    """Publish THU evening: crew in ambulance 1, boarding-only trainees on the boarding order. Seated trainees go on
    the order first, since saving the order rebuilds trainee seats from it (D-88); the boarding-only trainees are
    not THU candidates, so they stay without a seat."""
    c = mgr()
    ev = shift(board(c, world.day(THU)), "evening")
    for key in crew:
        assert assign(c, ev["slots"][0]["slot_key"], world.uid(key)).status_code == 201
    if boarding:
        seated = [k for k in crew if world.users[k].email.startswith("thu.trainee")]
        entries = [{"user_id": world.uid(k), "shift_id": ev["id"]} for k in (*seated, *boarding)]
        assert c.put(f"/api/manage/days/{world.day(THU)}/boarding", {"entries": entries}).status_code == 200
    assert publish(c, world.day(THU)).status_code == 200
    return ev


def register_next(world, *keys, **choices):
    for key in keys:
        assert register(Client(world.users[key].email), world.day(NEXT_THU), **(choices or {"evening": True})
                        ).status_code == 200


def test_self_registered_and_manager_added_is_listed_once_as_self(world, clock):
    clock.set(NEXT)
    register_next(world, "thu_trainee")
    ev = shift(board(mgr(), world.day(NEXT_THU)), "evening")
    assert mgr().post(f"/api/manage/shifts/{ev['id']}/participants",
                      {"user_id": world.uid("thu_trainee")}).status_code == 201
    p = candidates(world)
    sid, _ = by_uid(world, p, "thu_trainee")
    evening = [c for c in shift_of(p, "evening")["candidates"] if c["id"] == sid]
    assert evening == [{"id": sid, "source": "self"}]


def test_manager_added_only_is_marked_manager_added(world, clock):
    clock.set(NEXT)
    ev = shift(board(mgr(), world.day(NEXT_THU)), "evening")
    assert mgr().post(f"/api/manage/shifts/{ev['id']}/participants",
                      {"user_id": world.uid("thu_trainee2")}).status_code == 201
    p = candidates(world)
    sid, _ = by_uid(world, p, "thu_trainee2")
    assert {"id": sid, "source": "manager_added"} in shift_of(p, "evening")["candidates"]


def confirm_all(world, shift_id, absent=()):
    """The date's manager confirms attendance: everyone scheduled attended, except `absent` (D-97)."""
    c = mgr()
    data = c.get(f"/api/manage/shifts/{shift_id}/attendance").json()
    entries = [{"user_id": p["user_id"],
                "status": "absent" if p["user_id"] in {world.uid(k) for k in absent} else "attended"}
               for p in data["scheduled"]]
    r = c.post(f"/api/manage/shifts/{shift_id}/attendance", {"expected_revision": data["revision"], "entries": entries})
    assert r.status_code == 200, r.text


def test_only_confirmed_attendance_counts_and_the_card_agrees(world, clock):
    clock.set(PUB)
    ev = publish_thu(world, crew=("thu_mentor", "thu_youth"))
    clock.set(NEXT)
    register_next(world, "thu_mentor", "thu_youth")
    # Published and past, not confirmed: pending, never a participation.
    for key in ("thu_mentor", "thu_youth"):
        _, person = by_uid(world, candidates(world), key)
        assert person["days_since_last_shift"] is None and person["attendance_pending"] == 1
    confirm_all(world, ev["id"], absent=("thu_youth",))
    p = candidates(world)
    for key, days in (("thu_mentor", 7), ("thu_youth", None)):
        _, person = by_uid(world, p, key)
        assert person["days_since_last_shift"] == days and person["attendance_pending"] == 0
        card = admin().get(f"/api/people/{world.uid(key)}").json()
        assert card["last_confirmed_participation"] == (THU if days else None)   # same reader as the agent


def test_draft_assignment_is_not_scheduled(world, clock):
    clock.set(PUB)
    c = mgr()
    ev = shift(board(c, world.day(THU)), "evening")
    assert assign(c, ev["slots"][0]["slot_key"], world.uid("thu_trainee")).status_code == 201  # never published
    clock.set(NEXT)
    register_next(world, "thu_trainee")
    _, person = by_uid(world, candidates(world), "thu_trainee")
    assert person["days_since_last_shift"] is None and person["attendance_pending"] == 0


def test_cancelled_ambulance_is_not_scheduled(world, clock):
    clock.set(PUB)
    c = mgr()
    ev = shift(board(c, world.day(THU)), "evening")
    assert assign(c, ev["slots"][0]["slot_key"], world.uid("thu_mentor")).status_code == 201
    assert assign(c, ev["slots"][1]["slot_key"], world.uid("thu_trainee")).status_code == 201
    assert c.post(f"/api/manage/slots/{ev['slots'][1]['slot_key']}/cancel").status_code == 200
    assert publish(c, world.day(THU)).status_code == 200
    clock.set(NEXT)
    register_next(world, "thu_trainee")
    _, person = by_uid(world, candidates(world), "thu_trainee")
    assert person["attendance_pending"] == 0
    review = mgr().get(f"/api/manage/shifts/{ev['id']}/attendance").json()
    assert world.uid("thu_trainee") not in [x["user_id"] for x in review["scheduled"]]


def test_cancellation_after_publication_is_not_scheduled_and_is_on_the_card(world, clock):
    clock.set(PUB)
    ev = publish_thu(world, crew=("thu_mentor", "thu_youth"))
    assert Client("thu.youth@x.test").post(f"/api/shifts/{ev['id']}/cancel", {}).json()["published_cancelled"]
    clock.set(NEXT)
    register_next(world, "thu_youth")
    _, person = by_uid(world, candidates(world), "thu_youth")
    assert person["days_since_last_shift"] is None and person["attendance_pending"] == 0
    assert person["late_cancellations"] == [{"days_ago": 7, "shift": "evening"}]
    card = mgr().get(f"/api/people/{world.uid('thu_youth')}").json()
    assert card["late_cancellations"] == [{"date": THU, "shift": "evening"}]


def test_boarding_only_is_not_participation_and_is_on_the_card(world, clock):
    clock.set(PUB)
    publish_thu(world, crew=("thu_mentor", "thu_trainee"), boarding=("thu_trainee2",))
    clock.set(NEXT)
    register_next(world, "thu_trainee", "thu_trainee2")
    p = candidates(world)
    _, boarded = by_uid(world, p, "thu_trainee2")
    assert boarded["days_since_last_shift"] is None
    assert boarded["boarding_only"] == [{"days_ago": 7, "shift": "evening"}]
    _, seated = by_uid(world, p, "thu_trainee")
    assert seated["boarding_only"] == []
    card = mgr().get(f"/api/people/{world.uid('thu_trainee2')}").json()
    assert card["boarding_only"] == [{"date": THU, "shift": "evening"}]


def test_card_facts_are_for_managers_only(world, clock):
    clock.set(PUB)
    publish_thu(world, boarding=("thu_trainee2",))
    own = Client("thu.trainee2@x.test").get(f"/api/people/{world.uid('thu_trainee2')}").json()
    assert "boarding_only" not in own and "late_cancellations" not in own


def test_case_count_matches_progress_service_including_correction(world, db, clock):
    clock.set(NEXT)
    register_next(world, "thu_trainee")
    r = mgr().post(f"/api/journal/trainees/{world.uid('thu_trainee')}/corrections",
                   {"count_delta": 3, "reason": "rides before the system"})
    assert r.status_code == 201, r.text
    _, person = by_uid(world, candidates(world), "thu_trainee")
    expected = progress_for(db, [world.users["thu_trainee"].id])[world.users["thu_trainee"].id]["ride_count"]
    assert person["ride_count"] == expected == 3   # מספר מקרים: journal cases plus corrections


def test_same_person_keeps_one_short_id_in_evening_and_reinforcement(world, clock):
    clock.set(NEXT)
    register_next(world, "thu_trainee")
    p = candidates(world)
    sid, _ = by_uid(world, p, "thu_trainee")
    assert sid.startswith("t")
    # D-20: a trainee available for evening is also a reinforcement candidate, under the same short id.
    assert {"id": sid, "source": "self"} in shift_of(p, "evening")["candidates"]
    assert {"id": sid, "source": "self"} in shift_of(p, "reinforcement")["candidates"]


def test_reinforcement_pool_takes_trainees_not_others_from_evening(world, clock):
    clock.set(NEXT)
    register_next(world, "thu_trainee", "thu_youth")
    p = candidates(world)
    youth, _ = by_uid(world, p, "thu_youth")
    assert youth not in [c["id"] for c in shift_of(p, "reinforcement")["candidates"]]
    assert youth in [c["id"] for c in shift_of(p, "evening")["candidates"]]


def test_saturday_morning_pool_is_self_availability(world, clock):
    clock.set(at("2026-10-14", "21:00"))
    assert register(Client("thu.youth@x.test"), world.day(SAT), morning=True).status_code == 200
    p = candidates(world, SAT, client=Client("sat.mgr@x.test"))
    morning = shift_of(p, "morning")["candidates"]
    assert len(morning) == 1 and morning[0]["source"] == "self"


def test_ambulances_are_board_shaped_with_short_keys(world, clock):
    clock.set(NEXT)
    b = board(mgr(), world.day(NEXT_THU))
    p = candidates(world)
    keys = [a["key"] for s in p["shifts"] for a in s["ambulances"]]
    assert keys == [f"a{n}" for n in range(1, len(keys) + 1)]  # one key space for the date, no repeats
    for s in b["shifts"]:
        ambulances = shift_of(p, s["kind"])["ambulances"]
        assert len(ambulances) == len(s["slots"])
        assert [a["capacity"] for a in ambulances] == [sl["capacity"] for sl in s["slots"]]
    assert all(a["status"] == "active" and a["operator"] is None for s in p["shifts"] for a in s["ambulances"])


def test_no_names_contacts_or_uuids_in_the_payload(world, clock):
    clock.set(PUB)
    publish_thu(world)
    clock.set(NEXT)
    register_next(world, "thu_trainee", "thu_mentor", "thu_youth")
    text = json.dumps(candidates(world))
    assert UUID_RE.search(text) is None
    for key in ("thu_trainee", "thu_mentor", "thu_youth"):
        u = world.users[key]
        assert u.full_name not in text and u.email not in text
    assert "phone" not in text


def test_access_follows_the_draft_scope(world, clock):
    clock.set(NEXT)
    url = f"/api/manage/days/{world.day(NEXT_THU)}/agent/candidates"
    assert Client("admin@x.test").get(url).status_code == 200
    assert Client("sat.mgr@x.test").get(url).status_code == 403       # manages another day
    assert Client("thu.trainee@x.test").get(url).status_code == 404   # volunteer
    # Other managers may know the date exists but never see its agent data: 403 (Adi, 2026-11-03).
    assert Client("youthmgr@x.test").get(url).status_code == 403
