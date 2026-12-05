"""The approved scheduling-proposal flow (D-92): fill vacancies only, and leave every choice between people to the
manager. Code only; no model is called and nothing is ranked.

Scope, from the date (not from the day kind):
    Sunday-Friday   the evening shift alone
    Saturday        morning and evening together, coordinated

What a proposal does:
    1. Reads the working draft (else the live publication) as it is. Every existing seat and every boarding-order
       entry is kept; nothing is moved or removed.
    2. Flags existing seats that break a rule (an unapproved double shift, someone no longer available, an inactive
       account, an ambulance over capacity) without changing them.
    3. Counts the free places in the active ambulances of the target shifts.
    4. Lists the eligible candidates: in the shift's pool (D-20), active, with a level, not already seated there,
       and not blocked by a double-shift rule (D-91; an existing reinforcement seat counts against the evening).
    5. No competition (everyone eligible fits): everyone is placed. Saturday: someone available for both shifts
       goes to the shift with more free places, which is allowed because nobody is left out.
       Competition (more eligible people than places): nobody is placed in that shift; the manager chooses up to
       the number of places from the candidate list. On Saturday, when the two shifts cannot hold everyone, both
       shifts become choices, and a person may be chosen for one of them only (unless approved for both).
    6. Places left free are listed as unfilled; a partial proposal is a normal, ready proposal.

Placement inside a shift is mechanical, not a judgment about people: mentors first, one per ambulance that has no
mentor, then everyone else to the ambulance with the most free places (D-70 ambulance order breaks ties).
The manager reviews, applies (additive, apps/agent/apply.py), edits and publishes by hand."""
import uuid
from dataclasses import dataclass
from datetime import datetime, time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.accounts.models import User
from app.agent.candidates import get_day_candidates, require_agent_access
from app.core.errors import bad_request
from app.core.timeutil import SATURDAY, local_weekday
from app.days.models import ActivityDay, Shift
from app.scheduling.exceptions import PAIR_TEXT, approved_pairs, pair_of
from app.scheduling.liveness import live_assignment, live_boarding
from app.scheduling.models import AmbulanceSlot, Assignment, BoardingEntry
from app.scheduling.pool import people, shift_pools
from app.scheduling.service import current_draft, day_shifts
from app.scheduling.views import capacity_warning

LEVEL_ORDER = {"mentor": 0, "youth": 1, "trainee": 2}


def target_kinds(day: ActivityDay) -> list[str]:
    return ["morning", "evening"] if local_weekday(day.local_date) == SATURDAY else ["evening"]


def relevant_kinds(day: ActivityDay) -> list[str]:
    """Target shifts plus the shifts that can block them (reinforcement blocks a weekday evening)."""
    return ["morning", "evening"] if local_weekday(day.local_date) == SATURDAY else ["reinforcement", "evening"]


@dataclass
class DayState:
    """The schedule as the manager sees it now: the working draft, else the live publication."""
    day: ActivityDay
    shifts: dict[str, Shift]
    version_id: uuid.UUID | None
    slots: list[AmbulanceSlot]
    seats: dict[uuid.UUID, dict[uuid.UUID, list[uuid.UUID]]]  # shift id -> slot key -> user ids
    seated_kinds: dict[uuid.UUID, set[str]]                    # user id -> shift kinds seated on this date
    boarding: list[tuple[uuid.UUID, str, int]]                 # (user, shift kind, position)
    pools: dict[uuid.UUID, dict]
    approvals: set[tuple[uuid.UUID, str]]
    users: dict[uuid.UUID, User]
    info: dict


