"""The scheduling-proposal flow (D-92, D-93): an explicit "Generate proposal", evening only on Sunday-Friday,
morning and evening together on Saturday, existing seats and the boarding order kept, vacancies filled only,
unfilled places marked, exception approvals respected, an additive all-or-nothing apply that never publishes, and a
clear conflict when anything changed since the proposal. Here the agent is switched off (the test default), so
contested places stay open with the reason; the agent's own choices are tested in test_agent_selection.py."""
import pytest
from sqlalchemy import select

from app.access.context import load_actor
from app.agent import apply as apply_module
from app.agent.models import ScheduleProposal
from app.agent.proposals import run_next_queued
from app.core.errors import AppError
from tests.conftest import Client, at
from tests.helpers import assign, board, publish, register, shift

NEXT = at("2026-10-19", "21:00")   # Monday: Thursday 22.10 and Saturday 24.10 are open for registration
THU, SAT = "2026-10-22", "2026-10-24"


def thu_mgr():
    return Client("thu.mgr@x.test")


def sat_mgr():
    return Client("sat.mgr@x.test")


def reg(world, key, day, **choices):
    r = register(Client(world.users[key].email), world.day(day), **choices)
    assert r.status_code == 200, r.text


def generate(c: Client, world, day: str, db) -> dict:
    r = c.post(f"/api/manage/days/{world.day(day)}/proposals")
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "queued"
    assert run_next_queued(db, NEXT) is not None
    got = c.get(f"/api/manage/proposals/{r.json()['id']}")
    assert got.status_code == 200, got.text
    return got.json()


def evening_of(p: dict, kind="evening") -> dict:
    return next(s for s in p["proposal"]["shifts"] if s["kind"] == kind)


def crew(c: Client, world, day: str, kind="evening") -> dict:
    b = c.get(f"/api/manage/days/{world.day(day)}/board").json()
    return {sl["slot_key"]: sorted(p["user_id"] for p in sl["crew"]) for sl in shift(b, kind)["slots"]}


def placed(p: dict, kind="evening") -> set:
    return {x["user_id"] for x in evening_of(p, kind)["placements"]}


def set_capacity(c, slot_key, n):
    assert c.patch(f"/api/manage/slots/{slot_key}", {"capacity": n}).status_code == 200


@pytest.fixture
def thursday(world, clock):
    clock.set(NEXT)
    for key in ("thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2"):
        reg(world, key, THU, evening=True)
    return board(thu_mgr(), world.day(THU))


# ---------------- trigger and scope ----------------

def test_nothing_is_built_until_the_manager_asks(world, db, thursday):
    assert db.scalar(select(ScheduleProposal.id)) is None  # registrations alone create nothing
    assert run_next_queued(db, NEXT) is None
    p = generate(thu_mgr(), world, THU, db)
    assert p["status"] == "ready" and p["kind"] == "fill"


def test_weekday_proposals_cover_the_evening_only(world, db, thursday):
    morning = shift(thursday, "morning")
    assert thu_mgr().post(f"/api/manage/shifts/{morning['id']}/participants",
                          {"user_id": world.uid("mon_vol")}).status_code == 201
    p = generate(thu_mgr(), world, THU, db)
    assert p["proposal"]["mode"] == "weekday_evening"
    assert [s["kind"] for s in p["proposal"]["shifts"]] == ["evening"]
    assert world.uid("mon_vol") not in placed(p)  # morning candidates are out of scope on a weekday


def test_scope_follows_the_day_and_saturday_managers(world, db, thursday):
    assert sat_mgr().post(f"/api/manage/days/{world.day(THU)}/proposals").status_code == 403
    assert thu_mgr().post(f"/api/manage/days/{world.day(SAT)}/proposals").status_code == 403
    assert Client("youthmgr@x.test").post(f"/api/manage/days/{world.day(THU)}/proposals").status_code == 403
    assert Client("thu.youth@x.test").post(f"/api/manage/days/{world.day(THU)}/proposals").status_code == 404
    p = generate(thu_mgr(), world, THU, db)
    assert sat_mgr().post(f"/api/manage/proposals/{p['id']}/apply").status_code == 403


# ---------------- uncontested fill, partial proposals ----------------

