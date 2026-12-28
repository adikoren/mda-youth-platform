"""Grounded explanations for scheduling proposals (D-95).

Every decision in a proposal carries one explanation:

    {"subject": user id, "shift": kind, "decision": assigned | not_assigned | boarding | pairing | kept | removed |
                                                    moved | excluded | vacancy | conflict,
     "source": "rule" | "agent",          rule = a deterministic outcome of code; agent = the model's preference
     "codes": [reason codes],              from the catalogues below
     "facts": [{"ref", "label", "value"}], the run's own facts the reason rests on, resolved by code
     "text": str | None,                   the model's short sentence (agent only), checked for numbers it cannot back
     "slot_key": str | None, "limitation": str | None}

Model claims are checked against the run's facts, not only for existing ids (check_claims): a "longer gap since the
last shift" claim must be true against everyone of the same level left out, a pairing claim must match where the
trainee actually ends up, every number in the sentence must be one of the cited values, and so on. A claim that does
not hold goes back to the model as an error. Where the facts do not separate people the model must say so
(insufficient_evidence) instead of inventing a reason.

Guidance texts are shown only to viewers who may read that volunteer's guidance (redact_for_viewer); sensitive notes
are never part of any run, so they can never appear here."""
import re

# Preference reasons the model may give. Each has a Hebrew label for the manager.
AGENT_CODES = {
    "gap_since_participation": "עבר יותר זמן מאז ההשתתפות המאושרת האחרונה",
    "recent_participation": "השתתף/ה לאחרונה, יחסית לנבחרים",
    "participation_unknown": "אין השתתפות מאושרת קודמת",
    "fewer_rides": "מספר מקרים נמוך יותר",
    "long_since_ride": "עבר יותר זמן מאז המקרה האחרון",
    "waited_on_boarding": "היה/תה בסדר העלייה בלי שיבוץ",
    "attendance_pending": "יש משמרות קודמות שהנוכחות בהן עוד לא אושרה",
    "guidance": "לפי הנחיית שיבוץ בכרטיס",
    "mentor_pairing": "התאמת חונך/ת לחניך/ה",
    "circumstances": "לפי נסיבות הסבב שכתב/ה המנהל/ת",
    "late_arrival": "מגיע/ה באיחור",
    "late_cancellations": "ביטולים מאוחרים לאחרונה",
    "manager_added": "נוסף/ה על ידי המנהל/ת",
    "other_saturday_shift": "שובץ/ה במשמרת השבת השנייה",
    "no_place_left": "לא נשאר מקום פנוי",
    "room_for_trainees": "המקום נשאר לחניכים מסדר העלייה",
    "insufficient_evidence": "הנתונים לא מכריעים",
}

# Deterministic outcomes of code.
RULE_CODES = {
    "no_competition": "כל המועמדים נכנסו, לא הייתה תחרות על מקומות",
    "boarding_seat": "חניך/ה: המקום נקבע לפי סדר העלייה (הכלל של D-88)",
    "boarding_waiting": "בסדר העלייה, אין מקום פנוי באמבולנס",
    "existing_kept": "שיבוץ קיים, נשמר",
    "locked": "נעול על ידי המנהל/ת",
    "lock_invalid": "שיבוץ נעול שאינו תקף עוד. לא שונה, נדרשת החלטת מנהל/ת",
    "excluded_double_shift": "חסום: שתי משמרות באותו יום בלי אישור חריגה",
    "excluded_inactive": "החשבון אינו פעיל",
    "excluded_no_level": "לא הוגדרה רמה",
    "removed_not_in_pool": "אינו/ה עוד ברשימת הזמינים למשמרת (ביטול או שינוי הרשמה)",
    "removed_inactive": "החשבון אינו פעיל",
    "removed_double_shift": "שתי משמרות באותו יום בלי אישור חריגה",
    "moved_for_mentor": "הועבר/ה כדי שיהיה חונך/ת באמבולנס עם חניכים",
    "no_broader_fix": "אין חונך/ת פנוי/ה להעברה בלי לפגוע בשיבוץ אחר",
    "vacancy_no_candidates": "אין עוד מועמדים זמינים",
    "vacancy_agent_unavailable": "הסוכן לא בחר; המקום נשאר לבחירת המנהל/ת",
    "mechanical_placement": "מיקום באמבולנס לפי סדר האמבולנסים (D-70), לא החלטה על אנשים",
    "manager_choice": "בחירת המנהל/ת",
    "rejected_by_manager": "נדחה/תה על ידי המנהל/ת בסבב הקודם",
}

