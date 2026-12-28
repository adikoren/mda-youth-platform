"""Scheduling proposals (D-92, D-93, D-95, D-96): fill the free places of one date, with the agent deciding between
people where that is a judgment, and code deciding everything that is a rule. The manager reviews, applies to the
draft, edits and publishes by hand. Repairs (app/agent/repair.py) reuse the same engine (fill_free_places).

Scope, from the date (not from the day kind):
    Sunday-Friday   the evening shift alone (an existing reinforcement seat still blocks the evening, D-91)
    Saturday        morning and evening together, coordinated

What a fill proposal does:
    1. Reads the working draft (else the live publication) as it is. Every existing seat and every boarding-order
       entry is kept; nothing is moved or removed.
    2. Flags existing seats that break a rule, without changing them.
    3. Lists the eligible candidates (pool, active, level, double-shift approvals) and the free places per ambulance;
       seats locked from an earlier version are re-checked (a lock that no longer holds is a conflict, never dropped).
    4. If people compete for places, or active card guidance could pair a mentor with a trainee, the agent proposes
       who takes which free place and why (app/agent/selection.py). Otherwise placement is mechanical (everyone fits).
       There is no level priority: D-70's mentor → youth → trainee is the order of positions inside an ambulance.
    5. Evening trainees are appended to the boarding order (visible in the diff) and take free places by the D-88
       rule (existing unseated entries first), so nothing is re-seated later out of sight.
    6. Every decision gets a grounded explanation (app/agent/explain.py); unfilled places say why.
The proposal is a diff against the schedule as it is: before/after per ambulance and a list of changes."""
import uuid
from dataclasses import dataclass
from datetime import datetime, time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access.context import Actor
from app.accounts.models import User
from app.agent.candidates import get_day_candidates, require_agent_access
from app.agent.explain import rule
from app.core.errors import bad_request
from app.core.timeutil import SATURDAY, local_weekday
from app.days.models import ActivityDay, Shift
from app.scheduling.exceptions import PAIR_TEXT, approved_pairs, pair_of
from app.scheduling.liveness import live_assignment, live_boarding
from app.scheduling.models import AmbulanceSlot, Assignment, BoardingEntry
from app.scheduling.pool import people, shift_pools
from app.scheduling.service import current_draft, day_shifts
from app.scheduling.views import capacity_warning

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

UNFILLED_TEXT = {
    "no_candidates": "אין עוד מועמדים זמינים למקומות הפנויים",
    "agent_unavailable": "הסוכן לא בחר בין המועמדים; המקומות נשארו פנויים לבחירת המנהל/ת",
    "level_or_rule": "המקומות נשארו פנויים",
}

AGENT_TEXT = {
    "agent_off": "הסוכן אינו מופעל בשרת",
    "refused": "המודל סירב לבנות הצעה",
    "invalid_answer": "תשובת הסוכן לא עברה את הבדיקות גם אחרי שלושה ניסיונות",
    "rate_limited": "שירות המודל עמוס כרגע",
    "api_error": "שגיאה בשירות המודל",
    "api_unreachable": "אין חיבור לשירות המודל",
    "truncated": "תשובת המודל נקטעה לפני הסוף",
    "no_answer": "המודל לא החזיר תשובה",
    "bad_json": "תשובת המודל לא הייתה במבנה הנדרש",
}


def _short_key(sid: str) -> tuple:
    return "myt".index(sid[0]), int(sid[1:])


# ---------------- the shared engine: who takes the free places ----------------

@dataclass
class Filled:
    """The result of filling free places, in user ids and slot keys."""
    placements: dict[str, list[dict]]          # kind -> [{"slot_key", "user_id", "source"}]
    boarding_additions: list[dict]             # [{"user_id", "shift": "evening"}] in order
    explanations: list[dict]
    unfilled: dict[str, list[dict]]
    unfilled_reason: dict[str, str | None]
    excluded: dict[str, list[dict]]
    eligible: dict[str, list[uuid.UUID]]
    conflicts: list[dict]
    agent: dict | None                         # what reached the model and how it answered


def free_places(state: DayState, shift: Shift, pinned: list[tuple[uuid.UUID, uuid.UUID]]) -> dict[uuid.UUID, int]:
    out = {}
    for sl in ambulance_order(state, shift):
        taken = len(state.seats[shift.id].get(sl.slot_key, [])) + sum(1 for _, k in pinned if k == sl.slot_key)
        out[sl.slot_key] = max(0, sl.capacity - taken)
    return out


