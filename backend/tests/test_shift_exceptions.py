"""Double-shift rules and explicit exception approvals (D-91): reinforcement + evening on any date, and morning +
evening on Saturday, are blocked for every volunteer unless the responsible manager approved that volunteer for that
date and pair. Publishing is never an approval."""
from tests.conftest import Client
from tests.helpers import assign, board, publish, register, shift

THU, OTHER_THU, FRI, SAT = "2026-10-15", "2026-10-22", "2026-10-16", "2026-10-17"


def approve(c: Client, world, day: str, who: str, pair: str):
    return c.post(f"/api/manage/days/{world.day(day)}/exceptions", {"user_id": world.uid(who), "pair": pair})


def thursday(world):
    for key in ("thu_youth", "thu_trainee", "thu_mentor"):
        assert register(Client(world.users[key].email), world.day(THU), evening=True).status_code == 200
    mgr = Client("thu.mgr@x.test")
    b = board(mgr, world.day(THU))
    return mgr, shift(b, "reinforcement")["slots"][0]["slot_key"], shift(b, "evening")["slots"][0]["slot_key"]


def test_reinforcement_and_evening_needs_an_approval_for_every_level(world):
    mgr, reinf, ev = thursday(world)
    for who in ("thu_youth", "thu_mentor", "thu_trainee"):
        assert assign(mgr, reinf, world.uid(who)).status_code == 201
        r = assign(mgr, ev, world.uid(who))
        assert r.status_code == 409 and r.json()["code"] == "double_shift_needs_approval"
        assert r.json()["pair"] == "reinforcement_evening" and r.json()["user_id"] == world.uid(who)
    assert approve(mgr, world, THU, "thu_youth", "reinforcement_evening").status_code == 201
    assert assign(mgr, ev, world.uid("thu_youth")).status_code == 201
    assert publish(mgr, world.day(THU)).status_code == 200


def test_an_approval_covers_only_that_volunteer_date_and_pair(world):
    mgr, reinf, ev = thursday(world)
    assert approve(mgr, world, OTHER_THU, "thu_youth", "reinforcement_evening").status_code == 201  # another date
    assert approve(mgr, world, THU, "thu_mentor", "reinforcement_evening").status_code == 201       # another person
    assert assign(mgr, reinf, world.uid("thu_youth")).status_code == 201
    assert assign(mgr, ev, world.uid("thu_youth")).json()["code"] == "double_shift_needs_approval"
    # The Saturday pair cannot be approved on a Thursday, and Friday morning + evening is not restricted at all.
    r = approve(mgr, world, THU, "thu_youth", "morning_evening")
    assert r.status_code == 400 and r.json()["code"] == "pair_not_restricted"


def test_publishing_is_not_an_approval_and_revoking_blocks_again(world):
    mgr, reinf, ev = thursday(world)
    e = approve(mgr, world, THU, "thu_youth", "reinforcement_evening").json()
    assert approve(mgr, world, THU, "thu_youth", "reinforcement_evening").status_code == 200  # idempotent
    assert assign(mgr, reinf, world.uid("thu_youth")).status_code == 201
    assert assign(mgr, ev, world.uid("thu_youth")).status_code == 201
    assert mgr.post(f"/api/manage/exceptions/{e['id']}/revoke").json()["active"] is False
    r = publish(mgr, world.day(THU))
    assert r.status_code == 409 and r.json()["code"] == "double_shift_needs_approval"
    items = mgr.get(f"/api/manage/days/{world.day(THU)}/exceptions").json()["items"]
    assert [i["active"] for i in items] == [False]  # the revoked approval stays on record


def test_only_the_manager_of_that_weekday_may_approve(world):
    thursday(world)
    for email, status in (("admin@x.test", 403), ("youthmgr@x.test", 403), ("sat.mgr@x.test", 404),
                          ("thu.youth@x.test", 404)):
        r = approve(Client(email), world, THU, "thu_youth", "reinforcement_evening")
        assert r.status_code == status, (email, r.text)
    assert approve(Client("admin@x.test"), world, THU, "thu_youth", "reinforcement_evening").json()["code"] == \
        "exception_scope"
    # The Thursday manager cannot approve on Saturday; the Saturday manager can.
    assert approve(Client("thu.mgr@x.test"), world, SAT, "thu_youth", "morning_evening").status_code in (403, 404)
    assert approve(Client("sat.mgr@x.test"), world, SAT, "thu_youth", "morning_evening").status_code == 201


def test_saturday_morning_and_evening_need_the_saturday_managers_approval(world):
    sat = Client("sat.mgr@x.test")
    b = board(sat, world.day(SAT))
    morning, evening = shift(b, "morning")["slots"][0]["slot_key"], shift(b, "evening")["slots"][0]["slot_key"]
    assert assign(sat, morning, world.uid("mon_vol")).status_code == 201
    r = assign(sat, evening, world.uid("mon_vol"))
    assert r.status_code == 409 and r.json()["pair"] == "morning_evening"
    assert approve(sat, world, SAT, "mon_vol", "morning_evening").status_code == 201
    assert assign(sat, evening, world.uid("mon_vol")).status_code == 201
    assert publish(sat, world.day(SAT)).status_code == 200


def test_friday_morning_and_evening_stay_unrestricted(world):
    c = Client("admin@x.test")
    b = board(c, world.day(FRI))
    assert assign(c, shift(b, "morning")["slots"][0]["slot_key"], world.uid("mon_vol")).status_code == 201
    assert assign(c, shift(b, "evening")["slots"][0]["slot_key"], world.uid("mon_vol")).status_code == 201
