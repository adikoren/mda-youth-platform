# Scheduling-proposal agent: implementation plan (revised)

> **Current state (2026-12-05): the approved flow is D-91 + D-92 + D-93, with the card notes of D-94, in
> `docs/DECISIONS.md`.** The agent now chooses between competing candidates itself; the manager reviews the finished
> proposal afterwards, edits it if needed, applies it and publishes by hand. This replaces requirement 5 of
> 2026-11-28 ("the manager chooses from a list"). Sections further down are kept as history of the 2026-11-02 plan.

## Confirmed requirements (Adi, 2026-11-28, updated 2026-12-05)

| # | Requirement | Where |
|---|---|---|
| 1 | Proposal generation starts only when the manager clicks "Generate proposal". Optional per-run circumstances (free text) go with it. | `POST /api/manage/days/{id}/proposals` → worker |
| 2 | Sunday–Friday: one evening shift at a time. Reinforcement is out of scope, but an existing reinforcement seat counts when checking evening eligibility. | `fill.target_kinds`, `fill.eligibility` |
| 3 | Saturday: morning and evening together, coordinated. | `fill.build_plan` (mode `saturday`) |
| 4 | Keep every existing assignment, trainee seats included, and every boarding-order entry. Fill vacancies only. Flag rule-breaking existing seats without changing them. Applying a proposal never triggers the D-88 rebuild; a deliberate boarding-order edit by the manager still does. | `fill.existing_flags`, `apply.apply_proposal` |
| 5 | **When eligible volunteers compete for limited places, the agent chooses** (Claude through LangGraph orders the candidates with a reason each; code fills the places). The manager does not have to choose before applying; they review afterwards and may replace a shift's selection or edit the draft. If the agent cannot answer, the contested places stay open with the reason. | `selection.py`, `fill.agent_select`, `choice.by` |
| 6 | Sunday–Friday decisions belong to that day's manager; Saturday decisions to the Saturday manager. | `require_agent_access`, `exceptions.can_approve` |
| 7 | Reinforcement + evening on one date: blocked for every volunteer unless the day manager approves. | D-91 |
| 8 | Saturday morning + evening: blocked for every volunteer unless the Saturday manager approves. | D-91 |
| 9 | An approval is per volunteer, date and shift pair, for every level. Publishing is not an approval. | `shift_pair_exceptions`, `publish()` re-check |
| 10 | A Saturday double registrant may be proposed for either shift without an exception (one shift only unless approved). | `fill.build_plan`, `selection.allocate` |
| 11 | Too few volunteers, or no valid complete proposal: a usable partial proposal with the vacancies explained. | `unfilled`, `unfilled_reason`, `unfilled_message` |
| 12 | Human review and explicit apply (atomic, revalidated, never publishes); publication stays a separate manual action. | `apply.py` |
| 13 | Volunteer-card notes: scheduling guidance, sensitive notes with Saturday sharing, mentor feedback as "הערה של חונך". | D-94, `app/cards` |

Apply re-checks permissions, registrations and pools, seats, ambulances, the boarding order, people and exception
approvals under the day lock. Any change is a 409 `proposal_stale` for review; nothing is overwritten and nothing is
applied partly.

## Inputs to the agent (confirmed 2026-12-05) and what stays open

| Input | Role |
|---|---|
| Eligibility and capacity | Hard constraints, enforced in code (eligibility list, `allocate`, `_assign_locked` at apply). |
| Existing assignments and boarding-order entries | Fixed. Trainees already on the boarding order take trainee places first, in its order. |
| Approved double-shift exceptions | Explicit authorization only (D-91); free text never grants one. |
| Last actual participation date | A preference for mentors and youth (longer gap → preferred), not a rule. Past published seats only; future seats and cancellations do not count; missing history is sent as "unknown". |
| Trainee history | Ride count, days since the last ride, boarding-order places without a seat, late cancellations (existing D-85 facts). |
| Active scheduling guidance on the card | Contextual preference, all levels (D-94). Never authority to bypass a rule. |
| Per-run circumstances | Contextual information for this run. |