def _has_mentor(state: DayState, shift: Shift, extra: dict[uuid.UUID, list[uuid.UUID]]) -> dict[uuid.UUID, bool]:
    return {sl.slot_key: any(level_of(state, u) == "mentor"
                             for u in state.seats[shift.id].get(sl.slot_key, []) + extra.get(sl.slot_key, []))
            or level_of(state, sl.operator_user_id) == "mentor" for sl in ambulance_order(state, shift)}


def mechanical(state: DayState, shift: Shift, people_: list[uuid.UUID], free: dict[uuid.UUID, int],
               extra: dict[uuid.UUID, list[uuid.UUID]]) -> list[dict]:
    """Everyone in `people_` fits (the caller checked). Where they sit is mechanical, not a judgment about people:
    a mentor to an ambulance without one, otherwise the ambulance with the most free places (D-70 order on ties)."""
    ambs = ambulance_order(state, shift)
    has_mentor = _has_mentor(state, shift, extra)
    name = {u: (state.info[u].full_name if u in state.info else "") for u in people_}
    out = []
    for u in sorted(people_, key=lambda x: (level_of(state, x) != "mentor", name[x], str(x))):
        target = None
        if level_of(state, u) == "mentor":
            target = next((sl.slot_key for sl in ambs if free[sl.slot_key] > 0 and not has_mentor[sl.slot_key]), None)
        if target is None:
            best = max(ambs, key=lambda sl: (free[sl.slot_key], -ambs.index(sl)), default=None)
            target = best.slot_key if best is not None and free[best.slot_key] > 0 else None
        if target is None:
            continue
        free[target] -= 1
        if level_of(state, u) == "mentor":
            has_mentor[target] = True
        out.append({"slot_key": str(target), "user_id": str(u)})
    return out


def land(state: DayState, shift: Shift, order: list[uuid.UUID], free: dict[uuid.UUID, int]) -> dict[uuid.UUID, uuid.UUID]:
    """D-88 for free places: down the order, the first ambulance (D-88/D-70 order) with a free place."""
    landed = {}
    for u in order:
        key = next((sl.slot_key for sl in ambulance_order(state, shift) if free.get(sl.slot_key, 0) > 0), None)
        if key is None:
            continue
        landed[u] = key
        free[key] -= 1
    return landed


def eligibility_and_locks(state: DayState, kinds: list[str], locks: list[dict] | None):
    """Step 1 of every fill: who may be placed (pool, active, level, double-shift approvals) and which locks from an
    earlier version still hold. A lock that no longer holds is a conflict for the manager, never silently dropped.
    Returns (eligible, excluded, explanations, conflicts, pinned seats per kind, pinned boarding entries)."""
    explanations, conflicts = [], []
    eligible, excluded = {}, {}
    for kind in kinds:
        eligible[kind], excluded[kind] = eligibility(state, state.shifts[kind])
        for x in excluded[kind]:
            code = {"double_shift_needs_approval": "excluded_double_shift", "inactive": "excluded_inactive",
                    "no_level": "excluded_no_level"}[x["code"]]
            explanations.append(rule(x["user_id"], kind, "excluded", [code]))

    # Locks from an earlier version: proposed seats and boarding entries that must stay. Checked again; a lock that
    # no longer holds is a conflict for the manager, never silently dropped or bent.
    pinned: dict[str, list[tuple[uuid.UUID, uuid.UUID]]] = {k: [] for k in kinds}
    boarding_pins: list[uuid.UUID] = []
    on_order = {u for u, k, _ in state.boarding}
    for lock in locks or []:
        kind, u = lock.get("shift"), uuid.UUID(lock["user_id"])
        ok = kind in kinds and u in eligible[kind]
        if lock.get("boarding"):
            ok = ok and kind == "evening" and level_of(state, u) == "trainee" and u not in on_order
            if ok:
                boarding_pins.append(u)
        else:
            slot = next((sl for sl in ambulance_order(state, state.shifts[kind])
                         if str(sl.slot_key) == lock.get("slot_key")), None) if kind in kinds else None
            ok = ok and slot is not None and free_places(state, state.shifts[kind], pinned[kind]).get(slot.slot_key, 0) > 0 \
                and not (kind == "evening" and level_of(state, u) == "trainee")
            if ok:
                pinned[kind].append((u, slot.slot_key))
        if ok:
            for k in kinds:
                if u in eligible[k] and (k == kind or (u, "morning_evening") not in state.approvals):
                    eligible[k].remove(u)
            explanations.append(rule(u, kind, "boarding" if lock.get("boarding") else "assigned", ["locked"],
                                     slot_key=lock.get("slot_key")))
        else:
            conflicts.append({"code": "lock_invalid", "user_id": str(u), "shift": kind, "slot_key": lock.get("slot_key"),
                              "message": RULE_TEXT_LOCK})
            explanations.append(rule(u, kind, "conflict", ["lock_invalid"], slot_key=lock.get("slot_key")))

    return eligible, excluded, explanations, conflicts, pinned, boarding_pins


