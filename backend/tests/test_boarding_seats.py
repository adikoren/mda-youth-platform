"""D-88: the boarding order (סדר עלייה) decides trainee seats. Saving the order rebuilds every evening and
reinforcement trainee seat from it, top first, within capacity; mentors and youth volunteers keep their seats;
a seated trainee stays on the order."""
from tests.conftest import Client, at
from tests.helpers import assign, board, register, shift
from tests.test_journal import NEXT_THU

NEXT = at("2026-10-19", "21:00")


def mgr():
    return Client("thu.mgr@x.test")


def setup(world, clock, *keys):
    clock.set(NEXT)
    for key in keys:
        assert register(Client(world.users[key].email), world.day(NEXT_THU), evening=True).status_code == 200
    return board(mgr(), world.day(NEXT_THU))


def put_order(world, ev_id, *keys):
    r = mgr().put(f"/api/manage/days/{world.day(NEXT_THU)}/boarding",
                  {"entries": [{"user_id": world.uid(k), "shift_id": ev_id} for k in keys]})
    assert r.status_code == 200, r.text
    return board(mgr(), world.day(NEXT_THU))


def seats(b, kind="evening"):
    return [[p["user_id"] for p in sl["crew"]] for sl in shift(b, kind)["slots"]]


def set_capacity(slot_key, n):
    assert mgr().patch(f"/api/manage/slots/{slot_key}", {"capacity": n}).status_code == 200


def test_order_fills_trainee_seats_top_first_and_keeps_everyone_on_the_order(world, clock):
    b = setup(world, clock, "thu_mentor", "thu_trainee", "thu_trainee2")
    ev = shift(b, "evening")
    a1 = ev["slots"][0]["slot_key"]
    assert assign(mgr(), a1, world.uid("thu_mentor")).status_code == 201
    set_capacity(a1, 2)  # mentor + one trainee
    b = put_order(world, ev["id"], "thu_trainee2", "thu_trainee")
    first = seats(b)[0]
    assert world.uid("thu_mentor") in first and world.uid("thu_trainee2") in first
    assert world.uid("thu_trainee") not in first
    # Both stay on the boarding order; being seated does not remove anyone from it.
    assert [e["user_id"] for e in b["boarding"]] == [world.uid("thu_trainee2"), world.uid("thu_trainee")]


def test_reordering_moves_trainee_seats_and_never_touches_mentors_or_youth(world, clock):
    b = setup(world, clock, "thu_mentor", "thu_youth", "thu_trainee", "thu_trainee2")
    ev = shift(b, "evening")
    a1 = ev["slots"][0]["slot_key"]
    for key in ("thu_mentor", "thu_youth"):
        assert assign(mgr(), a1, world.uid(key)).status_code == 201
    for sl in ev["slots"][1:]:
        assert mgr().post(f"/api/manage/slots/{sl['slot_key']}/cancel").status_code == 200
    set_capacity(a1, 3)
    b = put_order(world, ev["id"], "thu_trainee", "thu_trainee2")
    assert world.uid("thu_trainee") in seats(b)[0] and world.uid("thu_trainee2") not in seats(b)[0]
    b = put_order(world, ev["id"], "thu_trainee2", "thu_trainee")
    first = seats(b)[0]
    assert world.uid("thu_trainee2") in first and world.uid("thu_trainee") not in first
    assert world.uid("thu_mentor") in first and world.uid("thu_youth") in first


def test_order_wins_over_a_manual_trainee_seat(world, clock):
    b = setup(world, clock, "thu_trainee", "thu_trainee2")
    ev = shift(b, "evening")
    a2 = ev["slots"][1]["slot_key"]
    assert assign(mgr(), a2, world.uid("thu_trainee2")).status_code == 201  # placed by hand
    b = put_order(world, ev["id"], "thu_trainee", "thu_trainee2")
    assert world.uid("thu_trainee") in seats(b)[0]   # top of the order takes the first evening ambulance
    assert world.uid("thu_trainee2") in seats(b)[0]  # moved from the hand-placed seat into the first free place


def test_overflow_goes_to_reinforcement_and_the_entry_follows_the_seat(world, clock):
    b = setup(world, clock, "thu_trainee", "thu_trainee2")
    ev = shift(b, "evening")
    for sl in ev["slots"]:
        assert mgr().post(f"/api/manage/slots/{sl['slot_key']}/cancel").status_code == 200
    rf = shift(b, "reinforcement")
    b = put_order(world, ev["id"], "thu_trainee", "thu_trainee2")
    placed = [u for crew in seats(b, "reinforcement") for u in crew]
    assert set(placed) == {world.uid("thu_trainee"), world.uid("thu_trainee2")}
    assert {e["shift_id"] for e in b["boarding"]} == {rf["id"]}
    # Never in both evening and reinforcement.
    assert not [u for crew in seats(b) for u in crew]


def test_a_trainee_not_in_any_pool_stays_on_the_order_without_a_seat(world, clock):
    b = setup(world, clock, "thu_trainee")
    ev = shift(b, "evening")
    b = put_order(world, ev["id"], "thu_trainee", "mon_trainee")  # mon_trainee never registered
    assert world.uid("mon_trainee") in [e["user_id"] for e in b["boarding"]]
    assert all(world.uid("mon_trainee") not in crew for kind in ("evening", "reinforcement") for crew in seats(b, kind))
