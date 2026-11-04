"""Step 5 of the scheduling-proposal agent (docs/SCHEDULING_AGENT_PLAN.md): hard rules are checked in code, never
by the model. Pure functions over the Step 1 payload (short ids) and a proposal in the same short ids:

    {"shifts": [{"kind": "evening",
                 "ambulances": [{"key": "a1", "members": ["m1", "y1", "t1"], "reason": "..."}]}],
     "boarding_order": [{"id": "t2", "shift": "evening", "reason": "..."}],
     "notes_for_manager": ["..."]}

Hard errors send the proposal back to the model (at most MAX_ATTEMPTS tries, in app/agent/graph.py) and
block apply. Soft warnings are
shown to the manager and never block. The draft services check the hard rules again when a proposal is applied.
Each issue has a code, an English detail for the model and a Hebrew message for the manager."""
from dataclasses import dataclass, field

from app.scheduling.views import capacity_warning

MAX_ATTEMPTS = 3
BOARDING_SHIFTS = ("evening", "reinforcement")


@dataclass
class Validation:
    errors: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, code: str, detail: str, message: str) -> None:
        self.errors.append({"code": code, "detail": detail, "message": message})

    def warn(self, code: str, detail: str, message: str) -> None:
        self.warnings.append({"code": code, "detail": detail, "message": message})

    def as_dict(self) -> dict:
        return {"ok": self.ok, "errors": self.errors, "warnings": self.warnings}


def validate_proposal(candidates: dict, proposal: dict) -> Validation:
    v = Validation()
    if not isinstance(proposal, dict) or not isinstance(proposal.get("shifts"), list) \
            or not isinstance(proposal.get("boarding_order", []), list):
        v.error("malformed", "The proposal must have a 'shifts' list and a 'boarding_order' list.", "ההצעה אינה תקינה")
        return v
    people = candidates["people"]
    shifts = {s["kind"]: s for s in candidates["shifts"]}
    level = {sid: p["level"] for sid, p in people.items()}

    seen_shifts: set[str] = set()
    trainee_shifts: dict[str, set[str]] = {}  # trainee -> shift kinds they are scheduled in (seat or boarding)
    seated_trainees: dict[str, str] = {}
    for ps in proposal["shifts"]:
        kind = ps.get("kind")
        if kind not in shifts:
            v.error("unknown_shift", f"Shift {kind!r} does not exist on this date.", "משמרת שאינה קיימת בתאריך")
            continue
        if kind in seen_shifts:
            v.error("duplicate_shift", f"Shift {kind!r} appears twice.", "משמרת מופיעה פעמיים בהצעה")
            continue
        seen_shifts.add(kind)
        ambulances = {a["key"]: a for a in shifts[kind]["ambulances"]}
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
                placed.add(sid)
                if level[sid] == "trainee":
                    trainee_shifts.setdefault(sid, set()).add(kind)
                    seated_trainees[sid] = kind
            known = [sid for sid in members if sid in level]
            warning = capacity_warning(amb["capacity"], len(known))
            if warning:
                v.warn("over_capacity", f"Ambulance {key} has {len(known)} people for {amb['capacity']} places.", warning)
            operator = (amb.get("operator") or {}).get("id")
            has_mentor = any(level[sid] == "mentor" for sid in known) or level.get(operator) == "mentor"
            if not has_mentor and any(level[sid] == "trainee" for sid in known):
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
        trainee_shifts.setdefault(sid, set()).add(kind)

    for sid, kinds in sorted(trainee_shifts.items()):
        if {"evening", "reinforcement"} <= kinds:
            v.error("trainee_reinforcement_evening", f"Trainee {sid} is in both evening and reinforcement.",
                    "חניך לא יכול להיות משובץ גם בתגבור וגם בערב באותו יום")
    for sid, kind in sorted(seated_trainees.items()):
        if kind in BOARDING_SHIFTS and sid not in boarded:
            v.warn("seated_not_in_boarding", f"Trainee {sid} is seated in {kind} but missing from the boarding order.",
                   "חניך/ה משובץ/ת אך לא מופיע/ה בסדר העלייה")
    return v