def fill_free_places(db: Session, actor: Actor, day: ActivityDay, state: DayState, kinds: list[str], now: datetime,
                     llm_factory=None, circumstances: str | None = None, feedback: str | None = None,
                     locks: list[dict] | None = None, previous: dict | None = None,
                     rejected: list[dict] | None = None) -> Filled:
    eligible, excluded, explanations, conflicts, pinned, boarding_pins = eligibility_and_locks(state, kinds, locks)
    # D-103: in the review loop's fallback (no model), someone the manager rejected (a seat, or a boarding entry) is
    # left out of that shift for this round, so the code engine never puts them straight back.
    for r in rejected or []:
        kind, u = r.get("shift"), uuid.UUID(r["user_id"])
        if kind in eligible and u in eligible[kind]:
            eligible[kind].remove(u)
            explanations.append(rule(u, kind, "not_assigned", ["rejected_by_manager"], slot_key=r.get("slot_key")))
    free = {k: free_places(state, state.shifts[k], pinned[k]) for k in kinds}
    places = {k: sum(free[k].values()) for k in kinds}
    existing_waiting = [u for u, k, _ in state.boarding
                        if k == "evening" and "evening" in kinds and u in eligible["evening"]]

    # Competition: more eligible people than places (on Saturday: the two shifts together cannot hold everyone).
    contested: list[str] = []
    split: dict[str, list[uuid.UUID]] | None = None
    if len(kinds) == 1:
        k = kinds[0]
        if len(eligible[k]) + len(boarding_pins) > places[k] > 0:
            contested = [k]
    else:
        em, ee = set(eligible["morning"]), set(eligible["evening"])
        both_ok = {u for u in em & ee if (u, "morning_evening") in state.approvals}
        flexible = (em & ee) - both_ok
        only_m, only_e = em - flexible, ee - flexible
        vm, ve = places["morning"], places["evening"] - len(boarding_pins)
        if len(only_m) <= vm and len(only_e) <= ve and len(only_m) + len(only_e) + len(flexible) <= vm + ve:
            to_m, to_e = sorted(only_m, key=str), sorted(only_e, key=str)
            for u in sorted(flexible, key=lambda x: (state.info[x].full_name if x in state.info else "", str(x))):
                (to_e if ve - len(to_e) >= vm - len(to_m) else to_m).append(u)
            split = {"morning": to_m, "evening": to_e}
        else:
            contested = [k for k in kinds if places[k] > 0 and eligible[k]]

    # Pairing guidance only matters where people can still be placed in more than one ambulance.
    from app.cards.service import scheduling_guidance
    scope_people = {u for k in kinds for u in eligible[k]} | set(boarding_pins) | \
        {u for k in kinds for users in state.seats[state.shifts[k].id].values() for u in users}
    guidance = scheduling_guidance(db, actor, day, scope_people, now)
    pairing = any(sum(1 for n in free[k].values() if n > 0) > 1 for k in kinds) and any(guidance.values())
    use_model = bool(contested) or (pairing and any(eligible[k] for k in kinds))

    placements = {k: [{"slot_key": str(s), "user_id": str(u), "source": "locked"} for u, s in pinned[k]] for k in kinds}
    boarding_new: list[uuid.UUID] = list(boarding_pins)
    unfilled_reason: dict[str, str | None] = {k: None for k in kinds}
    agent = None

    def mechanical_all(only: list[str], limitation: str | None = None) -> None:
        for k in only:
            shift = state.shifts[k]
            people_k = split[k] if split else eligible[k]
            extra: dict[uuid.UUID, list[uuid.UUID]] = {}
            for u, s in pinned[k]:
                extra.setdefault(s, []).append(u)
            trainees = [u for u in people_k if k == "evening" and level_of(state, u) == "trainee"]
            others = [u for u in people_k if u not in trainees]
            for p in mechanical(state, shift, others, dict(free[k]), extra):  # `free` stays as computed
                placements[k].append({**p, "source": "fill"})
                explanations.append(rule(p["user_id"], k, "assigned", ["no_competition", "mechanical_placement"],
                                         slot_key=p["slot_key"], limitation=limitation))
            if trainees:
                ordered_new = sorted(trainees, key=lambda x: (state.info[x].full_name if x in state.info else "", str(x)))
                boarding_new.extend(ordered_new)
                for u in ordered_new:
                    explanations.append(rule(u, k, "boarding", ["no_competition"], limitation=limitation))

    if use_model:
        from app.agent.llm import AgentError
        from app.agent.selection import SELECT_PROMPT, outcome_of, run_selection
        request, id_map, slot_map, gmap = model_request(db, actor, day, state, kinds, eligible, free, pinned,
                                                        existing_waiting + boarding_pins, guidance, now,
                                                        circumstances, feedback, previous)
        agent = {"request": request, "id_map": {k: str(v) for k, v in id_map.items()},
                 "slot_map": {k: str(v) for k, v in slot_map.items()}, "guidance_map": gmap, "prompt": SELECT_PROMPT}
        result = None
        try:
            llm = llm_factory() if llm_factory else None
            if llm is None:
                raise AgentError("agent_off")
            agent["model"] = llm.model
            result = run_selection(llm, request)
            agent["attempts"] = result.attempts
            if not result.ok:
                raise AgentError("invalid_answer")
        except AgentError as e:
            agent.update(status="failed", code=e.code, message=AGENT_TEXT.get(e.code, AGENT_TEXT["refused"]),
                         errors=result.errors if result is not None else [])
            if contested:
                for k in contested:
                    unfilled_reason[k] = "agent_unavailable"
                    for u in eligible[k]:
                        explanations.append(rule(u, k, "not_assigned", ["vacancy_agent_unavailable"]))
                mechanical_all([k for k in kinds if k not in contested])
            else:
                mechanical_all(kinds, limitation="הנחיות ההתאמה לא הופעלו: הסוכן לא היה זמין")
        else:
            answer = result.answer
            out = outcome_of(request, answer)
            for s in answer["shifts"]:
                k = s["kind"]
                for seat in s["seats"]:
                    placements[k].append({"slot_key": str(slot_map[seat["ambulance"]]),
                                          "user_id": str(id_map[seat["id"]]), "source": "agent"})
            new_order = [id_map[b["id"]] for b in answer.get("boarding_order", [])]
            boarding_new.extend(new_order)
            from app.agent.explain import agent_explanation
            items = []
            for s in answer["shifts"]:
                for seat in s["seats"]:
                    items.append({"subject": seat["id"], "shift": s["kind"], "decision": "assigned",
                                  "ambulance": seat["ambulance"], "reason": seat["reason"]})
                for item in s["not_assigned"]:
                    items.append({"subject": item["id"], "shift": s["kind"], "decision": "not_assigned",
                                  "reason": item["reason"]})
            for b in answer.get("boarding_order", []):
                items.append({"subject": b["id"], "shift": "evening", "decision": "boarding",
                              "ambulance": out["landed"].get(b["id"]), "reason": b["reason"]})
            for it in items:
                explanations.append(agent_explanation(request, it, id_map, slot_map))
            agent.update(status="ok", notes_for_manager=answer.get("notes_for_manager", []))

    else:
        mechanical_all(kinds)

    # Evening trainees take free places from the boarding order (D-88), existing unseated entries first.
    if "evening" in kinds:
        shift = state.shifts["evening"]
        taken: dict[uuid.UUID, int] = {}
        for p in placements["evening"]:
            if p["source"] != "locked":  # locked seats are already outside `free`
                taken[uuid.UUID(p["slot_key"])] = taken.get(uuid.UUID(p["slot_key"]), 0) + 1
        left = {k: n - taken.get(k, 0) for k, n in free["evening"].items()}
        order = existing_waiting + boarding_new
        landed = land(state, shift, order, left)
        # Positions as the manager sees the date's boarding order after apply: existing entries, then the additions.
        shown = [u for u, _, _ in sorted(state.boarding, key=lambda e: e[2])] + [u for u in boarding_new
                                                                               if u not in {x for x, _, _ in state.boarding}]
        positions = {u: i for i, u in enumerate(shown, start=1)}
        for u in order:
            if u in landed:
                placements["evening"].append({"slot_key": str(landed[u]), "user_id": str(u), "source": "boarding"})
                explanations.append(rule(u, "evening", "assigned", ["boarding_seat"], slot_key=landed[u],
                                         facts=[{"ref": "boarding_position", "label": "מקום בסדר העלייה",
                                                 "value": positions[u]}]))
            else:
                explanations.append(rule(u, "evening", "boarding", ["boarding_waiting"],
                                         facts=[{"ref": "boarding_position", "label": "מקום בסדר העלייה",
                                                 "value": positions[u]}]))

    unfilled = {}
    for k in kinds:
        taken: dict[str, int] = {}
        for p in placements[k]:
            if p["source"] != "locked":
                taken[p["slot_key"]] = taken.get(p["slot_key"], 0) + 1
        unfilled[k] = [{"slot_key": str(key), "places": n - taken.get(str(key), 0)}
                       for key, n in free[k].items() if n - taken.get(str(key), 0) > 0]
        if unfilled[k] and unfilled_reason[k] is None:
            unfilled_reason[k] = "no_candidates"
        if unfilled[k]:
            explanations.append(rule(None, k, "vacancy", ["vacancy_agent_unavailable" if unfilled_reason[k] ==
                                                          "agent_unavailable" else "vacancy_no_candidates"],
                                     facts=[{"ref": "free_places", "label": "מקומות פנויים",
                                             "value": sum(x["places"] for x in unfilled[k])}]))
    return Filled(placements, [{"user_id": str(u), "shift": "evening"} for u in boarding_new], explanations,
                  unfilled, unfilled_reason, excluded, eligible, conflicts, agent)