def test_everyone_fits_so_everyone_is_placed_and_free_places_are_marked(world, db, thursday):
    p = generate(thu_mgr(), world, THU, db)
    ev = evening_of(p)
    # D-103: the schedule node always runs; with the agent switched off the code engine fills and says so.
    assert ev["vacancies"] == 6 and p["proposal"]["agent"]["code"] == "agent_off"
    assert placed(p) == {world.uid(k) for k in ("thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2")}
    # Evening trainees go on the boarding order (visible in the diff) and take places by D-88, never hidden.
    added = [c["user_id"] for c in p["proposal"]["changes"] if c["op"] == "boarding_add"]
    assert sorted(added) == sorted([world.uid("thu_trainee"), world.uid("thu_trainee2")])
    assert sum(u["places"] for u in ev["unfilled"]) == 2  # a partial proposal is still ready
    r = thu_mgr().post(f"/api/manage/proposals/{p['id']}/apply")
    assert r.status_code == 200 and r.json()["seats_added"] == 4
    seated = {u for users in crew(thu_mgr(), world, THU).values() for u in users}
    assert seated == placed(p)


def test_apply_never_publishes(world, db, thursday):
    p = generate(thu_mgr(), world, THU, db)
    assert thu_mgr().post(f"/api/manage/proposals/{p['id']}/apply").status_code == 200
    assert db.get(type(world.days[THU]), world.days[THU].id).latest_published_version_id is None
    assert Client("thu.youth@x.test").get(f"/api/schedule/{world.day(THU)}").status_code == 404
    assert publish(thu_mgr(), world.day(THU)).status_code == 200  # publication stays a separate manual step


# ---------------- existing work is preserved ----------------

def test_existing_trainee_seats_and_the_boarding_order_are_kept(world, db, thursday):
    c = thu_mgr()
    ev = shift(thursday, "evening")
    first, second = ev["slots"][0]["slot_key"], ev["slots"][1]["slot_key"]
    # The manager's own boarding order seats both trainees in the first ambulance (D-88)...
    entries = [{"user_id": world.uid(k), "shift_id": ev["id"]} for k in ("thu_trainee2", "thu_trainee")]
    assert c.put(f"/api/manage/days/{world.day(THU)}/boarding", {"entries": entries}).status_code == 200
    # ...then moves one trainee by hand. A D-88 rebuild would put them back in the first ambulance.
    assert c.post(f"/api/manage/shifts/{ev['id']}/move",
                  {"user_id": world.uid("thu_trainee"), "to_slot_key": second}).status_code == 200
    before = crew(c, world, THU)
    p = generate(c, world, THU, db)
    assert placed(p) == {world.uid("thu_mentor"), world.uid("thu_youth")}
    assert thu_mgr().post(f"/api/manage/proposals/{p['id']}/apply").status_code == 200
    after = crew(c, world, THU)
    for key, users in before.items():
        assert set(users) <= set(after[key])  # nobody moved or removed
    assert world.uid("thu_trainee") in after[second] and world.uid("thu_trainee2") in after[first]
    b = c.get(f"/api/manage/days/{world.day(THU)}/board").json()
    assert [e["user_id"] for e in b["boarding"]] == [world.uid("thu_trainee2"), world.uid("thu_trainee")]


def test_boarding_seat_explanation_cites_the_position_the_manager_sees(world, db, thursday):
    """A trainee already on the order keeps position 1; the trainee the proposal appends is explained as position 2,
    the place they take in the boarding order shown after apply (not their rank among the unseated)."""
    c = thu_mgr()
    ev = shift(thursday, "evening")
    entries = [{"user_id": world.uid("thu_trainee2"), "shift_id": ev["id"]}]
    assert c.put(f"/api/manage/days/{world.day(THU)}/boarding", {"entries": entries}).status_code == 200
    p = generate(c, world, THU, db)
    e = next(x for x in p["proposal"]["explanations"]
             if x["subject"] == world.uid("thu_trainee") and {"boarding_seat", "boarding_waiting"} & set(x["codes"]))
    assert [f["value"] for f in e["facts"] if f["ref"] == "boarding_position"] == [2]