FACT_LABELS = {
    "last_participation_days_ago": "ימים מאז ההשתתפות המאושרת האחרונה",
    "ride_count": "מספר מקרים",
    "days_since_last_ride": "ימים מאז המקרה האחרון",
    "boarding_only": "פעמים בסדר העלייה בלי שיבוץ (60 הימים האחרונים)",
    "late_cancellations": "ביטולים מאוחרים (60 הימים האחרונים)",
    "attendance_pending": "משמרות שהנוכחות בהן ממתינה לאישור",
    "registered": "הרשמה",
    "arrival": "שעת הגעה",
    "level": "רמה",
}

NUMBER = re.compile(r"(?<![\w.])\d+(?![\w.])")


def rule(subject, shift, decision, codes, facts=None, slot_key=None, limitation=None) -> dict:
    return {"subject": str(subject) if subject else None, "shift": shift, "decision": decision, "source": "rule",
            "codes": list(codes), "facts": facts or [], "text": None,
            "slot_key": str(slot_key) if slot_key else None, "limitation": limitation}


# ---------------- facts ----------------

def resolve_fact(request: dict, ref: str):
    """'people.y1.ride_count' -> value, 'guidance.g2' -> text, 'circumstances' -> text. KeyError when unknown."""
    if ref == "circumstances":
        if not request.get("circumstances"):
            raise KeyError(ref)
        return request["circumstances"]
    head, _, rest = ref.partition(".")
    if head == "guidance":
        for person in request["people"].values():
            for g in person.get("guidance", []):
                if g["ref"] == rest:
                    return g["text"]
        raise KeyError(ref)
    if head == "people":
        sid, _, field = rest.partition(".")
        value = request["people"][sid]
        for part in field.split(".") if field else []:
            value = value[part]
        return value
    raise KeyError(ref)


def guidance_owner(request: dict, gref: str) -> str | None:
    for sid, person in request["people"].items():
        if any(g["ref"] == gref for g in person.get("guidance", [])):
            return sid
    return None


def _days(request: dict, sid: str):
    v = request["people"].get(sid, {}).get("last_participation_days_ago")
    return v if isinstance(v, int) else None


def _num(request: dict, sid: str, field: str):
    v = request["people"].get(sid, {}).get(field)
    return v if isinstance(v, int) else None


def _numbers_in(value) -> set[int]:
    if isinstance(value, bool):
        return set()
    if isinstance(value, int):
        return {value}
    if isinstance(value, str):
        return {int(x) for x in NUMBER.findall(value)}
    if isinstance(value, list):
        out = set()
        for v in value:
            out |= _numbers_in(v)
        out.add(len(value))
        return out
    if isinstance(value, dict):
        out = set()
        for v in value.values():
            out |= _numbers_in(v)
        return out
    return set()


# ---------------- checking the model's claims ----------------