RULE_TEXT_LOCK = "שיבוץ נעול שאינו תקף עוד. לא שונה, נדרשת החלטת מנהל/ת"


def model_request(db: Session, actor: Actor, day: ActivityDay, state: DayState, kinds: list[str],
                  eligible: dict[str, list[uuid.UUID]], free: dict[str, dict[uuid.UUID, int]],
                  pinned: dict[str, list[tuple[uuid.UUID, uuid.UUID]]], waiting: list[uuid.UUID],
                  guidance: dict[uuid.UUID, list[dict]], now: datetime, circumstances: str | None,
                  feedback: str | None, previous: dict | None):
    """Exactly what the model receives: short ids only (no names, user ids, emails, phones), facts, guidance texts
    with refs, the manager's circumstances and feedback. Never sensitive notes or mentor feedback. Free text written by
    managers can still contain identifying words; short ids are not anonymization of that text."""
    facts = get_day_candidates(db, actor, day.id, now)
    short = {uid: sid for sid, uid in facts.ids.items()}
    slot_short = {v: k for k, v in facts.slots.items()}
    wanted: set[uuid.UUID] = set()
    shifts_req = []
    for kind in kinds:
        shift = state.shifts[kind]
        ambs = []
        for sl in ambulance_order(state, shift):
            seated = state.seats[shift.id].get(sl.slot_key, []) + [u for u, s in pinned[kind] if s == sl.slot_key]
            wanted |= set(seated)
            ambs.append({"key": slot_short[sl.slot_key], "capacity": sl.capacity, "free": free[kind][sl.slot_key],
                         "operator": short.get(sl.operator_user_id) if sl.operator_user_id else None,
                         "operator_from": sl.operator_start.strftime("%H:%M") if sl.operator_start else None,
                         "seated": [short[u] for u in seated if u in short]})
        cands = [u for u in eligible[kind] if u in short]
        wanted |= set(cands)
        entry = {"kind": kind, "ambulances": ambs, "candidates": sorted((short[u] for u in cands), key=_short_key),
                 "trainees_go_to_boarding_order": kind == "evening"}
        if kind == "evening":
            entry["boarding_order_existing"] = [short[u] for u in waiting if u in short]
            entry["trainee_ambulance_order"] = [a["key"] for a in ambs]
            wanted |= set(waiting)
        shifts_req.append(entry)
    people_req, gmap, n = {}, {}, 0
    for u in sorted((x for x in wanted if x in short), key=lambda x: _short_key(short[x])):
        f = dict(facts.payload["people"][short[u]])
        days = f.pop("days_since_last_shift", None)
        f["last_participation_days_ago"] = days if days is not None else "unknown"
        f["registered"], f["arrival"] = {}, {}
        for kind in kinds:
            e = state.pools[state.shifts[kind].id].get(u)
            if e is not None:
                f["registered"][kind] = "self" if e.self_available or e.via_evening else "manager_added"
                if e.arrival_time is not None:
                    f["arrival"][kind] = e.arrival_time.strftime("%H:%M")
        f["guidance"] = []
        for g in guidance.get(u, []):
            n += 1
            gmap[f"g{n}"] = g["id"]
            f["guidance"].append({"ref": f"g{n}", "text": g["text"]})
        people_req[short[u]] = f
    request = {"date": day.local_date.isoformat(), "saturday": local_weekday(day.local_date) == SATURDAY,
               "shifts": shifts_req, "people": people_req,
               "approved_both_shifts": sorted((short[u] for u in short if (u, "morning_evening") in state.approvals
                                               and u in wanted), key=_short_key)}
    if len(kinds) == 2:
        both = set(eligible["morning"]) & set(eligible["evening"])
        request["may_go_to_either_shift"] = sorted((short[u] for u in both if u in short
                                                    and (u, "morning_evening") not in state.approvals), key=_short_key)
    if circumstances:
        request["circumstances"] = circumstances
    if feedback:
        request["manager_feedback"] = feedback
    if previous:
        request["previous_version"] = {
            "seats": {k: {short[uuid.UUID(p["user_id"])]: slot_short[uuid.UUID(p["slot_key"])]
                          for p in v if uuid.UUID(p["user_id"]) in short and uuid.UUID(p["slot_key"]) in slot_short}
                      for k, v in previous.get("placements", {}).items()},
            "boarding_order": [short[uuid.UUID(b["user_id"])] for b in previous.get("boarding_additions", [])
                               if uuid.UUID(b["user_id"]) in short]}
    id_map = {short[u]: u for u in wanted if u in short}
    slot_map = {slot_short[sl.slot_key]: sl.slot_key for k in kinds for sl in ambulance_order(state, state.shifts[k])}
    return request, id_map, slot_map, gmap