def test_an_explicit_boarding_change_still_rebuilds_trainee_seats(world, db, thursday):
    """D-88 is unchanged for the manager's own boarding-order edits, also after a proposal was applied."""
    c = thu_mgr()
    ev = shift(thursday, "evening")
    first, second = ev["slots"][0]["slot_key"], ev["slots"][1]["slot_key"]
    p = generate(c, world, THU, db)
    assert c.post(f"/api/manage/proposals/{p['id']}/apply").status_code == 200
    # The proposal put both trainees on the boarding order and seated them by D-88 (first ambulance first)...
    assert {world.uid("thu_trainee"), world.uid("thu_trainee2")} <= set(crew(c, world, THU)[first])
    # ...the manager moves one by hand; only an explicit boarding-order save rebuilds the trainee seats.
    assert c.post(f"/api/manage/shifts/{ev['id']}/move",
                  {"user_id": world.uid("thu_trainee2"), "to_slot_key": second}).status_code == 200
    assert world.uid("thu_trainee2") in crew(c, world, THU)[second]
    entries = [{"user_id": world.uid(k), "shift_id": ev["id"]} for k in ("thu_trainee2", "thu_trainee")]
    assert c.put(f"/api/manage/days/{world.day(THU)}/boarding", {"entries": entries}).status_code == 200
    after = crew(c, world, THU)  # D-88: top of the order first, first ambulance first
    assert {world.uid("thu_trainee"), world.uid("thu_trainee2")} <= set(after[first])
    assert not {world.uid("thu_trainee"), world.uid("thu_trainee2")} & set(after[second])


def test_rule_problems_in_existing_seats_are_flagged_and_left_alone(world, db, thursday):
    c = thu_mgr()
    reinf, ev = shift(thursday, "reinforcement"), shift(thursday, "evening")
    e = c.post(f"/api/manage/days/{world.day(THU)}/exceptions",
               {"user_id": world.uid("thu_youth"), "pair": "reinforcement_evening"}).json()
    assert assign(c, reinf["slots"][0]["slot_key"], world.uid("thu_youth")).status_code == 201
    assert assign(c, ev["slots"][0]["slot_key"], world.uid("thu_youth")).status_code == 201
    assert c.post(f"/api/manage/exceptions/{e['id']}/revoke").status_code == 200
    p = generate(c, world, THU, db)
    flags = [f for f in p["proposal"]["flags"] if f["code"] == "double_shift_needs_approval"]
    assert [f["user_id"] for f in flags] == [world.uid("thu_youth")]
    assert c.post(f"/api/manage/proposals/{p['id']}/apply").status_code == 200
    assert world.uid("thu_youth") in crew(c, world, THU)[ev["slots"][0]["slot_key"]]  # not removed
    assert world.uid("thu_youth") in crew(c, world, THU, "reinforcement")[reinf["slots"][0]["slot_key"]]


# ---------------- agent switched off: a partial proposal; the manager may still choose ----------------

def test_without_the_agent_contested_places_stay_open_and_apply_is_not_blocked(world, db, thursday):
    c = thu_mgr()
    for sl in shift(thursday, "evening")["slots"]:
        set_capacity(c, sl["slot_key"], 1)
    p = generate(c, world, THU, db)
    ev = evening_of(p)
    assert ev["placements"] == [] and sum(u["places"] for u in ev["unfilled"]) == 2
    assert len(ev["eligible"]) == 4 and p["open_choices"] == ["evening"]
    assert ev["unfilled_reason"] == "agent_unavailable" and p["proposal"]["agent"]["code"] == "agent_off"
    assert c.post(f"/api/manage/proposals/{p['id']}/apply").json()["seats_added"] == 0  # not blocked
    p = generate(c, world, THU, db)
    url = f"/api/manage/proposals/{p['id']}/choices"
    three = [world.uid(k) for k in ("thu_mentor", "thu_youth", "thu_trainee")]
    assert c.post(url, {"shift": "evening", "user_ids": three}).json()["code"] == "too_many_chosen"
    assert c.post(url, {"shift": "evening", "user_ids": [world.uid("mon_vol")]}).json()["code"] == "not_a_candidate"
    chosen = [world.uid("thu_trainee"), world.uid("thu_mentor")]
    r = c.post(url, {"shift": "evening", "user_ids": chosen})
    assert r.status_code == 200 and placed(r.json()) == set(chosen) and r.json()["open_choices"] == []
    v2 = r.json()
    assert v2["revision"] == 2 and v2["parent_id"] == p["id"]  # the manager's choice is a new version
    assert c.get(f"/api/manage/proposals/{p['id']}").json()["status"] == "superseded"
    assert c.post(f"/api/manage/proposals/{p['id']}/apply").json()["code"] == "proposal_superseded"
    assert c.post(f"/api/manage/proposals/{v2['id']}/apply").json()["seats_added"] == 2
    assert {u for users in crew(c, world, THU).values() for u in users} == set(chosen)