def check_claims(request: dict, outcome: dict, items: list[dict]) -> list[dict]:
    """items: [{"subject": sid, "shift": kind, "decision": assigned|not_assigned|boarding, "ambulance": key|None,
    "reason": {"codes", "facts", "text"}}]. outcome: what code computed from the answer:
      seated[kind] = {sid: ambulance key}   (including trainees landing from the boarding order)
      left_out[kind] = [sid]                 (eligible, not seated, not on the boarding order)
      boarding = [sid in new order]          (new entries, in order)
      free_after[kind] = places still free
    Returns errors for the model (English)."""
    errors = []
    people = request["people"]
    level = {sid: p["level"] for sid, p in people.items()}

    def err(code, detail):
        errors.append({"code": code, "detail": detail})

    for it in items:
        sid, kind, decision = it["subject"], it["shift"], it["decision"]
        reason = it.get("reason") or {}
        codes, refs, text = reason.get("codes") or [], reason.get("facts") or [], reason.get("text") or ""
        where = f"{sid} ({decision}, {kind})"
        if not codes:
            err("missing_reason", f"{where} has no reason codes.")
            continue
        values = []
        for ref in refs:
            try:
                values.append(resolve_fact(request, ref))
            except (KeyError, TypeError):
                err("unknown_fact", f"{where} cites {ref!r}, which is not one of the facts you were given.")
        for code in codes:
            if code not in AGENT_CODES:
                err("unknown_code", f"{where} uses reason code {code!r}; use only the listed codes.")
        cited = set(refs)
        # Every number in the sentence must be one of the cited values.
        allowed = set()
        for v in values:
            allowed |= _numbers_in(v)
        for n in sorted({int(x) for x in NUMBER.findall(text)} - allowed):
            err("unsupported_number", f"{where}: the number {n} in the reason is not backed by a cited fact.")
        same_level_left = [o for o in outcome["left_out"].get(kind, []) if level.get(o) == level.get(sid)]
        same_level_seated = [o for o, _ in outcome["seated"].get(kind, {}).items()
                             if level.get(o) == level.get(sid) and o != sid]

        def need(ref):
            if ref not in cited:
                err("missing_fact", f"{where} uses a reason that needs the fact {ref!r}; cite it.")
                return False
            return True

        for code in codes:
            if code == "gap_since_participation":
                if need(f"people.{sid}.last_participation_days_ago"):
                    mine = _days(request, sid)
                    if mine is None:
                        err("claim_false", f"{where}: last participation is unknown, so a longer gap cannot be claimed.")
                    elif decision == "assigned":
                        beaten = [o for o in same_level_left if (_days(request, o) or -1) > mine]
                        if beaten:
                            err("claim_false", f"{where}: {', '.join(beaten)} (same level, left out) waited longer.")
            elif code == "recent_participation":
                if need(f"people.{sid}.last_participation_days_ago"):
                    mine = _days(request, sid)
                    longer = [o for o in same_level_seated if (_days(request, o) or -1) > (mine if mine is not None else 10**9)]
                    if mine is None or not longer:
                        err("claim_false", f"{where}: nobody of the same level who was seated waited longer.")
            elif code == "participation_unknown":
                if need(f"people.{sid}.last_participation_days_ago") and \
                        people[sid].get("last_participation_days_ago") != "unknown":
                    err("claim_false", f"{where}: last participation is known.")
            elif code in ("fewer_rides", "long_since_ride"):
                field = "ride_count" if code == "fewer_rides" else "days_since_last_ride"
                if level.get(sid) != "trainee":
                    err("claim_false", f"{where}: {code} applies to trainees only.")
                elif need(f"people.{sid}.{field}"):
                    mine = _num(request, sid, field)
                    order = outcome["boarding"]
                    after = order[order.index(sid) + 1:] if sid in order else outcome["left_out"].get(kind, [])
                    after = [o for o in after if level.get(o) == "trainee"]
                    if mine is None:
                        err("claim_false", f"{where}: {field} is not known.")
                    elif code == "fewer_rides" and any((_num(request, o, field) is not None and _num(request, o, field) < mine)
                                                       for o in after):
                        err("claim_false", f"{where}: a trainee placed after them has fewer cases.")
                    elif code == "long_since_ride" and any((_num(request, o, field) or -1) > mine for o in after):
                        err("claim_false", f"{where}: a trainee placed after them waited longer since a case.")
            elif code == "waited_on_boarding":
                if need(f"people.{sid}.boarding_only") and not people[sid].get("boarding_only"):
                    err("claim_false", f"{where}: no boarding-order places without a seat are recorded.")
            elif code == "attendance_pending":
                if need(f"people.{sid}.attendance_pending") and not people[sid].get("attendance_pending"):
                    err("claim_false", f"{where}: no shift with pending attendance is recorded.")
            elif code == "guidance":
                grefs = [r[len("guidance."):] for r in refs if r.startswith("guidance.")]
                if not grefs:
                    err("missing_fact", f"{where}: cite the guidance (guidance.gN) the reason rests on.")
                for g in grefs:
                    owner = guidance_owner(request, g)
                    if owner is not None and owner != sid and decision != "assigned":
                        err("claim_false", f"{where}: guidance {g} belongs to {owner}, not to {sid}.")
            elif code == "mentor_pairing":
                partners = [r.split(".")[1] for r in refs if r.startswith("people.") and r.split(".")[1] != sid]
                grefs = [r[len("guidance."):] for r in refs if r.startswith("guidance.")]
                amb = outcome["seated"].get(kind, {}).get(sid)
                if level.get(sid) != "mentor" and not any(level.get(p) == "mentor" for p in partners):
                    err("claim_false", f"{where}: a pairing needs a mentor.")
                if not partners:
                    err("missing_fact", f"{where}: cite the paired person (people.<id>.level).")
                for p in partners:
                    pamb = outcome["seated"].get(kind, {}).get(p) or outcome.get("existing", {}).get(kind, {}).get(p)
                    if amb is None or pamb != amb:
                        err("claim_false", f"{where}: {p} does not end up in the same ambulance "
                                           f"({p} → {pamb or 'no seat'}, {sid} → {amb or 'no seat'}).")
                if not grefs:
                    err("missing_fact", f"{where}: a pairing reason must cite the guidance it follows.")
                for g in grefs:
                    if guidance_owner(request, g) not in {sid, *partners}:
                        err("claim_false", f"{where}: guidance {g} is not about {sid} or the paired person.")
            elif code == "circumstances":
                need("circumstances")
            elif code == "late_arrival":
                if need(f"people.{sid}.arrival") and not people[sid].get("arrival", {}).get(kind):
                    err("claim_false", f"{where}: no late arrival time for {kind}.")
            elif code == "late_cancellations":
                if need(f"people.{sid}.late_cancellations") and not people[sid].get("late_cancellations"):
                    err("claim_false", f"{where}: no late cancellations are recorded.")
            elif code == "manager_added":
                if need(f"people.{sid}.registered") and people[sid].get("registered", {}).get(kind) != "manager_added":
                    err("claim_false", f"{where}: registered themselves for {kind}.")
            elif code == "other_saturday_shift":
                other = [k for k in outcome["seated"] if k != kind and sid in outcome["seated"][k]]
                if decision != "not_assigned" or not other:
                    err("claim_false", f"{where}: not seated in the other Saturday shift.")
            elif code == "no_place_left":
                if decision != "not_assigned" or outcome["free_after"].get(kind, 0) > 0:
                    err("claim_false", f"{where}: places are still free in {kind}.")
            elif code == "room_for_trainees":
                landed = [o for o, _ in outcome["seated"].get(kind, {}).items()
                          if level.get(o) == "trainee" and o in outcome["boarding"]]
                if decision != "not_assigned" or not landed:
                    err("claim_false", f"{where}: no trainee from the boarding order takes a place in {kind}.")
    return errors