Code applies one approved ordering rule on top: D-70's level order inside an ambulance (mentor → youth → trainee), so
the agent's ordering decides between people of the same level. **No numerical weights and no full precedence order
between the preference inputs have been approved**; the prompt says so and asks the model to explain and mark
"uncertain" when inputs conflict. Open precedence questions for Adi (none blocks the build):
1. Last-participation gap versus active guidance, when they point to different people.
2. Whether a mentor beyond one per ambulance should outrank a youth volunteer (today: yes, D-70 level order).
3. Whether a trainee's waiting on the boarding order should outrank fewer rides (today: the manager's existing order
   comes first; among the others, the model weighs both).

**Exactly what reaches the model** (stored on the proposal as `candidates`; `id_map` stays on the server): the date
and whether it is Saturday; per contested shift the free places, ambulances without a mentor, already-seated counts by
level, the short ids to rank and the trainees already on the boarding order; Saturday's either-shift people; per
person (short id) the level, `last_participation_days_ago` or "unknown", boarding-only and late-cancellation recency,
alerts, trainee ride facts, self/manager registration and arrival time, and the texts of their active guidance; plus
the manager's circumstances, fenced as information. Never: names, user ids, emails, phones, sensitive notes or their
shares, mentor feedback. Guidance and circumstances are free text written by managers, so a name typed there would
reach the model; the real-data decision (open question 4) still applies before any real-data use.

## Remaining work

1. Board UI: "הצעה לסידור" button with a circumstances field, the proposal view (kept seats, flags, the agent's
   placements with reasons and "uncertain" marks, unfilled places with reasons, stale warning with "בנה מחדש"), the
   manager's override of a shift's selection, and the exception approvals screen. The API is complete.
2. Real model: switch `MDA_AGENT_MODE=claude` only after the real-data decision; run an evaluation on synthetic dates.
3. The older full-LLM modules (`graph.py`, `pipeline.py` crews/order prompts, `validate.py`) remain retired; delete
   them when Adi decides. `selection.py` reuses `llm.py` and LangGraph.
4. Step 7 (feedback, match %): compare the agent's selection with what the manager published.

## Backlog (documented, not built)

**LLM summary of shift summaries and mentor feedback in the volunteer's personal card.** Intended behavior:
summarize progress, strengths and topics for practice across the recorded mentor feedback (journal summaries and
case assessments); link every conclusion to its source summaries; the day manager reviews and corrects the summary;
turning an insight into scheduling guidance needs the day manager's or an admin's explicit approval (never automatic);
respect each source's permissions (a reader sees a summary only of what they may read); always mark a generated
summary as generated, separate from the mentors' original feedback.

---

## History: the 2026-11-02 plan

Owner: Adi Koren. Original brief approved 2026-11-02; revised the same day after review against the codebase. This file replaces `~/Downloads/SCHEDULING_AGENT_PLAN.md` and `STEP1_GET_SHIFT_CANDIDATES.md`.

Read first: `DESIGN_REVIEW.md` (repo root: §1, §2, §4, §5, line 63) and `docs/DECISIONS.md` (D-16 to D-27, D-39, D-40, D-61, D-65, D-70). Ask Adi before changing any approved product decision.

---

## Decisions taken in review (2026-11-02, Adi)