def load_state(db: Session, day: ActivityDay) -> DayState:
    shifts = {s.kind: s for s in day_shifts(db, day.id)}
    kind_of = {s.id: s.kind for s in shifts.values()}
    draft = current_draft(db, day.id)
    version_id = draft.id if draft else day.latest_published_version_id
    slots, seats, seated_kinds, boarding = [], {s.id: {} for s in shifts.values()}, {}, []
    if version_id is not None:
        slots = list(db.scalars(select(AmbulanceSlot).where(AmbulanceSlot.version_id == version_id)
                                .order_by(AmbulanceSlot.ordinal)))
        key_of = {sl.id: sl.slot_key for sl in slots}
        for a in db.scalars(select(Assignment).where(Assignment.version_id == version_id, live_assignment())):
            seats[a.shift_id].setdefault(key_of[a.slot_id], []).append(a.user_id)
            seated_kinds.setdefault(a.user_id, set()).add(kind_of[a.shift_id])
        for b in db.scalars(select(BoardingEntry).where(BoardingEntry.version_id == version_id,
                                                        live_boarding(BoardingEntry)).order_by(BoardingEntry.position)):
            boarding.append((b.user_id, kind_of[b.shift_id], b.position))
    for per_slot in seats.values():
        for users in per_slot.values():
            users.sort(key=str)
    pools = shift_pools(db, day, list(shifts.values()))
    wanted = {u for p in pools.values() for u in p} | set(seated_kinds) | {b[0] for b in boarding} \
        | {sl.operator_user_id for sl in slots if sl.operator_user_id}
    users = {u.id: u for u in db.scalars(select(User).where(User.id.in_(wanted)))} if wanted else {}
    return DayState(day, shifts, version_id, slots, seats, seated_kinds, boarding, pools,
                    approved_pairs(db, day.id), users, people(db, set(users)))


# ---------------- fingerprint: what the plan depended on ----------------

def fingerprint(state: DayState) -> dict:
    """Everything a fill proposal depends on, as plain sorted lists, for the target shifts and the shifts that can
    block them. Apply recomputes it and refuses when anything differs (D-92)."""
    kinds = [k for k in relevant_kinds(state.day) if k in state.shifts]
    ids = {state.shifts[k].id: k for k in kinds}
    involved = set()
    seats = []
    for sid, kind in ids.items():
        for key, users in state.seats[sid].items():
            for u in users:
                seats.append([kind, str(key), str(u)])
                involved.add(u)
    pools = []
    for sid, kind in ids.items():
        for u, e in state.pools[sid].items():
            pools.append([kind, str(u), e.source])
            involved.add(u)
    slots = [[ids[sl.shift_id], str(sl.slot_key), sl.capacity, sl.status, str(sl.operator_user_id or "")]
             for sl in state.slots if sl.shift_id in ids]
    boarding = [[str(u), k, p] for u, k, p in state.boarding]
    approvals = [[str(u), p] for u, p in state.approvals]
    persons = [[str(u), state.users[u].status, (state.info.get(u).level if state.info.get(u) else None)]
               for u in involved if u in state.users]
    return {"seats": sorted(seats), "pools": sorted(pools), "ambulances": sorted(slots),
            "boarding": sorted(boarding), "approvals": sorted(approvals), "people": sorted(persons, key=str)}


FINGERPRINT_TEXT = {
    "seats": "השיבוצים בטיוטה",
    "pools": "רשימת הנרשמים והזמינים",
    "ambulances": "האמבולנסים או מספר המקומות",
    "boarding": "סדר העלייה",
    "approvals": "אישורי החריגה",
    "people": "פרטי מתנדבים (רמה או סטטוס)",
}


def changed_parts(old: dict | None, new: dict) -> list[str]:
    if not old:
        return list(new)
    return [k for k in new if old.get(k) != new[k]]


# ---------------- placement ----------------

def ambulance_order(state: DayState, shift: Shift) -> list[AmbulanceSlot]:
    """D-70: regular ambulances by number, then ambulances with an operating volunteer by start time."""
    active = [sl for sl in state.slots if sl.shift_id == shift.id and sl.status == "active"]
    return sorted(active, key=lambda sl: (sl.operator_user_id is not None,
                                          sl.operator_start or time.min if sl.operator_user_id else time.min,
                                          sl.ordinal))


def level_of(state: DayState, user_id: uuid.UUID | None) -> str | None:
    p = state.info.get(user_id) if user_id else None
    return p.level if p else None


