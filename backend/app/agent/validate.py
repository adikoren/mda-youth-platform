"""Step 5 of the scheduling-proposal agent (docs/SCHEDULING_AGENT_PLAN.md): hard rules are checked in code, never
by the model. Pure functions over the Step 1 payload (short ids) and a proposal in the same short ids:

    {"shifts": [{"kind": "evening",
                 "ambulances": [{"key": "a1", "members": ["m1", "y1"], "reason": "..."}]}],
     "boarding_order": [{"id": "t2", "shift": "evening", "reason": "..."}],
     "notes_for_manager": ["..."]}

Trainees are never seated in the evening or reinforcement shift by the proposal: apply rebuilds those seats from
the boarding order (D-88), so the model places mentors and youth volunteers there and the order decides the
trainees (D-102). boarding_seats previews that rebuild, so the manager sees the seats apply will produce.

Hard errors send the proposal back to the model (at most MAX_ATTEMPTS tries, in app/agent/graph.py) and
block apply. Soft warnings are shown to the manager and never block. The draft services check the hard rules
again when a proposal is applied. Each issue has a code, an English detail for the model and a Hebrew message
for the manager."""
from dataclasses import dataclass, field

from app.scheduling.views import capacity_warning

MAX_ATTEMPTS = 3
BOARDING_SHIFTS = ("evening", "reinforcement")


@dataclass
class Validation:
    errors: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    trainee_seats: dict[str, list[str]] = field(default_factory=dict)  # ambulance key -> trainees, from boarding

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, code: str, detail: str, message: str) -> None:
        self.errors.append({"code": code, "detail": detail, "message": message})

    def warn(self, code: str, detail: str, message: str) -> None:
        self.warnings.append({"code": code, "detail": detail, "message": message})

    def as_dict(self) -> dict:
        return {"ok": self.ok, "errors": self.errors, "warnings": self.warnings, "trainee_seats": self.trainee_seats}


def _has_mentor(level: dict, members: list[str], amb: dict) -> bool:
    operator = (amb.get("operator") or {}).get("id")
    return any(level.get(sid) == "mentor" for sid in members) or level.get(operator) == "mentor"


def boarding_seats(candidates: dict, proposal: dict) -> dict[str, list[str]]:
    """The trainee seats apply will produce (D-88, scheduling.service._seat_trainees_from_boarding): down the
    boarding order, each trainee takes the first active ambulance with a free place in a shift whose candidates
    include them. Ambulance order (D-70): regular evening ambulances by number, then evening ambulances with an
    operating volunteer by start time, then reinforcement. The proposal's own seats count against capacity."""
    members = {a.get("key"): a.get("members", []) for ps in proposal.get("shifts", []) for a in ps.get("ambulances", [])}
    slots = []
    for s in candidates["shifts"]:
        if s["kind"] not in BOARDING_SHIFTS:
            continue
        pool = {c["id"] for c in s["candidates"]}
        for n, amb in enumerate(s["ambulances"]):
            if amb["status"] != "active":
                continue
            op = amb.get("operator")
            if s["kind"] == "reinforcement":
                priority = (2, n, "")
            else:
                priority = (0, n, "") if op is None else (1, 0, op.get("from") or "")
            slots.append((priority, n, amb, pool))
    slots.sort(key=lambda x: (x[0], x[1]))
    free = {amb["key"]: amb["capacity"] - len(members.get(amb["key"], [])) for _, _, amb, _ in slots}
    seats: dict[str, list[str]] = {}
    for entry in proposal.get("boarding_order", []):
        for _, _, amb, pool in slots:
            if free[amb["key"]] > 0 and entry["id"] in pool:
                seats.setdefault(amb["key"], []).append(entry["id"])
                free[amb["key"]] -= 1
                break
    return seats


