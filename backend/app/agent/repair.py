"""Explicit repair of a date's schedule (D-96). Separate from "Generate proposal" (which only fills free places and
keeps every existing seat): a repair may propose changes to existing assignments, within the requested shifts, and
applies nothing until the manager approves it.

Order of work:
1. Problems in scope: seats of people who are no longer available (cancelled or withdrawn registration), inactive
   accounts, unapproved double shifts (D-91); boarding entries of people no longer available. Over capacity is never
   "repaired": it is a soft warning the manager may keep (DESIGN_REVIEW).
2. Local repair: remove only the invalid seats and entries (never a locked one: a locked assignment that became
   invalid is a conflict for the manager), then fill the freed and other free places with the shared engine
   (late registrations included, the agent where people compete or guidance asks for pairing). Every other seat stays.
3. Broader change, only if local repair leaves an ambulance with trainees and no mentor: propose moving an unlocked
   mentor from another ambulance of the same shift that keeps a mentor (or has no trainees). If none exists, say why.
Nothing here writes to the schedule. The published version is never changed by apply either (apply writes the
draft); volunteers are notified only when the manager publishes (D-62)."""
import copy
import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.access.context import Actor
from app.agent.candidates import require_agent_access
from app.agent.explain import rule
from app.agent.fill import (DayState, ambulance_order, assemble, blocking_pair, fill_free_places, fingerprint,
                            level_of, load_state, target_kinds)
from app.core.errors import bad_request
from app.days.models import ActivityDay


def _locked_seat(locks: list[dict], user_id: uuid.UUID, kind: str) -> bool:
    return any(lk.get("user_id") == str(user_id) and lk.get("shift") == kind and not lk.get("boarding") for lk in locks)


def _locked_entry(locks: list[dict], user_id: uuid.UUID) -> bool:
    return any(lk.get("user_id") == str(user_id) and lk.get("boarding") for lk in locks)