def place(state: DayState, shift: Shift, newcomers: list[uuid.UUID]) -> tuple[list[dict], list[dict]]:
    """Seat everyone in `newcomers` in the free places of the shift (the caller made sure they fit). Returns
    (placements, unfilled). Existing seats are never touched."""
    ambs = ambulance_order(state, shift)
    seated = {sl.slot_key: list(state.seats[shift.id].get(sl.slot_key, [])) for sl in ambs}
    free = {sl.slot_key: max(0, sl.capacity - len(seated[sl.slot_key])) for sl in ambs}
    has_mentor = {sl.slot_key: any(level_of(state, u) == "mentor" for u in seated[sl.slot_key])
                  or level_of(state, sl.operator_user_id) == "mentor" for sl in ambs}
    name = {u: (state.info[u].full_name if u in state.info else "") for u in newcomers}
    queue = sorted(newcomers, key=lambda u: (LEVEL_ORDER.get(level_of(state, u), 3), name[u], str(u)))
    placements = []
    rest = []
    for u in queue:
        if level_of(state, u) == "mentor":
            target = next((sl.slot_key for sl in ambs if free[sl.slot_key] > 0 and not has_mentor[sl.slot_key]), None)
            if target is not None:
                has_mentor[target] = True
                free[target] -= 1
                placements.append({"slot_key": str(target), "user_id": str(u)})
                continue
        rest.append(u)
    for u in rest:
        best = max(ambs, key=lambda sl: (free[sl.slot_key], -ambs.index(sl)), default=None)
        if best is None or free[best.slot_key] <= 0:
            continue  # cannot happen when the caller checked the count; never over-fill
        free[best.slot_key] -= 1
        placements.append({"slot_key": str(best.slot_key), "user_id": str(u)})
    unfilled = [{"slot_key": str(k), "places": n} for k, n in free.items() if n > 0]
    return placements, unfilled


def mentor_warnings(state: DayState, shift: Shift, placements: list[dict]) -> list[dict]:
    """Soft: an ambulance that will have a trainee and no mentor."""
    out = []
    crew = {sl.slot_key: list(state.seats[shift.id].get(sl.slot_key, [])) for sl in ambulance_order(state, shift)}
    for p in placements:
        crew.setdefault(uuid.UUID(p["slot_key"]), []).append(uuid.UUID(p["user_id"]))
    for sl in ambulance_order(state, shift):
        members = crew.get(sl.slot_key, [])
        levels = {level_of(state, u) for u in members} | {level_of(state, sl.operator_user_id)}
        if "trainee" in levels and "mentor" not in levels:
            out.append({"code": "trainee_without_mentor", "shift": shift.kind, "slot_key": str(sl.slot_key),
                        "message": "חניך/ה באמבולנס ללא חונך/ת"})
    return out


# ---------------- eligibility, flags ----------------

def blocking_pair(state: DayState, user_id: uuid.UUID, kind: str) -> str | None:
    """The unapproved restricted pair that a seat in `kind` would form with this person's existing seats."""
    for other in state.seated_kinds.get(user_id, set()) - {kind}:
        pair = pair_of(state.day, kind, other)
        if pair and (user_id, pair) not in state.approvals:
            return pair
    return None


def eligibility(state: DayState, shift: Shift) -> tuple[list[uuid.UUID], list[dict]]:
    eligible, excluded = [], []
    seated_here = {u for users in state.seats[shift.id].values() for u in users}
    for u in sorted(state.pools[shift.id], key=str):
        if u in seated_here:
            continue
        user, info = state.users.get(u), state.info.get(u)
        if user is None or user.status != "active":
            excluded.append({"user_id": str(u), "code": "inactive", "message": "החשבון אינו פעיל"})
            continue
        if info is None or info.level is None:
            excluded.append({"user_id": str(u), "code": "no_level", "message": "למתנדב לא הוגדרה רמה"})
            continue
        pair = blocking_pair(state, u, shift.kind)
        if pair:
            excluded.append({"user_id": str(u), "code": "double_shift_needs_approval", "pair": pair,
                             "message": PAIR_TEXT[pair]})
            continue
        eligible.append(u)
    return eligible, excluded