# ---------------- the fill proposal ----------------

def build_plan(db: Session, actor: Actor, day: ActivityDay, now: datetime, llm_factory=None,
               instructions: str | None = None, feedback: str | None = None, locks: list[dict] | None = None,
               previous: dict | None = None) -> tuple[dict, dict, dict | None]:
    """(payload, fingerprint, agent record) for a fill proposal: free places only; every existing seat and boarding
    entry kept. Read-only for the schedule."""
    require_agent_access(actor, day)
    state = load_state(db, day)
    kinds = [k for k in target_kinds(day) if k in state.shifts]
    if "evening" not in kinds:
        raise bad_request("no_evening_shift", "אין משמרת ערב בתאריך זה")
    filled = fill_free_places(db, actor, day, state, kinds, now, llm_factory, instructions, feedback, locks, previous)
    payload = assemble(db, actor, day, state, kinds, filled, now, kind="fill")
    payload["locks"] = locks or []
    return payload, fingerprint(state), filled.agent


def assemble(db: Session, actor: Actor, day: ActivityDay, state: DayState, kinds: list[str], filled: Filled,
             now: datetime, kind: str, removals: list[dict] | None = None, moves: list[dict] | None = None,
             boarding_removals: list[str] | None = None, extra_explanations: list[dict] | None = None,
             extra_conflicts: list[dict] | None = None) -> dict:
    """The proposal payload, with a diff against the schedule as it is now (before/after per ambulance)."""
    removals, moves, boarding_removals = removals or [], moves or [], boarding_removals or []
    shifts_out, warnings, changes = [], [], []
    for r in removals:
        changes.append({"op": "remove", **r})
    for m in moves:
        changes.append({"op": "move", **m})
    for k in kinds:
        shift = state.shifts[k]
        for p in filled.placements[k]:
            changes.append({"op": "add", "shift": k, "user_id": p["user_id"], "slot_key": p["slot_key"],
                            "source": p["source"], "scope": "local" if kind == "repair" else "fill"})
        before = {str(sl.slot_key): [str(u) for u in state.seats[shift.id].get(sl.slot_key, [])]
                  for sl in state.slots if sl.shift_id == shift.id}
        after = {key: list(v) for key, v in before.items()}
        for r in removals:
            if r["shift"] == k and r["user_id"] in after.get(r["slot_key"], []):
                after[r["slot_key"]].remove(r["user_id"])
        for m in moves:
            if m["shift"] == k:
                after[m["from_slot_key"]].remove(m["user_id"])
                after[m["to_slot_key"]].append(m["user_id"])
        for p in filled.placements[k]:
            after.setdefault(p["slot_key"], []).append(p["user_id"])
        crews = [{"slot_key": str(sl.slot_key), "ordinal": sl.ordinal, "capacity": sl.capacity, "status": sl.status,
                  "operator": str(sl.operator_user_id) if sl.operator_user_id else None,
                  "before": sorted(before[str(sl.slot_key)]), "after": sorted(after[str(sl.slot_key)])}
                 for sl in state.slots if sl.shift_id == shift.id]
        new_seats = [{"slot_key": c["slot_key"], "user_id": u} for c in crews for u in set(c["after"]) - set(c["before"])]
        warnings += mentor_warnings_after(state, shift, crews)
        shifts_out.append({
            "kind": k, "shift_id": str(shift.id), "vacancies": sum(
                max(0, sl.capacity - len(state.seats[shift.id].get(sl.slot_key, []))) for sl in ambulance_order(state, shift)),
            "crews": crews, "eligible": [str(u) for u in filled.eligible[k]], "excluded": filled.excluded[k],
            "placements": filled.placements[k], "new_seats": new_seats, "unfilled": filled.unfilled[k],
            "unfilled_reason": filled.unfilled_reason[k],
            "unfilled_message": UNFILLED_TEXT[filled.unfilled_reason[k]] if filled.unfilled_reason[k] else None})
    existing_entries = [{"user_id": str(u), "shift": sk, "position": p} for u, sk, p in state.boarding]
    kept = [e for e in existing_entries if e["user_id"] not in boarding_removals]
    for u in boarding_removals:
        changes.append({"op": "boarding_remove", "user_id": u, "shift": "evening", "scope": "local"})
    for i, b in enumerate(filled.boarding_additions, start=len(kept) + 1):
        changes.append({"op": "boarding_add", "user_id": b["user_id"], "shift": "evening", "position": i,
                        "scope": "local" if kind == "repair" else "fill"})
    payload = {
        "version": 3, "kind": kind, "mode": "saturday" if len(kinds) == 2 else "weekday_evening",
        "date": day.local_date.isoformat(), "shifts": shifts_out,
        "flags": existing_flags(state, kinds), "warnings": warnings,
        "conflicts": filled.conflicts + (extra_conflicts or []),
        "boarding": existing_entries, "boarding_additions": filled.boarding_additions,
        "boarding_after": [e["user_id"] for e in kept] + [b["user_id"] for b in filled.boarding_additions],
        "changes": changes, "explanations": (extra_explanations or []) + filled.explanations,
        "people": people_facts(db, actor, day, state, now),
        "agent": {k: v for k, v in (filled.agent or {"status": "not_needed"}).items()
                  if k not in ("request", "id_map", "slot_map", "guidance_map")},
    }
    return payload