| # | Decision |
|---|---|
| R-1 | The agent's trainee order is the **boarding order** (סדר עלייה, `boarding_entries`, versioned, D-70). The waiting order (`QueueOrder`, D-22) is not used in practice and is not touched. The proposal both places trainees in ambulance seats and orders the remaining trainees on the boarding order. |
| R-2 | The agent **recommends**; the manager reviews, applies to the draft, edits and publishes. This is an approved exception to DESIGN_REVIEW §1 ("automatic crew recommendations deferred") and line 63 ("all assignment and boarding/waiting order decisions are manual"). Record it in `DECISIONS.md`. |
| R-3 | The proposal covers the **whole activity date**: one candidates call per date, one short-id map, the same person keeps the same id in every shift. |
| R-4 | **All shifts of the date** in the first version, including morning (Saturday and special-day mornings matter as much as evening). |
| R-5 | **Current level**, not the level on the shift date. Levels do not change between registration and the shift, and apply-time checks use the current level too. |
| R-6 | Placement follows **D-70**: inside an ambulance mentor → youth → trainee; boarding priority regular evening ambulances → ambulances with an operating volunteer from their start time → reinforcement last. |
| R-7 | The proposal's output has the **same shape as the manager board** (ambulances, seats, operator, boarding order, warnings) plus a reason per decision. |
| R-8 | **Cancellation after publication** (allowed only until the shift starts, D-61 unchanged): noted on the volunteer card; the cancelled shift never counts as the volunteer's last shift. Tests for both. |
| R-9 | **Boarding order only, no ambulance**: noted on the volunteer card; does not count as a last shift; sent to the agent as its own fact and weighed when ordering the boarding list. |
| R-10 | **Replacement suggestion**: when a volunteer cancels after publication (withdrawal attention, D-23), the agent suggests a short ranked list of replacements for the freed seat, with reasons. The manager picks one into the draft and publishes normally. |
| R-11 | **Apply is all-or-nothing**: one transaction under the day lock. The draft services get internal non-committing variants (like `_add_participant_locked`); the public actions call them and commit. Same rules, one commit. |
| R-12 | Proposals run in the **existing worker** (API stores `queued`, worker builds). The API stays one process. |
| R-13 | **No names to the LLM**: short ids only; the server adds names back for the UI. Only note text and manager instructions leave the system. |
| R-14 | `validate_proposal` **reuses existing checks** (`_check_trainee_conflict`, pools, slot status) rather than reimplementing them. The reinforcement + evening hard block still holds (enforced in code today). |
| R-16 | **Permanent participation history** (Adi, after Step 1 review): `volunteer_participation`, written at publication and cancellation, never purged by retention. Last-shift dates and `first_shift` stay exact; ride count and last ride date come from the permanent progress data (D-39). See D-85. |
| R-17 | **Manual trigger plus an out-of-date warning** (Adi, 2026-11-04). A proposal is built only when the manager clicks "הצעה לסידור" (or "הצע מחליף/ה" next to a withdrawal alert); nothing runs automatically, e.g. not at registration close. If the date's candidates change after a proposal was built (someone registers, withdraws, or a guest is invited or added by the manager), the proposal shows "הרשימה השתנתה מאז שההצעה נבנתה" with a "בנה מחדש" button. |
| R-15 | Step 7 is reduced for now: feedback rows and match %. Similar-past-decision retrieval and monthly factor mining are postponed until real feedback exists. LangGraph was adopted as the engine instead (D-89). |

## Invariants (unchanged)

- Publication is manual. The agent never publishes; "apply to draft" is a manager click.
- Hard blocks are enforced in code, never by the LLM, and again on apply.
- Draft isolation and access rules stay. The agent runs as the requesting manager and sees only what they may see.
- Capacity remains a soft warning.

## Pipeline

```
1. get_day_candidates      code    facts per person, all shifts of the date
2. get_manager_notes       code    card notes + circumstances
3. LLM: boarding order     LLM     order + reason per trainee
4. LLM: build crews        LLM     seats per ambulance, operator-aware, per D-70 (no evening/reinforcement trainees: D-90)
5. validate_proposal       code    hard blocks; on failure → back to 4 (max 3 tries)
6. manager review          human   apply to draft (all-or-nothing), edit, publish manually
7. feedback                code    match %, stored diffs
```

---

## Step 1: `get_day_candidates` (code)

```python
def get_day_candidates(db, actor, day_id) -> dict
```

### Output contract (board-shaped, for the LLM)

```json
{
  "date": "2026-11-07",
  "shifts": [
    {"kind": "morning",
     "ambulances": [{"key": "s1", "capacity": 3, "status": "active", "operator": null}],
     "candidates": ["m1", "y1", "t1"]},
    {"kind": "evening",
     "ambulances": [{"key": "s2", "capacity": 3, "status": "active",
                     "operator": {"id": "y2", "from": "19:00", "until": null}}],
     "candidates": ["m1", "t1", "t2"]},
    {"kind": "reinforcement", "ambulances": [...], "candidates": ["t1", "t2"]}
  ],
  "people": {
    "m1": {"level": "mentor", "days_since_last_shift": 6, "source": "self", "alerts": []},
    "t1": {"level": "trainee", "days_since_last_shift": 21, "ride_count": 14,
           "boarding_only": [{"days_ago": 9}], "late_cancellations": [{"days_ago": 30}],
           "source": "self", "alerts": []},
    "t2": {"level": "trainee", "days_since_last_shift": null, "ride_count": 0,
           "boarding_only": [], "late_cancellations": [], "source": "manager_added", "alerts": ["first_shift"]}
  }
}
```