def test_the_manager_may_choose_fewer_and_leave_places_unfilled(world, db, thursday):
    c = thu_mgr()
    for sl in shift(thursday, "evening")["slots"]:
        set_capacity(c, sl["slot_key"], 1)
    p = generate(c, world, THU, db)
    r = c.post(f"/api/manage/proposals/{p['id']}/choices", {"shift": "evening", "user_ids": [world.uid("thu_youth")]})
    assert sum(u["places"] for u in evening_of(r.json())["unfilled"]) == 1
    assert c.post(f"/api/manage/proposals/{r.json()['id']}/apply").json()["seats_added"] == 1


# ---------------- double shifts and approvals ----------------

def test_a_reinforcement_seat_blocks_the_evening_until_approved(world, db, thursday):
    c = thu_mgr()
    assert assign(c, shift(thursday, "reinforcement")["slots"][0]["slot_key"], world.uid("thu_trainee")).status_code == 201
    p = generate(c, world, THU, db)
    excluded = {x["user_id"]: x["code"] for x in evening_of(p)["excluded"]}
    assert excluded[world.uid("thu_trainee")] == "double_shift_needs_approval"
    assert world.uid("thu_trainee") not in placed(p)
    assert c.post(f"/api/manage/days/{world.day(THU)}/exceptions",
                  {"user_id": world.uid("thu_trainee"), "pair": "reinforcement_evening"}).status_code == 201
    p = generate(c, world, THU, db)
    assert world.uid("thu_trainee") in placed(p)
    assert c.post(f"/api/manage/proposals/{p['id']}/apply").status_code == 200


# ---------------- Saturday ----------------

@pytest.fixture
def saturday(world, clock):
    """Morning: 2 places. Evening: 1 place. thu_youth morning only, thu_mentor evening only, mon_vol both."""
    clock.set(NEXT)
    reg(world, "thu_youth", SAT, morning=True)
    reg(world, "thu_mentor", SAT, evening=True)
    reg(world, "mon_vol", SAT, morning=True, evening=True)
    c = sat_mgr()
    b = board(c, world.day(SAT))
    m, e = shift(b, "morning")["slots"], shift(b, "evening")["slots"]
    set_capacity(c, m[0]["slot_key"], 2)
    set_capacity(c, m[1]["slot_key"], 0)
    set_capacity(c, e[0]["slot_key"], 1)
    set_capacity(c, e[1]["slot_key"], 0)
    return b


def test_saturday_covers_both_shifts_and_places_a_double_registrant_once(world, db, saturday):
    p = generate(sat_mgr(), world, SAT, db)
    assert p["proposal"]["mode"] == "saturday"
    assert [s["kind"] for s in p["proposal"]["shifts"]] == ["morning", "evening"]
    assert placed(p, "morning") == {world.uid("thu_youth"), world.uid("mon_vol")}
    assert placed(p, "evening") == {world.uid("thu_mentor")}
    assert sat_mgr().post(f"/api/manage/proposals/{p['id']}/apply").status_code == 200


def test_saturday_manual_choice_is_one_shift_per_person(world, db, saturday):
    c = sat_mgr()
    set_capacity(c, shift(saturday, "morning")["slots"][0]["slot_key"], 1)  # morning 1, evening 1, three people
    p = generate(c, world, SAT, db)
    assert p["open_choices"] == ["morning", "evening"]
    assert placed(p, "morning") == set() and placed(p, "evening") == set()
    v2 = c.post(f"/api/manage/proposals/{p['id']}/choices", {"shift": "morning", "user_ids": [world.uid("mon_vol")]})
    assert v2.status_code == 200
    url = f"/api/manage/proposals/{v2.json()['id']}/choices"
    r = c.post(url, {"shift": "evening", "user_ids": [world.uid("mon_vol")]})
    assert r.status_code == 409 and r.json()["code"] == "double_shift_needs_approval"
    v3 = c.post(url, {"shift": "evening", "user_ids": [world.uid("thu_mentor")]})
    assert v3.status_code == 200
    assert c.post(f"/api/manage/proposals/{v3.json()['id']}/apply").json()["seats_added"] == 2
    assert world.uid("mon_vol") in {u for us in crew(c, world, SAT, "morning").values() for u in us}