def mentor_warnings_after(state: DayState, shift: Shift, crews: list[dict]) -> list[dict]:
    """Soft (DESIGN_REVIEW: role composition and a trainee without a mentor never block): an ambulance that would have
    a trainee and no mentor."""
    out = []
    for c in crews:
        if c["status"] != "active":
            continue
        levels = {level_of(state, uuid.UUID(u)) for u in c["after"]} | \
            {level_of(state, uuid.UUID(c["operator"])) if c["operator"] else None}
        if "trainee" in levels and "mentor" not in levels:
            out.append({"code": "trainee_without_mentor", "shift": shift.kind, "slot_key": c["slot_key"],
                        "message": "חניך/ה באמבולנס ללא חונך/ת"})
    return out


def people_facts(db: Session, actor: Actor, day: ActivityDay, state: DayState, now: datetime) -> dict:
    """Facts the manager sees next to each name (reusing the Step 1 candidate facts, D-99)."""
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
                       "attendance_pending": f.get("attendance_pending", 0), "source": source.get(str(u), {}),
                       "arrival": arrival.get(str(u), {})}
    return out


def open_choices(payload: dict) -> list[str]:
    """Shifts whose contested places stayed open because the agent did not choose. Informational: apply is not
    blocked; the manager chooses (a new version) or edits the draft."""
    return [s["kind"] for s in payload.get("shifts", []) if s.get("unfilled_reason") == "agent_unavailable"]