def validate_proposal(candidates: dict, proposal: dict) -> Validation:
    v = Validation()
    if not isinstance(proposal, dict) or not isinstance(proposal.get("shifts"), list) \
            or not isinstance(proposal.get("boarding_order", []), list):
        v.error("malformed", "The proposal must have a 'shifts' list and a 'boarding_order' list.", "ההצעה אינה תקינה")
        return v
    people = candidates["people"]
    shifts = {s["kind"]: s for s in candidates["shifts"]}
    level = {sid: p["level"] for sid, p in people.items()}
    ambulances_of = {kind: {a["key"]: a for a in s["ambulances"]} for kind, s in shifts.items()}

    seen_shifts: set[str] = set()
    for ps in proposal["shifts"]:
        kind = ps.get("kind")
        if kind not in shifts:
            v.error("unknown_shift", f"Shift {kind!r} does not exist on this date.", "משמרת שאינה קיימת בתאריך")
            continue
        if kind in seen_shifts:
            v.error("duplicate_shift", f"Shift {kind!r} appears twice.", "משמרת מופיעה פעמיים בהצעה")
            continue
        seen_shifts.add(kind)
        ambulances = ambulances_of[kind]
        pool = {c["id"] for c in shifts[kind]["candidates"]}
        placed: set[str] = set()
        for pa in ps.get("ambulances", []):
            key, members = pa.get("key"), pa.get("members", [])
            amb = ambulances.get(key)
            if amb is None:
                v.error("unknown_ambulance", f"Ambulance {key!r} is not in the {kind} shift.", "אמבולנס שאינו קיים במשמרת")
                continue
            if amb["status"] != "active":
                v.error("cancelled_ambulance", f"Ambulance {key} is cancelled.", "שיבוץ לאמבולנס מבוטל")
                continue
            for sid in members:
                if sid not in people:
                    v.error("unknown_person", f"{sid!r} is not a known person id.", "מתנדב/ת שאינו/ה ברשימת המועמדים")
                    continue
                if sid not in pool:
                    v.error("not_candidate", f"{sid} is not a candidate for the {kind} shift.",
                            "שיבוץ של מי שלא נרשם/ה למשמרת (רק מנהל/ת מוסיף/ה)")
                    continue
                if sid in placed:
                    v.error("twice_in_shift", f"{sid} is placed twice in the {kind} shift.", "אותו אדם פעמיים באותה משמרת")
                    continue
                if level[sid] == "trainee" and kind in BOARDING_SHIFTS:
                    v.error("trainee_seat_in_boarding_shift",
                            f"Trainee {sid} is seated in the {kind} shift. Trainee seats there come from the boarding "
                            f"order; put {sid} on the boarding order only.",
                            "בערב ובתגבור חניכים עולים לפי סדר העלייה, לא בשיבוץ ישיר לאמבולנס")
                    continue
                placed.add(sid)
            known = [sid for sid in members if sid in level]
            warning = capacity_warning(amb["capacity"], len(known))
            if warning:
                v.warn("over_capacity", f"Ambulance {key} has {len(known)} people for {amb['capacity']} places.", warning)
            if kind not in BOARDING_SHIFTS and not _has_mentor(level, known, amb) \
                    and any(level[sid] == "trainee" for sid in known):
                v.warn("trainee_without_mentor", f"Ambulance {key} has a trainee and no mentor.", "חניך/ה באמבולנס ללא חונך/ת")

    boarded: set[str] = set()
    for entry in proposal.get("boarding_order", []):
        sid, kind = entry.get("id"), entry.get("shift")
        if kind not in BOARDING_SHIFTS or kind not in shifts:
            v.error("boarding_shift", f"Boarding order entry {sid} has shift {kind!r}; only evening or reinforcement.",
                    "סדר העלייה מיועד למשמרת ערב או תגבור של היום")
            continue
        if sid not in people:
            v.error("unknown_person", f"{sid!r} is not a known person id.", "מתנדב/ת שאינו/ה ברשימת המועמדים")
            continue
        if level[sid] != "trainee":
            v.error("boarding_not_trainee", f"{sid} is not a trainee.", "בסדר העלייה ניתן לרשום חניכים בלבד")
            continue
        if sid in boarded:
            v.error("boarding_duplicate", f"{sid} appears twice in the boarding order.", "אותו חניך/ה פעמיים בסדר העלייה")
            continue
        if sid not in {c["id"] for c in shifts[kind]["candidates"]}:
            v.error("not_candidate", f"{sid} is not a candidate for the {kind} shift.",
                    "שיבוץ של מי שלא נרשם/ה למשמרת (רק מנהל/ת מוסיף/ה)")
            continue
        boarded.add(sid)

    if v.ok:
        v.trainee_seats = boarding_seats(candidates, proposal)
        members = {a["key"]: a.get("members", []) for ps in proposal["shifts"] for a in ps.get("ambulances", [])}
        for kind in BOARDING_SHIFTS:
            for key, amb in ambulances_of.get(kind, {}).items():
                if v.trainee_seats.get(key) and not _has_mentor(level, members.get(key, []), amb):
                    v.warn("trainee_without_mentor",
                           f"Ambulance {key} will get trainees from the boarding order and has no mentor.",
                           "חניך/ה באמבולנס ללא חונך/ת")
    return v