def build_repair(db: Session, actor: Actor, day: ActivityDay, now: datetime, scope: dict | None, locks: list[dict],
                 llm_factory=None, instructions: str | None = None, feedback: str | None = None
                 ) -> tuple[dict, dict, dict | None]:
    require_agent_access(actor, day)
    state = load_state(db, day)
    all_kinds = [k for k in target_kinds(day) if k in state.shifts]
    kinds = [k for k in all_kinds if not (scope or {}).get("shifts") or k in scope["shifts"]]
    if not kinds:
        raise bad_request("repair_scope", "אין משמרות לתיקון בטווח שנבחר")
    focus = set((scope or {}).get("user_ids") or [])
    explanations, conflicts, removals, boarding_removals = [], [], [], []

    # 1–2: invalid seats and entries in scope.
    work: DayState = copy.copy(state)
    work.seats = {sid: {k: list(v) for k, v in slots.items()} for sid, slots in state.seats.items()}
    work.seated_kinds = {u: set(k) for u, k in state.seated_kinds.items()}
    for kind in kinds:
        shift = state.shifts[kind]
        for sl in [s for s in state.slots if s.shift_id == shift.id]:
            for u in list(state.seats[shift.id].get(sl.slot_key, [])):
                if focus and str(u) not in focus:
                    continue
                user = state.users.get(u)
                code = None
                if user is None or user.status != "active":
                    code = "removed_inactive"
                elif u not in state.pools[shift.id]:
                    code = "removed_not_in_pool"
                elif blocking_pair(state, u, kind):
                    code = "removed_double_shift"
                if code is None:
                    continue
                if _locked_seat(locks, u, kind):
                    conflicts.append({"code": "lock_invalid", "user_id": str(u), "shift": kind,
                                      "slot_key": str(sl.slot_key), "reason": code,
                                      "message": "שיבוץ נעול שאינו תקף עוד. לא שונה, נדרשת החלטת מנהל/ת"})
                    explanations.append(rule(u, kind, "conflict", ["lock_invalid", code], slot_key=sl.slot_key))
                    continue
                removals.append({"shift": kind, "user_id": str(u), "slot_key": str(sl.slot_key), "scope": "local",
                                 "reason": code})
                explanations.append(rule(u, kind, "removed", [code], slot_key=sl.slot_key))
                work.seats[shift.id][sl.slot_key].remove(u)
                work.seated_kinds.get(u, set()).discard(kind)
    if "evening" in kinds:
        evening = state.shifts["evening"]
        keep = []
        for u, k, pos in state.boarding:
            invalid = k == "evening" and (u not in state.pools[evening.id] or
                                          state.users.get(u) is None or state.users[u].status != "active")
            if invalid and not (focus and str(u) not in focus):
                if _locked_entry(locks, u):
                    conflicts.append({"code": "lock_invalid", "user_id": str(u), "shift": "evening", "boarding": True,
                                      "message": "מקום נעול בסדר העלייה שאינו תקף עוד. לא שונה, נדרשת החלטת מנהל/ת"})
                    keep.append((u, k, pos))
                    continue
                boarding_removals.append(str(u))
                explanations.append(rule(u, "evening", "removed", ["removed_not_in_pool"]))
                continue
            keep.append((u, k, pos))
        work.boarding = keep

    # Local refill of free places (the engine never touches existing seats).
    filled = fill_free_places(db, actor, day, work, kinds, now, llm_factory, instructions, feedback, locks=None)

    # 3: broader change, only where the local repair leaves trainees without a mentor.
    moves = []
    for kind in kinds:
        shift = state.shifts[kind]
        crew = {sl.slot_key: list(work.seats[shift.id].get(sl.slot_key, [])) for sl in ambulance_order(work, shift)}
        for p in filled.placements[kind]:
            crew.setdefault(uuid.UUID(p["slot_key"]), []).append(uuid.UUID(p["user_id"]))
        operator = {sl.slot_key: sl.operator_user_id for sl in ambulance_order(work, shift)}

        def mentors(key):
            return [u for u in crew[key] if level_of(work, u) == "mentor"] + \
                ([operator[key]] if operator[key] and level_of(work, operator[key]) == "mentor" else [])

        for key in list(crew):
            has_trainee = any(level_of(work, u) == "trainee" for u in crew[key])
            if not has_trainee or mentors(key):
                continue
            donor = None
            for other in crew:
                if other == key:
                    continue
                movable = [u for u in crew[other] if level_of(work, u) == "mentor" and not _locked_seat(locks, u, kind)
                           and u in state.seats[shift.id].get(other, [])]
                other_has_trainee = any(level_of(work, u) == "trainee" for u in crew[other])
                if movable and (len(mentors(other)) > 1 or not other_has_trainee):
                    donor = (other, movable[0])
                    break
            if donor is None:
                explanations.append(rule(None, kind, "vacancy", ["no_broader_fix"], slot_key=key,
                                         limitation="אין חונך/ת שאפשר להעביר בלי להשאיר אמבולנס אחר עם חניכים וללא חונך/ת, "
                                                    "או שכל החונכים נעולים"))
                continue
            other, u = donor
            crew[other].remove(u)
            crew[key].append(u)
            moves.append({"shift": kind, "user_id": str(u), "from_slot_key": str(other), "to_slot_key": str(key),
                          "scope": "broader", "reason": "moved_for_mentor"})
            explanations.append(rule(u, kind, "moved", ["moved_for_mentor"], slot_key=key,
                                     limitation="שינוי רחב: מעבר לתיקון המקומי, לבדיקת המנהל/ת"))

    payload = assemble(db, actor, day, state, kinds, filled, now, kind="repair", removals=removals, moves=moves,
                       boarding_removals=boarding_removals, extra_explanations=explanations,
                       extra_conflicts=conflicts)
    payload["locks"] = locks
    payload["scope"] = {"shifts": kinds, "user_ids": sorted(focus)}
    payload["repair"] = {
        "local": len(removals) + len(boarding_removals) + sum(len(v) for v in filled.placements.values()),
        "broader": len(moves),
        "nothing_to_do": not (removals or boarding_removals or moves or any(filled.placements.values())
                              or filled.boarding_additions)}
    return payload, fingerprint(state), filled.agent
