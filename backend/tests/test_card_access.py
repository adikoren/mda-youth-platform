"""Card access after the real 60-day purge and after a home-day change (D-98), with temporary day-manager
appointments. The day manager of a volunteer's current home day always sees the card; the volunteer lists a day
manager uses (home-day trainee list, user search) follow the current home day; card notes keep their D-94 rules
(writers and sensitive-note readers: admins and the current home-day manager, permanent or temporary).
Synthetic users only (tests.conftest.world)."""
from sqlalchemy import func, select

from app.registration.models import Registration
from app.scheduling.models import Assignment
from app.scheduling.retention import purge_expired
from tests.conftest import Client, at
from tests.helpers import register
from tests.test_agent_candidates import NEXT, PUB, publish_thu
from tests.test_journal import THU

AFTER_PURGE = at("2026-12-20", "12:00")
SENSITIVE = "Synthetic sensitive note for an access test"
MON_WD = 1


def thu_mgr():
    return Client("thu.mgr@x.test")


def profile(c, world, key):
    return c.get(f"/api/people/{world.uid(key)}")


def trainee_ids(c, **params):
    q = "&".join(f"{k}={v}" for k, v in params.items())
    r = c.get(f"/api/journal/trainees{'?' + q if q else ''}")
    assert r.status_code == 200, r.text
    return {t["id"] for t in r.json()}


def test_home_day_cards_and_lists_survive_a_real_purge(world, db, clock):
    clock.set(PUB)
    assert register(Client("thu.youth@x.test"), world.day(THU), evening=True).status_code == 200
    publish_thu(world, crew=("thu_mentor", "thu_trainee"))
    result = purge_expired(db, AFTER_PURGE)
    assert result["days"] >= 1 and result["registrations"] >= 1
    db.expire_all()
    day_id = world.days[THU].id
    assert db.scalar(select(func.count()).select_from(Registration).where(Registration.activity_day_id == day_id)) == 0
    assert db.scalar(select(func.count()).select_from(Assignment)) == 0
    clock.set(AFTER_PURGE)
    c = thu_mgr()  # a fresh session after the purge date
    # Nothing links these volunteers to a Thursday date any more; the home-day manager still sees their cards.
    for key in ("thu_youth", "thu_mentor", "thu_trainee"):
        r = profile(c, world, key)
        assert r.status_code == 200 and r.json()["home_weekday"] == 4
    assert world.uid("thu_trainee") in trainee_ids(c)
    found = c.get("/api/users/search?q=thu.").json()
    assert world.uid("thu_youth") in {u["id"] for u in found}
    assert all("phone" not in u and "email" not in u for u in found)   # search stays minimal
    # Scope of other managers is unchanged.
    assert profile(Client("sat.mgr@x.test"), world, "thu_youth").status_code == 404
    assert profile(c, world, "mon_vol").status_code == 404


def test_home_day_change_moves_card_access_and_sensitive_notes(world, clock):
    clock.set(NEXT)
    c = thu_mgr()
    r = c.post(f"/api/people/{world.uid('thu_youth')}/card/notes", {"kind": "sensitive", "content": SENSITIVE})
    assert r.status_code == 201, r.text
    assert SENSITIVE in c.get(f"/api/people/{world.uid('thu_youth')}/card").text

    admin = Client("admin@x.test")
    for key in ("thu_youth", "thu_trainee"):
        assert admin.patch(f"/api/admin/users/{world.uid(key)}", {"home_weekday": MON_WD}).status_code == 200
    # The former home-day manager: no card, no notes, not in their trainee list (no retained shared date here).
    assert profile(c, world, "thu_youth").status_code == 404
    old = c.get(f"/api/people/{world.uid('thu_youth')}/card")
    assert old.status_code in (403, 404) and SENSITIVE not in old.text
    assert world.uid("thu_trainee") not in trainee_ids(c)
    # Admin still reads the note; the note itself is unchanged.
    assert SENSITIVE in admin.get(f"/api/people/{world.uid('thu_youth')}/card").text

    # A temporary Monday manager sees Monday volunteers' cards and notes only inside the appointment.
    ym = Client("youthmgr@x.test")
    r = ym.post("/api/day-appointments/temporary", {"user_id": world.uid("thu_mentor"), "weekday": MON_WD,
                                                    "starts": "2026-10-19T22:00", "ends": "2026-10-20T22:00"})
    assert r.status_code == 201, r.text
    mentor = Client("thu.mentor@x.test")
    assert profile(mentor, world, "thu_youth").status_code == 404           # before the start
    clock.set(at("2026-10-20", "09:00"))
    mentor = Client("thu.mentor@x.test")
    assert profile(mentor, world, "thu_youth").status_code == 200
    assert SENSITIVE in mentor.get(f"/api/people/{world.uid('thu_youth')}/card").text   # D-94: acting home-day manager
    assert world.uid("thu_trainee") in trainee_ids(mentor, weekday=MON_WD)
    clock.set(at("2026-10-20", "22:00"))                                      # the end is exclusive
    mentor = Client("thu.mentor@x.test")
    assert profile(mentor, world, "thu_youth").status_code == 404
    after = mentor.get(f"/api/people/{world.uid('thu_youth')}/card")
    assert after.status_code in (403, 404) and SENSITIVE not in after.text
    # Other managers and volunteers never see the sensitive note.
    for who in ("sat.mgr@x.test", "youthmgr@x.test", "thu.trainee@x.test"):
        assert SENSITIVE not in Client(who).get(f"/api/people/{world.uid('thu_youth')}/card").text


def test_a_retained_shared_date_still_shows_the_card_after_a_home_day_change(world, clock):
    """D-98 adds the home-day rule; the existing "registered or seated on a date I manage" rule still applies while
    those rows are retained."""
    clock.set(PUB)
    publish_thu(world, crew=("thu_mentor", "thu_youth"))
    assert Client("admin@x.test").patch(f"/api/admin/users/{world.uid('thu_youth')}",
                                        {"home_weekday": MON_WD}).status_code == 200
    clock.set(NEXT)
    assert profile(thu_mgr(), world, "thu_youth").status_code == 200