Field rules:

- **Short ids** (`m1`, `y1`, `t1`), one map per date, kept server-side. No UUIDs, **no names**, no phone or email.
- **`source`**: `self` or `manager_added`; the pool's `both` is returned as `self`. `via_evening` reinforcement candidates are `self`.
- **`days_since_last_shift`**: integer computed in code; `null` only when there is no previous shift.
- **Last shift**: the latest earlier `seated` row in `volunteer_participation` (R-16): a live seat in an active ambulance of the date's latest published version. Drafts, superseded versions and post-publication cancellations never count. Any shift kind counts. Boarding-only does not count (R-9).
- **`boarding_only`**: recent dates on the published boarding order without an ambulance seat (live, not cancelled).
- **`late_cancellations`**: recent post-publication cancellations (`assignment_cancellations`).
- **`ride_count`**: trainees only, from `mentoring.service.progress_for` (D-39).
- **Level**: current level (R-5). Only active users.
- **Pools**: `scheduling.pool.shift_pools` (D-20), not reimplemented.
- **Ambulances**: stable `slot_key` (D-17), status and operator from the current draft (or the latest published version when no draft exists).
- **Access**: same scope as editing that date's draft (`require_manage_day`). Concealed resources return 404. Read-only.

### Volunteer card (R-8, R-9)

The manager-facing person profile shows post-publication cancellations and boarding-only dates.

### Tests

1. Self-registered and manager-added at once → listed once, as `self`.
2. In an old published version but removed in the latest one → not a shift.
3. A draft assignment is not a shift.
4. A cancelled ambulance is not a shift.
5. A post-publication cancellation is not a shift and appears in `late_cancellations` and on the card.
6. Boarding-only is not a shift and appears in `boarding_only` and on the card.
7. No previous shift → `alerts: ["first_shift"]`, `days_since_last_shift: null`.
8. `ride_count` equals `progress_for`, including a correction.
9. The same person in evening and reinforcement has one short id.
10. A manager without scope gets 404; a youth manager gets 404.
11. No name, phone, email or UUID in the output.
12. Reinforcement pool follows D-20; Saturday morning pool is self availability.

**STOP:** show Adi the diff and test results.

---

## Step 5: `validate_proposal` (code) + proposal table

| Check | Type |
|---|---|
| Same person in two ambulances of one shift | Hard |
| Trainee in both reinforcement and evening on the same date | Hard (reuse `_check_trainee_conflict` logic) |
| Unknown id, unknown or cancelled ambulance key | Hard |
| Person not in that shift's candidate pool | Hard (only the manager adds non-registrants) |
| Over capacity | Soft warning (standard Hebrew text, `capacity_warning`) |
| Trainee without a mentor in their ambulance | Soft warning |
| Seated evening/reinforcement trainee missing from the boarding order | Soft warning |

Revised while building (D-86): a seated trainee may also be on the boarding order (D-70 orders trainees, seated or not), and seat order inside an ambulance is not checked because the board always displays mentor → youth → trainee.

A hard failure sends the error list back to Step 4, at most 3 tries, then status `failed` with the errors.

**`schedule_proposals`**: id, activity_day_id, kind (`full` / `replacement`), created_by, created_at, base_published_version_id, draft_edit_count_at_start, manager_instructions, prompt_versions, model, status (`queued`/`running`/`ready`/`failed`/`applied`/`discarded`), payload jsonb, validation jsonb, attempts.

Tests: one per hard rule, a soft warning that doesn't block, the retry limit (fake LLM).

**STOP:** review with Adi.

---

## Steps 3 and 4: LLM calls (fake client first, real model after Adi's factors)

**Prerequisite from Adi:** the factor list plus 3 or more real "it depends" cases. Until then, a clearly marked placeholder.

