"""Personal calendar read model (GET /api/me/calendar, GET /api/me/shifts).

The calendar and the upcoming list come from one service function, so the status rules are tested through both.
Rules under test: review §9 (cell lifecycle, personal icon) and §10.2 (upcoming list per shift).
"""
from datetime import timedelta

from app.calendar import service
from app.scheduling.retention import purge_expired
from tests.conftest import Client, at
from tests.helpers import assign, board, publish, register, shift
from tests.test_cancellation import BEFORE_PUBLICATION, THU, cancel, evening_row, publish_with

SAT = "2026-10-17"
THU_DATE = "2026-10-15"


def cal(email: str, start: str, end: str) -> dict:
    r = Client(email).get(f"/api/me/calendar?from={start}&to={end}")
    assert r.status_code == 200, r.text
    return r.json()


def day_of(body: dict, date: str) -> dict:
    return next(d for d in body["days"] if d["date"] == date)


def upcoming(email: str) -> list[dict]:
    r = Client(email).get("/api/me/shifts")
    assert r.status_code == 200, r.text
    return r.json()["items"]


def items_on(items: list[dict], date: str) -> list[dict]:
    return [i for i in items if i["date"] == date]


def test_relevance_is_personal_and_excludes_unrelated_weekdays(world, db, clock):
    clock.set(at("2026-10-11", "09:00"))
    body = cal("thu.youth@x.test", "2026-10-01", "2026-10-31")
    dates = {d["date"] for d in body["days"]}
    assert THU_DATE in dates                 # home weekday Thursday
    assert "2026-10-17" in dates            # Saturday: every active volunteer with a level
    assert body["scope"] == "personal"

    other = cal("mon.vol@x.test", "2026-10-01", "2026-10-31")
    other_dates = {d["date"] for d in other["days"]}
    assert THU_DATE not in other_dates       # Monday volunteer: no Thursday relevance
    assert "2026-10-17" in other_dates
    text = str(body)
    assert "mon.vol" not in text and "thu.mentor" not in text   # no other person's data


def test_lifecycle_open_then_closed_then_published(world, db, clock):
    clock.set(at("2026-10-11", "09:00"))            # Thursday window open (opens Oct 10 20:00, closes Oct 13 18:00)
    assert register(Client("thu.youth@x.test"), world.day(THU), evening=True).status_code == 200
    day = day_of(cal("thu.youth@x.test", "2026-10-15", "2026-10-15"), THU_DATE)
    assert day["lifecycle"] == "open" and day["personal"] == "registered_pending"
    item = items_on(upcoming("thu.youth@x.test"), THU_DATE)
    assert [i["status"] for i in item] == ["registration_open"]

    clock.set(at("2026-10-14", "09:00"))            # closed, not yet published
    day = day_of(cal("thu.youth@x.test", "2026-10-15", "2026-10-15"), THU_DATE)
    assert day["lifecycle"] == "closed_awaiting" and day["personal"] == "registered_pending"
    assert [i["status"] for i in items_on(upcoming("thu.youth@x.test"), THU_DATE)] == ["awaiting_assignment"]


def test_publication_without_assignment_excludes_the_registration_from_the_list(world, db, clock):
    clock.set(at(BEFORE_PUBLICATION, "21:00"))
    publish_with(world, ["thu_trainee", "thu_youth"])    # the trainee is assigned, the youth only registered
    day = day_of(cal("thu.youth@x.test", "2026-10-15", "2026-10-15"), THU_DATE)
    assert day["lifecycle"] == "published"
    assert day["personal"] == "registered_not_assigned"  # the neutral X
    assert items_on(upcoming("thu.youth@x.test"), THU_DATE) == []


def test_assignment_is_listed_and_shown_as_assigned(world, db, clock):
    clock.set(at(BEFORE_PUBLICATION, "21:00"))
    publish_with(world, ["thu_youth"])
    day = day_of(cal("thu.youth@x.test", "2026-10-15", "2026-10-15"), THU_DATE)
    assert day["personal"] == "assigned"
    evening = next(s for s in day["shifts"] if s["kind"] == "evening")
    assert evening["assignment"] is not None
    items = items_on(upcoming("thu.youth@x.test"), THU_DATE)
    assert len(items) == 1 and items[0]["status"] == "assigned" and items[0]["shift_kind"] == "evening"


def test_upcoming_list_is_not_limited_to_the_calendar_range(world, db, clock):
    clock.set(at(BEFORE_PUBLICATION, "21:00"))
    publish_with(world, ["thu_youth"])
    body = cal("thu.youth@x.test", "2026-10-01", "2026-10-05")     # the assignment is outside this range
    assert body["days"] == []
    assert [i["date"] for i in upcoming("thu.youth@x.test")] == [THU_DATE]