def existing_flags(state: DayState, kinds: list[str]) -> list[dict]:
    """Rule problems in the existing seats of the target shifts. Reported only; never changed."""
    flags = []
    for kind in kinds:
        shift = state.shifts[kind]
        for sl in [s for s in state.slots if s.shift_id == shift.id]:
            users = state.seats[shift.id].get(sl.slot_key, [])
            warning = capacity_warning(sl.capacity, len(users)) if sl.status == "active" else None
            if warning:
                flags.append({"code": "over_capacity", "shift": kind, "slot_key": str(sl.slot_key), "message": warning})
            for u in users:
                user = state.users.get(u)
                if user is None or user.status != "active":
                    flags.append({"code": "inactive", "shift": kind, "slot_key": str(sl.slot_key), "user_id": str(u),
                                  "message": "משובץ/ת חשבון שאינו פעיל"})
                if u not in state.pools[shift.id]:
                    flags.append({"code": "not_in_pool", "shift": kind, "slot_key": str(sl.slot_key),
                                  "user_id": str(u), "message": "משובץ/ת אך אינו/ה ברשימת הזמינים למשמרת"})
                pair = blocking_pair(state, u, kind)
                if pair and not any(f["code"] == "double_shift_needs_approval" and f["user_id"] == str(u)
                                    for f in flags):
                    flags.append({"code": "double_shift_needs_approval", "shift": kind, "slot_key": str(sl.slot_key),
                                  "user_id": str(u), "pair": pair, "message": PAIR_TEXT[pair]})
    return flags


# ---------------- the plan ----------------

def build_plan(db: Session, actor: Actor, day: ActivityDay, now: datetime) -> tuple[dict, dict]:
    """(payload, fingerprint) for a fill proposal of this date. Read-only."""
    require_agent_access(actor, day)
    state = load_state(db, day)
    kinds = [k for k in target_kinds(day) if k in state.shifts]
    if "evening" not in kinds:
        raise bad_request("no_evening_shift", "אין משמרת ערב בתאריך זה")
    mode = "saturday" if len(kinds) == 2 else "weekday_evening"

    shifts_out, warnings = {}, []
    eligible: dict[str, list[uuid.UUID]] = {}
    for kind in kinds:
        shift = state.shifts[kind]
        el, excluded = eligibility(state, shift)
        eligible[kind] = el
        ambs = ambulance_order(state, shift)
        vacancies = sum(max(0, sl.capacity - len(state.seats[shift.id].get(sl.slot_key, []))) for sl in ambs)
        shifts_out[kind] = {
            "kind": kind, "shift_id": str(shift.id), "vacancies": vacancies,
            "ambulances": [{"slot_key": str(sl.slot_key), "ordinal": sl.ordinal, "capacity": sl.capacity,
                            "status": sl.status, "operator": str(sl.operator_user_id) if sl.operator_user_id else None,
                            "seated": [str(u) for u in state.seats[shift.id].get(sl.slot_key, [])]}
                           for sl in [s for s in state.slots if s.shift_id == shift.id]],
            "eligible": [str(u) for u in el], "excluded": excluded,
            "choice": None, "placements": [], "unfilled": []}

    def fill_all(assign: dict[str, list[uuid.UUID]]) -> None:
        for kind, newcomers in assign.items():
            placements, unfilled = place(state, state.shifts[kind], newcomers)
            shifts_out[kind]["placements"] = [{**p, "source": "fill"} for p in placements]
            shifts_out[kind]["unfilled"] = unfilled

    def open_choice(kind: str) -> None:
        s = shifts_out[kind]
        s["choice"] = {"places": s["vacancies"], "candidates": [str(u) for u in eligible[kind]], "selected": None}
        _, s["unfilled"] = place(state, state.shifts[kind], [])

    if mode == "weekday_evening":
        s = shifts_out["evening"]
        if len(eligible["evening"]) > s["vacancies"] > 0:
            open_choice("evening")
        else:
            fill_all({"evening": eligible["evening"] if s["vacancies"] else []})
    else:
        vm, ve = shifts_out["morning"]["vacancies"], shifts_out["evening"]["vacancies"]
        em, ee = set(eligible["morning"]), set(eligible["evening"])
        both_ok = {u for u in em & ee if (u, "morning_evening") in state.approvals}
        flexible = (em & ee) - both_ok
        only_m, only_e = em - flexible, ee - flexible
        if len(only_m) <= vm and len(only_e) <= ve and len(only_m) + len(only_e) + len(flexible) <= vm + ve:
            to_m, to_e = sorted(only_m, key=str), sorted(only_e, key=str)
            for u in sorted(flexible, key=lambda x: (state.info[x].full_name if x in state.info else "", str(x))):
                if ve - len(to_e) >= vm - len(to_m):
                    to_e.append(u)
                else:
                    to_m.append(u)
            fill_all({"morning": to_m, "evening": to_e})
        else:
            for kind in kinds:
                if shifts_out[kind]["vacancies"] > 0 and eligible[kind]:
                    open_choice(kind)
                else:
                    fill_all({kind: []})

    for kind in kinds:
        warnings += mentor_warnings(state, state.shifts[kind], shifts_out[kind]["placements"])

    payload = {
        "version": 2, "mode": mode, "date": day.local_date.isoformat(),
        "shifts": [shifts_out[k] for k in kinds],
        "flags": existing_flags(state, kinds),
        "warnings": warnings,
        "boarding": [{"user_id": str(u), "shift": k, "position": p} for u, k, p in state.boarding],
        "people": people_facts(db, actor, day, state, now),
    }
    return payload, fingerprint(state)