def test_saturday_both_shifts_with_the_saturday_managers_approval(world, db, saturday):
    c = sat_mgr()
    set_capacity(c, shift(saturday, "morning")["slots"][0]["slot_key"], 1)
    assert c.post(f"/api/manage/days/{world.day(SAT)}/exceptions",
                  {"user_id": world.uid("mon_vol"), "pair": "morning_evening"}).status_code == 201
    p = generate(c, world, SAT, db)
    v2 = c.post(f"/api/manage/proposals/{p['id']}/choices", {"shift": "morning", "user_ids": [world.uid("mon_vol")]})
    v3 = c.post(f"/api/manage/proposals/{v2.json()['id']}/choices",
                {"shift": "evening", "user_ids": [world.uid("mon_vol")]})
    assert v3.status_code == 200
    assert c.post(f"/api/manage/proposals/{v3.json()['id']}/apply").json()["seats_added"] == 2


# ---------------- stale proposals: revalidated at apply, nothing written ----------------

@pytest.mark.parametrize("change, part", [
    ("registration", "pools"),
    ("seat", "seats"),
    ("approval", "approvals"),
    ("capacity", "ambulances"),
    ("boarding", "boarding"),
])
def test_a_change_since_the_proposal_is_a_conflict_for_review(world, db, thursday, change, part):
    c = thu_mgr()
    ev = shift(thursday, "evening")
    p = generate(c, world, THU, db)
    if change == "registration":
        reg(world, "thu_youth", THU, evening=False)
    elif change == "seat":
        assert assign(c, ev["slots"][1]["slot_key"], world.uid("thu_youth")).status_code == 201
    elif change == "approval":
        assert c.post(f"/api/manage/days/{world.day(THU)}/exceptions",
                      {"user_id": world.uid("thu_mentor"), "pair": "reinforcement_evening"}).status_code == 201
    elif change == "capacity":
        set_capacity(c, ev["slots"][0]["slot_key"], 2)
    else:
        assert c.put(f"/api/manage/days/{world.day(THU)}/boarding",
                     {"entries": [{"user_id": world.uid("thu_trainee"), "shift_id": ev["id"]}]}).status_code == 200
    before = crew(c, world, THU)
    got = c.get(f"/api/manage/proposals/{p['id']}").json()
    assert got["stale"] is True and part in [x["part"] for x in got["changed"]]
    r = c.post(f"/api/manage/proposals/{p['id']}/apply")
    assert r.status_code == 409 and r.json()["code"] == "proposal_stale" and part in r.json()["changed"]
    assert crew(c, world, THU) == before  # nothing written, nothing overwritten
    assert db.get(ScheduleProposal, __import__("uuid").UUID(p["id"])).status == "ready"


def test_apply_is_all_or_nothing(world, db, thursday, monkeypatch):
    c = thu_mgr()
    p = generate(c, world, THU, db)
    real, calls = apply_module._assign_locked, []

    def flaky(*args, **kw):
        calls.append(1)
        if len(calls) == 3:
            raise AppError(409, "slot_cancelled", "boom")
        return real(*args, **kw)

    monkeypatch.setattr(apply_module, "_assign_locked", flaky)
    with pytest.raises(AppError):
        apply_module.apply_proposal(db, load_actor(db, world.users["thu_mgr"].id), __import__("uuid").UUID(p["id"]), NEXT)
    assert all(users == [] for users in crew(c, world, THU).values())
    assert c.get(f"/api/manage/proposals/{p['id']}").json()["status"] == "ready"


def test_apply_twice_and_discard(world, db, thursday):
    c = thu_mgr()
    p = generate(c, world, THU, db)
    assert c.post(f"/api/manage/proposals/{p['id']}/apply").status_code == 200
    assert c.post(f"/api/manage/proposals/{p['id']}/apply").json()["code"] == "proposal_applied"
    q = generate(c, world, THU, db)
    assert c.post(f"/api/manage/proposals/{q['id']}/discard").json()["status"] == "discarded"
    assert c.post(f"/api/manage/proposals/{q['id']}/apply").json()["code"] == "proposal_not_ready"


def test_a_queued_proposal_of_a_retired_kind_fails_without_calling_anything(world, db, thursday):
    actor = load_actor(db, world.users["thu_mgr"].id)
    from app.agent.proposals import start_proposal
    p = start_proposal(db, actor, world.days[THU].id, None, NEXT, kind="full")
    run_next_queued(db, NEXT)
    db.refresh(p)
    assert p.status == "failed" and p.validation["errors"][0]["code"] == "retired"