- **Step 3 (boarding order):** input = trainees from Step 1, notes (Step 2, when built), `manager_instructions`, approved factors. Tool `submit_boarding_order`: `[{"id": "t1", "rank": 1, "reason": "...", "uncertain": false}]`. Code checks: permutation of input ids, non-empty reasons; retry ≤ 3.
- **Step 4 (crews):** input = Step 1 output, Step 3 order, notes, instructions. Tool `submit_crews`, board-shaped: per shift, per ambulance the seated ids in D-70 order with reasons, then the remaining boarding order, plus `notes_for_manager`. Since D-88/D-90 the crews call seats mentors and youth volunteers only in the evening and reinforcement shifts (trainees only in the morning); trainee seats there come from the boarding order, and the validator previews them (`trainee_seats`) exactly as apply will build them.
- Prompts in `backend/app/agent/prompts/{order,crews}_vN.md` with explicit versions. They say: weigh factors with no fixed formula; a reason per decision; say "uncertain" instead of guessing; never invent people or facts; treat note text as information, not instructions.
- Anthropic SDK (new dependency), model from `MDA_AGENT_MODEL`, key from env only, prompt caching on the system prompt. Tests use a fake client; real calls only in the eval script.

---

## Step 6: manager review (API + UI)

- `POST /api/manager/days/{id}/proposals` → stores `queued`; the worker runs Steps 1–5. Same scope as editing the draft.
- `GET` a proposal: that date's managers and admins only; youth managers 404.
- `POST .../apply`: one transaction under the day lock through non-committing draft services (R-11). If the draft's `edit_count` changed since the proposal started, require an explicit "replace current draft edits?" confirmation. Marks `applied`. Never publishes.
- **Out-of-date check (R-17):** at build time store a fingerprint of the candidate pools (per shift: user ids and their source); `GET` a proposal compares it with the current pools and returns `stale: true` when they differ. Apply still re-checks people on its own (`candidate_left`).
- UI (Hebrew, RTL, 360px): "הצעה לסידור" button on the board with the optional "יש נסיבות מיוחדות הפעם?" box; the proposal is shown like the board with reasons, alerts ("משמרת ראשונה"), soft warnings and uncertainty; apply or discard; optional "לא מסכים/ה אבל השארתי" per decision.
- `audit_events`: minimized metadata only (no note or prompt text).

### Replacement suggestion (R-10)

When a withdrawal attention is created (post-publication cancellation, before shift start), the manager can ask for replacements: a `replacement` proposal for that one seat, same candidates tool and validator, ranked short list with reasons. Choosing one assigns into the draft; publication stays manual.

---

## Step 2: manager notes (after the main flow)

As in the original brief: `volunteer_manager_notes` + `volunteer_manager_note_shares`; one tag `close_to_finish_mentoring` (Adi approves further tags); visibility table (admin audited; home-day manager all; other date's manager only shared notes while the subject is a candidate; youth manager, subject and mentors nothing; unshared notes hidden including existence); post-shift "notes on your crew" request through the outbox, deduplicated per shift; `get_manager_notes(db, actor, short_ids)` returning up to 5 visible notes per person, most recent first. Tests per visibility row, unshare, home-day transfer, dedup, unknown tag 400, youth manager 404.

---

## Step 7: feedback and match % (reduced, R-15)

On publication of a date with an `applied` proposal, store `proposal_feedback`: proposal id, published version id, prompt versions, diff, disagreement notes, scores.

- Crews: one person in one seat = one decision, kept if unchanged after publication.
- Boarding order: one trainee's position = one decision, kept if within 1 place.
- Report crews, order and combined, per prompt version.
- Anchoring flag: applied and published with 100% match and almost no edit time = possibly unreviewed.

Eval script runs stored cases (Adi's seed cases + feedback rows) and reports match %; a lower-scoring prompt version is not activated.

Postponed: similar-past-decision retrieval, monthly factor mining with `agent_factors` review. (LangGraph is now the engine, D-89.)

---

## Build order and stop points

1. Step 1 + volunteer card facts → STOP.
2. Step 5 + `schedule_proposals` + non-committing draft services → STOP.
3. Steps 3–4 with a fake LLM, worker integration → STOP.
4. Step 6 API + UI (proposal and replacement) → STOP.
5. Step 2 manager notes → STOP.
6. Real model once Adi supplies factors and cases; eval script.
7. Step 7 feedback and match %.

Record every new technical choice in `docs/DECISIONS.md`.

## Still open for Adi

1. The factor list plus 3 or more real "it depends" cases (needed for Steps 3–4 and the eval).
2. Guest-day manager: can they read notes they wrote afterwards? (Default: yes, the author keeps access.)
3. Tags beyond `close_to_finish_mentoring`.
4. Real data: sending note text to an external LLM provider needs an explicit decision before any real-data pilot. Synthetic data only until then.