def choose(db: Session, payload: dict, day: ActivityDay, kind: str, user_ids: list[uuid.UUID],
           locks: list[dict] | None = None) -> dict:
    """The manager's own selection for one shift's free places, replacing the proposal's other placements in that
    shift. Locked seats and locked boarding entries of the version stay as they are and are not part of the choice.
    Returns a new payload (the caller stores it as a new version). Code places them mechanically; evening trainees go
    to the boarding order and take places by D-88. Every hard rule is checked."""
    from app.core.errors import conflict
    shift_out = next((s for s in payload["shifts"] if s["kind"] == kind), None)
    if shift_out is None:
        raise bad_request("no_choice", "המשמרת אינה חלק מההצעה")
    picked = [str(u) for u in user_ids]
    if len(set(picked)) != len(picked):
        raise bad_request("duplicate_choice", "אותו אדם נבחר פעמיים")
    locked = [p for p in shift_out["placements"] if p["source"] == "locked"]
    locked_boarding = [l["user_id"] for l in (locks or []) if l.get("boarding") and l.get("shift") == kind]
    fixed = {p["user_id"] for p in locked} | set(locked_boarding)
    if any(u in fixed for u in picked):
        raise bad_request("locked_seat", "משובץ/ת נעול/ה כבר נשאר/ת בהצעה ואינו/ה חלק מהבחירה")
    if any(u not in shift_out["eligible"] for u in picked):
        raise bad_request("not_a_candidate", "ניתן לבחור רק מתוך רשימת המועמדים")
    state = load_state(db, day)
    shift = state.shifts[kind]
    pinned = [(uuid.UUID(p["user_id"]), uuid.UUID(p["slot_key"])) for p in locked]
    free = free_places(state, shift, pinned)
    trainees = [uuid.UUID(u) for u in locked_boarding] + \
        [uuid.UUID(u) for u in picked if kind == "evening" and level_of(state, uuid.UUID(u)) == "trainee"]
    others = [uuid.UUID(u) for u in picked if uuid.UUID(u) not in trainees]
    places = sum(free.values())
    if len(picked) > places:
        raise bad_request("too_many_chosen", f"ניתן לבחור עד {places} מתנדבים")
    for other in payload["shifts"]:
        if other["kind"] == kind:
            continue
        taken = {p["user_id"] for p in other["placements"]}
        pair = pair_of(day, kind, other["kind"])
        for u in picked:
            if u in taken and pair and (uuid.UUID(u), pair) not in state.approvals:
                raise conflict("double_shift_needs_approval", PAIR_TEXT[pair], {"pair": pair, "user_id": u})
    new = json_copy(payload)
    s = next(x for x in new["shifts"] if x["kind"] == kind)
    extra: dict[uuid.UUID, list[uuid.UUID]] = {}
    for u, k in pinned:
        extra.setdefault(k, []).append(u)
    placements = locked + [{**p, "source": "manager"} for p in mechanical(state, shift, others, free, extra)]
    additions = [b for b in new.get("boarding_additions", []) if kind != "evening"]
    if kind == "evening":
        existing_waiting = [u for u, k, _ in state.boarding if k == "evening" and str(u) in s["eligible"]]
        order = list(dict.fromkeys(existing_waiting + trainees))
        landed = land(state, shift, order, free)
        placements += [{"slot_key": str(landed[u]), "user_id": str(u), "source": "boarding"} for u in order if u in landed]
        on_order = {u for u, _, _ in state.boarding}
        additions = [{"user_id": str(u), "shift": "evening"} for u in dict.fromkeys(trainees) if u not in on_order]
    s["placements"] = placements
    s["unfilled"] = [{"slot_key": str(k2), "places": n} for k2, n in free.items() if n > 0]
    s["unfilled_reason"] = "level_or_rule" if s["unfilled"] else None
    s["unfilled_message"] = UNFILLED_TEXT["level_or_rule"] if s["unfilled"] else None
    new["boarding_additions"] = additions
    new["explanations"] = [e for e in new["explanations"] if e["shift"] != kind or e["subject"] in fixed] + \
        [rule(p["user_id"], kind, "assigned", ["manager_choice"], slot_key=p["slot_key"]) for p in placements
         if p["user_id"] not in fixed]
    rebuild_changes(new)
    return new