def people_facts(db: Session, actor: Actor, day: ActivityDay, state: DayState, now: datetime) -> dict:
    """Facts the manager sees next to each name (reusing the Step 1 candidate facts, D-85)."""
    facts = get_day_candidates(db, actor, day.id, now)
    by_uid = {str(uid): facts.payload["people"][sid] for sid, uid in facts.ids.items()}
    source, arrival = {}, {}
    for shift in state.shifts.values():
        for u, e in state.pools[shift.id].items():
            source.setdefault(str(u), {})[shift.kind] = "self" if e.self_available or e.via_evening else "manager_added"
            if e.arrival_time is not None:
                arrival.setdefault(str(u), {})[shift.kind] = e.arrival_time.strftime("%H:%M")
    out = {}
    for u, info in state.info.items():
        f = by_uid.get(str(u), {})
        out[str(u)] = {"name": info.full_name, "level": info.level,
                       "days_since_last_shift": f.get("days_since_last_shift"), "ride_count": f.get("ride_count"),
                       "alerts": f.get("alerts", []), "source": source.get(str(u), {}),
                       "arrival": arrival.get(str(u), {})}
    return out


# ---------------- manager choices ----------------

def pending_choices(payload: dict) -> list[str]:
    return [s["kind"] for s in payload.get("shifts", []) if s.get("choice") and s["choice"]["selected"] is None]


def choose(db: Session, payload: dict, day: ActivityDay, kind: str, user_ids: list[uuid.UUID]) -> dict:
    """The manager's selection for one contested shift. Returns the updated payload (placements recomputed)."""
    from app.core.errors import conflict
    shift_out = next((s for s in payload["shifts"] if s["kind"] == kind), None)
    if shift_out is None or not shift_out.get("choice"):
        raise bad_request("no_choice", "אין בחירה פתוחה במשמרת זו")
    choice = shift_out["choice"]
    picked = [str(u) for u in user_ids]
    if len(set(picked)) != len(picked):
        raise bad_request("duplicate_choice", "אותו אדם נבחר פעמיים")
    if any(u not in choice["candidates"] for u in picked):
        raise bad_request("not_a_candidate", "ניתן לבחור רק מתוך רשימת המועמדים")
    if len(picked) > choice["places"]:
        raise bad_request("too_many_chosen", f"ניתן לבחור עד {choice['places']} מתנדבים")
    state = load_state(db, day)
    for other in payload["shifts"]:
        if other["kind"] == kind:
            continue
        taken = set(other["choice"]["selected"] or []) if other.get("choice") else set()
        taken |= {p["user_id"] for p in other["placements"]}
        for u in picked:
            pair = pair_of(day, kind, other["kind"])
            if u in taken and pair and (uuid.UUID(u), pair) not in state.approvals:
                raise conflict("double_shift_needs_approval", PAIR_TEXT[pair], {"pair": pair, "user_id": u})
    placements, unfilled = place(state, state.shifts[kind], [uuid.UUID(u) for u in picked])
    choice["selected"] = picked
    shift_out["placements"] = [{**p, "source": "choice"} for p in placements]
    shift_out["unfilled"] = unfilled
    payload["warnings"] = [w for w in payload["warnings"] if w["shift"] != kind] + \
        mentor_warnings(state, state.shifts[kind], placements)
    return payload