def agent_explanation(request: dict, item: dict, id_map: dict, slot_map: dict) -> dict:
    """The model's checked reason, with its facts resolved (labels for the manager)."""
    reason = item.get("reason") or {}
    facts = []
    for ref in reason.get("facts") or []:
        value = resolve_fact(request, ref)
        if ref.startswith("guidance."):
            owner = guidance_owner(request, ref[len("guidance."):])
            facts.append({"ref": ref, "label": "הנחיית שיבוץ", "value": value,
                          "about": str(id_map[owner]) if owner in id_map else None, "guidance": True})
        elif ref == "circumstances":
            facts.append({"ref": ref, "label": "נסיבות הסבב", "value": value})
        else:
            _, sid, field = ref.split(".", 2)
            facts.append({"ref": ref, "label": FACT_LABELS.get(field.split(".")[0], field), "value": value,
                          "about": str(id_map[sid]) if sid in id_map else None})
    codes = reason.get("codes") or []
    return {"subject": str(id_map[item["subject"]]), "shift": item["shift"], "decision": item["decision"],
            "source": "agent", "codes": codes, "facts": facts, "text": reason.get("text") or None,
            "uncertain": bool(reason.get("uncertain")),
            "slot_key": str(slot_map[item["ambulance"]]) if item.get("ambulance") in slot_map else None,
            "limitation": AGENT_CODES["insufficient_evidence"] if "insufficient_evidence" in codes else None}


def redact_for_viewer(explanations: list[dict], may_read_guidance) -> list[dict]:
    """Drop guidance texts the viewer may not read (may_read_guidance(user_id) -> bool). The reason stays, marked."""
    out = []
    for e in explanations:
        facts = []
        hidden = False
        for f in e.get("facts", []):
            if f.get("guidance") and f.get("about") and not may_read_guidance(f["about"]):
                hidden = True
                continue
            facts.append(f)
        e2 = {**e, "facts": facts}
        if hidden:
            e2["text"] = None
            e2["limitation"] = "חלק מהנימוק נשען על הנחיה שאינה זמינה לך"
        out.append(e2)
    return out