def test_same_date_lists_only_the_assigned_shift(world, db, clock):
    clock.set(at("2026-10-13", "10:00"))             # Saturday window open
    assert register(Client("thu.youth@x.test"), world.day(SAT), morning=True, evening=True).status_code == 200
    mgr = Client("sat.mgr@x.test")
    b = board(mgr, world.day(SAT))
    assert assign(mgr, shift(b, "morning")["slots"][0]["slot_key"], str(world.uid("thu_youth"))).status_code in (200, 201)
    assert publish(mgr, world.day(SAT)).status_code == 200

    items = items_on(upcoming("thu.youth@x.test"), SAT)
    assert [(i["shift_kind"], i["status"]) for i in items] == [("morning", "assigned")]
    day = day_of(cal("thu.youth@x.test", SAT, SAT), SAT)
    assert day["personal"] == "assigned"
    kinds = {s["kind"]: s for s in day["shifts"]}
    assert kinds["morning"]["assignment"] is not None and kinds["evening"]["assignment"] is None


def test_draft_assignment_is_invisible_until_publication(world, db, clock):
    clock.set(at("2026-10-11", "09:00"))
    assert register(Client("thu.youth@x.test"), world.day(THU), evening=True).status_code == 200
    mgr = Client("thu.mgr@x.test")
    b = board(mgr, world.day(THU))
    assign(mgr, shift(b, "evening")["slots"][0]["slot_key"], str(world.uid("thu_youth")))   # draft only
    day = day_of(cal("thu.youth@x.test", THU_DATE, THU_DATE), THU_DATE)
    assert day["personal"] == "registered_pending"
    assert all(s["assignment"] is None for s in day["shifts"])
    assert [i["status"] for i in items_on(upcoming("thu.youth@x.test"), THU_DATE)] == ["registration_open"]


def test_cancelled_assignment_leaves_the_list(world, db, clock):
    clock.set(at(BEFORE_PUBLICATION, "21:00"))
    publish_with(world, ["thu_youth"])
    assert cancel(Client("thu.youth@x.test"), evening_row(db).id).status_code == 200
    assert items_on(upcoming("thu.youth@x.test"), THU_DATE) == []
    assert day_of(cal("thu.youth@x.test", THU_DATE, THU_DATE), THU_DATE)["personal"] != "assigned"


def test_ended_shift_leaves_the_upcoming_list_but_stays_in_the_calendar(world, db, clock):
    clock.set(at(BEFORE_PUBLICATION, "21:00"))
    publish_with(world, ["thu_youth"])
    clock.set(at(THU_DATE, "23:30"))                  # the evening ended at 23:00
    assert items_on(upcoming("thu.youth@x.test"), THU_DATE) == []
    day = day_of(cal("thu.youth@x.test", THU_DATE, THU_DATE), THU_DATE)
    assert day["personal"] == "assigned"


def test_purged_date_never_reads_as_not_assigned(world, db, clock):
    clock.set(at(BEFORE_PUBLICATION, "21:00"))
    publish_with(world, ["thu_youth"])
    clock.set(at(THU_DATE, "23:30") + timedelta(days=61))
    purge_expired(db, clock.now())
    day = day_of(cal("thu.youth@x.test", THU_DATE, THU_DATE), THU_DATE)
    assert day["publication"] == {"published": True, "purged": True, "revision": day["publication"]["revision"]}
    assert day["personal"] == "outcome_unavailable"
    assert day["lifecycle"] == "published_archived"


def test_admin_sees_every_date_and_only_their_own_rows(world, db, clock):
    clock.set(at(BEFORE_PUBLICATION, "21:00"))
    publish_with(world, ["thu_youth"])
    body = cal("admin@x.test", "2026-10-14", "2026-10-14")
    assert body["scope"] == "all_dates"
    assert [d["date"] for d in body["days"]] == ["2026-10-14"]
    text = str(body)
    assert str(world.uid("thu_youth")) not in text
    thursday = day_of(cal("admin@x.test", THU_DATE, THU_DATE), THU_DATE)
    assert thursday["lifecycle"] == "published"
    assert thursday["personal"] == "none"
    assert all(s["assignment"] is None for s in thursday["shifts"])


def test_range_is_validated(world, db, clock):
    clock.set(at("2026-10-11", "09:00"))
    for query in ("from=2026-10-20&to=2026-10-10", "from=2026-01-01&to=2026-03-10", "from=2026-13-01&to=2026-13-02", "from=9999-12-01"):
        r = Client("thu.youth@x.test").get(f"/api/me/calendar?{query}")
        assert r.status_code == 400 and r.json()["code"] == "calendar_range_invalid", (query, r.text)


def test_default_range_is_the_current_local_month(world, db, clock):
    clock.set(at("2026-10-11", "09:00"))
    r = Client("thu.youth@x.test").get("/api/me/calendar")
    assert r.status_code == 200
    assert r.json()["from"] == "2026-10-01" and r.json()["to"] == "2026-10-31"


def test_cell_and_status_rules_are_pure():
    assert service.cell_lifecycle(published=True, purged=False, window="open", any_open=True) == "published"
    assert service.cell_lifecycle(published=False, purged=False, window="not_open", any_open=False) == "not_open"
    assert service.cell_lifecycle(published=False, purged=False, window="open", any_open=False) == "none"
    assert service.cell_lifecycle(published=False, purged=False, window="ended", any_open=False) == "ended_unpublished"
    assert service.personal_status(published=True, purged=True, shifts=[]) == "outcome_unavailable"