def json_copy(x):
    import json
    return json.loads(json.dumps(x))


def rebuild_changes(payload: dict) -> None:
    """Recompute the add/boarding_add part of the diff and the after-crews from the placements."""
    keep = [c for c in payload["changes"] if c["op"] not in ("add", "boarding_add")]
    adds = []
    for s in payload["shifts"]:
        for p in s["placements"]:
            adds.append({"op": "add", "shift": s["kind"], "user_id": p["user_id"], "slot_key": p["slot_key"],
                         "source": p["source"], "scope": "fill"})
        removed = {(c["user_id"], c.get("slot_key")) for c in keep if c["op"] == "remove" and c["shift"] == s["kind"]}
        for c in s["crews"]:
            after = [u for u in c["before"] if (u, c["slot_key"]) not in removed]
            after += [p["user_id"] for p in s["placements"] if p["slot_key"] == c["slot_key"]]
            c["after"] = sorted(after)
        s["new_seats"] = [{"slot_key": c["slot_key"], "user_id": u} for c in s["crews"]
                          for u in set(c["after"]) - set(c["before"])]
    kept_entries = len([e for e in payload["boarding"]
                        if not any(c["op"] == "boarding_remove" and c["user_id"] == e["user_id"] for c in keep)])
    boards = [{"op": "boarding_add", "user_id": b["user_id"], "shift": "evening", "position": i, "scope": "fill"}
              for i, b in enumerate(payload["boarding_additions"], start=kept_entries + 1)]
    payload["changes"] = keep + adds + boards
    payload["boarding_after"] = [e["user_id"] for e in payload["boarding"]
                                 if not any(c["op"] == "boarding_remove" and c["user_id"] == e["user_id"] for c in keep)] \
        + [b["user_id"] for b in payload["boarding_additions"]]
