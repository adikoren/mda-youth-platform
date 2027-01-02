# Scheduling-proposal agent: implementation plan (revised)

> **Current state (2026-12-08, branch `feature/agent-ai-proposals`): D-91 … D-103 in `docs/DECISIONS.md`.**
> "Generate proposal" is a LangGraph workflow with the manager in the loop (D-103, `app/agent/workflow.py`):
>
> ```
> eligible (code) → soft_context (code) → ◇ trainees to order? ─ yes → boarding_order (LLM, ≤3 tries) ─┐
>                                              └─ no / nothing to decide ───────────────────────────────┤
>                                                schedule (LLM) ⇄ validate (code, ≤3 tries) ◀────────────┘
>                                                      → save_version (code; fallback if the model fails)
>                                                      → manager_review (interrupt; state saved in Postgres)
>                                                          approve → apply_to_draft → END (publish separately)
>                                                          reject + marks/comment → next round (max 3) → eligible
> ```
> Repair keeps the single-call engine (`selection.py`). Sections further down are history.

## Confirmed requirements (Adi, 2026-11-28, updated 2026-12-05)

| # | Requirement | Where |
|---|---|---|
| 1 | Proposals start only from "Generate proposal" (fill) or "Repair"; optional per-run circumstances. | `POST /days/{id}/proposals`, `POST /days/{id}/repairs` → worker |
| 2 | Sunday–Friday: the evening alone; reinforcement out of scope but an existing reinforcement seat blocks the evening unless approved. | `fill.target_kinds`, `fill.eligibility` |
| 3 | Saturday: morning and evening together; one shift per person unless the Saturday manager approved both. | `fill.fill_free_places`, `selection.validate_answer` |
| 4 | Generate keeps every seat (trainee seats too) and every boarding entry and fills free places only; apply never runs the D-88 rebuild; a deliberate boarding-order save still does. | `fill`, `apply` |
| 5 | The agent decides between people (who takes which free place, pairing by guidance), with a checked reason for every decision; no level priority (D-70 is position order). | `selection.py`, `explain.py` (D-95) |
| 6 | Hard rules in code only: eligibility, capacity, existing/locked seats, approvals; crew composition is soft. | `validate_answer`, `_assign_locked` |
| 7 | Reinforcement + evening and Saturday morning + evening need the right manager's approval, per volunteer, date and pair, all levels. | D-91 |
| 8 | No valid complete proposal: a usable partial proposal with each vacancy explained. | `unfilled_reason`, vacancy explanations |
| 9 | Versions with feedback (one run only, never card guidance) and locks; the diff between versions; locks never silently dropped. | `revise`, `diff` (D-96) |
| 10 | Repair: local first, broader only if needed and marked; never touches a locked seat; nothing applied without the manager. | `repair.py` (D-96) |
| 11 | Apply is atomic, revalidated, never publishes; after publication the published schedule stays until republishing; notifications only on publication, deduplicated. | `apply.py`, D-62 |
| 12 | Volunteer-card notes: guidance, sensitive notes with Saturday sharing, mentor feedback as "הערה של חונך". | D-94 |
| 16 | Generate runs as a LangGraph workflow: code eligibility, code soft context, conditional LLM boarding order, LLM schedule, code validation, manager review with approve or reject-with-marks (max 3 rounds), approval applies to the draft. | `workflow.py` (D-103) |
| 13 | Only attendance confirmed by the date's manager counts as participation; pending is never inferred; replacements and no-shows recorded; republication never rewrites a confirmation. | `scheduling/attendance.py` (D-97) |
| 14 | Long-term: last confirmed participation per volunteer (correctable by the home-day manager or admin, with a reason) and the journal's case count ("מספר מקרים"); one reader for card and agent. | `scheduling/participation.py`, `mentoring.progress_for` (D-97) |
| 15 | 60-day operational retention: schedules, boarding lists, attendance, agent proposals and revisions, registration data, date approvals; old scheduling audit payloads stripped. | `scheduling/retention.py` (D-97) |

## Status

### Implemented and verified
- Backend: everything in the table above, by tests on an isolated database with synthetic data (`tests/test_agent_selection.py`,
  `test_agent_repair.py`, `test_agent_fill.py`, `test_card_notes.py`, `test_shift_exceptions.py`, `test_agent_candidates.py`),
  including: no level priority; false claims, unsupported numbers and unknown facts sent back to the model; pairing checked against
  where the trainee lands; coverage and completeness; Saturday one-shift rule and approvals; active vs expired guidance; sensitive
  notes never in the request; guidance redacted per viewer; revisions with feedback and locks; invalidated locks as conflicts;
  local repair leaving unrelated seats alone; broader repair only when needed and its "no broader fix" explanation; stale and
  superseded versions refused; atomic apply; published schedule unchanged until republishing; no notification on apply and no
  duplicate on a retried publication; the end-to-end generate → review → refine → apply → publish flow.
- Attendance and retention (D-97), `tests/test_attendance.py` and `test_agent_candidates.py`: one-action confirmation with a
  no-show and a replacement; incomplete or invalid confirmations refused; nothing before the shift ends; a repeated confirmation
  changes nothing and counts once; stale revision refused; republication keeps the confirmed person and forbids silently
  dropping them; permissions (day manager, Saturday manager only on Saturday, admin; youth manager, other managers and
  volunteers refused); pending listed with days left and never inferred, also through the purge; last confirmed participation
  survives the purge and the purge is idempotent; corrections before and after the purge, never undone by the purge, moved
  forward only by attendance confirmed later; correction permissions and validation; case counts and corrections unchanged;
  every operational row of the date deleted, card notes and shares kept, old scheduling audit payloads stripped while recent and
  unrelated entries stay; agent facts equal the card's.
- Browser (isolated stack: database `mda_agent_ui`, API 8011 with its worker, web 5181, synthetic accounts, phone width):
  generate with circumstances, loading state, the proposal with before/after per ambulance and rule explanations, the
  agent-off limitation, locking a seat, a revised version with feedback and the lock honored, apply to the draft (version 1
  superseded), separate publication; on the card: guidance with author/validity, a sensitive note plus a separate practical
  guidance from the same form, a Saturday share of an excerpt with who/whom/until/status; the Saturday manager sees only the
  excerpt.
- Browser, attendance (same isolated stack, seeded with past published synthetic dates, phone width): the Thursday manager's
  hub card with the pending count; the pending list with days left (Thursday only); the review with everyone marked present;
  a no-show, a replacement found by name and set "in place of" the no-show; confirmation; an unchanged re-confirmation
  ("לא היה שינוי"); the cards (confirmed date, none for the no-show, the replacement's date, "מספר מקרים"); a correction with a
  reason shown on the card; the Saturday manager sees and confirms only Saturday, and is refused on Thursday (and vice versa);
  the agent's facts for the next Thursday equal the cards.

- Browser, 2026-12-05 (isolated stack, phone width): the exception approval from the proposal (fixed: it reloaded a
  non-existent proposal and showed "ההצעה לא נמצאה"); the stale banner naming what changed ("אישורי החריגה") and "בנייה
  מחדש" producing a proposal that includes the approved trainee; the repair diff (+ for the refill, a struck-through removal
  with its reason); the boarding-position fact now matches the list (fixed: it counted only unseated people). After a real
  purge of the UI database: the home-day manager opens cards (confirmed date kept) and the trainee list; after a home-day
  change the former manager gets "הפרופיל לא נמצא" and the trainee leaves their list. Tests: `tests/test_card_access.py`.

- Browser, 2026-12-05 after the develop merge: proposal-version comparison ("שינויים מהגרסה הקודמת" with each added seat
  and the reason "בחירת המנהל/ת"; the second version was created through the choices API because the panel has no
  manager-choice control and, with the agent off, a revision rebuilds identically); revoking a Saturday share from the card
  (status "בוטל"; the Saturday manager then gets "not found" and no excerpt); desktop width (1280 px: the app's centered
  single column, nothing clipped); a dark OS preference (the app has no dark theme: pages and form controls stay in the light
  theme, legible, no half-dark controls).

- Manager workflow, end to end in the browser on 2026-12-06 (isolated stack, phone width, signed in through the login
  form, agent off), all through the UI:
  1. Generate with circumstances. With the agent off, the contested places stay open, with a rule explanation per person
     ("הסוכן לא בחר; המקום נשאר לבחירת המנהל/ת").
  2. New "בחירה ידנית" for the shift, saved as version 2 ("+" seats, reason "בחירת המנהל/ת", diff from version 1).
  3. Lock one seat and give feedback, then "בקשת גרסה מתוקנת" gives version 3: the lock is held, the feedback is shown on
     that version only, the diff lists what dropped out, and the open places return to the manager.
  4. Manual choice again: the locked person is not offered. Version 4's diff shows only the additions.
  5. Apply ("הוחל על הטיוטה. הפרסום נפרד"), then the board's separate "פרסום הסידור"; both confirm first.
- Manager choice API hardened (found while adding the UI): it keeps the version's locked seats and locked boarding entries,
  refuses to "choose" a locked person (`locked_seat`), and refuses a stale proposal (`proposal_stale`, the same check as
  apply) instead of silently taking a fresh fingerprint. Test: `test_a_manager_choice_keeps_locks_and_is_refused_on_a_stale_proposal`.

- D-103 review workflow (2026-12-08): `tests/test_agent_workflow.py` (26 tests, scripted model) covers the path through
  every node, the conditional skip of the boarding node, the boarding order being followed and trainees having to be on
  it, retries of both LLM nodes, the fallback when the model never passes or is off, rejection marks as data for the
  next round (kept seat locked, rejected seat refused, comment passed, never a card note), the 3-round limit and the
  manager finishing by hand, approval applying to the draft, a stale approval refused with the run still waiting,
  marks limited to the version's own seats, apply/revise routed into the loop, the pause surviving across processes
  (Postgres checkpoints), and the purge deleting a run's saved state. Browser (isolated stack, agent off, phone width):
  generate → round 1 with keep/reject marks and a comment → round 2 honouring them (lock, rejection reason, comment,
  diff) → approve (applied to the draft) → separate publication.

### Implemented but not verified
- **OpenRouter (D-104), mocked only:** `tests/test_agent_openrouter.py` (16 tests, mocked HTTP) checks the request
  (strict schema, schema-honouring providers only, a generic client name), parsing, every failure code, the mode
  switch, the whole review workflow through the adapter, and a rate-limited free model leaving a usable proposal. No
  real OpenRouter call has been made (no key).
- **UNVERIFIED: the D-103 workflow with the real model.** Each Generate now makes up to two kinds of model calls
  (boarding order, schedule; each up to 3 tries), so latency and cost per proposal are higher than the old single call;
  not measured. Not clicked in the browser: the three-rejection ending notice and a manual takeover during the loop
  (both covered by tests).
- **UNVERIFIED: any real Claude call.** No `ANTHROPIC_API_KEY` on this machine (2026-12-06). Ready to run:
  `tests/test_agent_live.py`. It checks that the configured model id is valid (`models.retrieve`), then runs the scenarios
  through the real pipeline on the synthetic test world: competing candidates; revision with feedback and a lock; guidance
  affecting mentor–trainee pairing; coordinated Saturday shifts; and an unknown model id, which must leave a usable partial
  proposal. The report (`MDA_AGENT_LIVE_REPORT`) gives per scenario the model the API reported, calls, attempts, latency,
  tokens, API success versus a useful, fully checked proposal, and quality notes (paired, followed feedback, lock held).
  The harness was dry-run with a scripted model (all scenarios pass); the real model has not been called. Each call
  records model, stop reason, latency and token usage (`ClaudeLLM.calls`; no prompt or answer text).
- A dark theme does not exist in the app (pre-existing); adding one is separate design work.
- A manager-choice control in the proposal panel (the API exists; not in the UI).
- The purge on a real-sized database (tested on synthetic data only), and the attendance screen's "removed/added since
  confirmation" labels in the browser (covered by API tests).

### Remaining work
1. Real-model evaluation on synthetic dates once a key is available; prompt tuning from the results.
2. A date-level screen listing all exception approvals (approval from the proposal view exists).
3. Step 7: compare the agent's proposal with what the manager published (feedback and match %).
4. ~~Resolve the migration ids against `develop`~~ — done 2026-12-05 (0005–0010; see "Migrations"). Remember Me must take the next free id when it integrates.
5. Optional: a reminder notification to the date's manager a few days before unconfirmed attendance is purged (today the hub
   card and list show it; nothing is sent).
6. Delete the retired full-LLM modules (`graph.py`, `pipeline.py`, `validate.py`, prompts `order_v1`, `crews_v1/v2`,
   `select_v1`) when Adi agrees.

### Unresolved product decisions
1. ~~Republication notifications~~ — decided 2026-12-05: only affected volunteers are notified (D-62 revised).
2. **Real data to the model:** short ids are not anonymization of free text (guidance, circumstances, feedback can contain
   names); agent mode stays off in production until this is decided.
3. **Precedence between preference inputs** (not blocking; the agent explains and marks uncertainty): last-participation gap
   versus guidance; a trainee's waiting on the boarding order versus fewer rides.
4. ~~Card visibility after the purge~~ — decided 2026-12-05 (D-98): day managers always see their home-day volunteers' cards.
5. ~~Production migration state~~ — verified 2026-12-05: production is at develop's 0004; see "Migrations".
6. **Confirm:** proposals append evening trainees to the boarding order (shown in the diff) so D-88 stays consistent; and a
   repair may propose a broader mentor move for any ambulance in scope with trainees and no mentor, even when that gap existed
   before the repair (always marked "broader", applied only by the manager).

## Inputs to the agent and what reaches the model

| Input | Role |
|---|---|
| Eligibility and capacity | Hard constraints in code. |
| Existing assignments, boarding entries, locks | Fixed; existing unseated boarding entries take trainee places first. |
| Approved double-shift exceptions | Explicit authorization only (D-91). |
| Last confirmed participation | Preference for mentors and youth; attendance confirmed by the date's manager or a correction (D-97); "unknown" when none. `attendance_pending` says how many recent scheduled shifts are not confirmed yet (unknown, not absent). |
| Trainee history | Case count ("מספר מקרים", journal cases plus corrections), days since the last case; boarding-only places and late cancellations of the last 60 days. |
| Active card guidance | Contextual preference, all levels, including mentor–trainee pairing (D-94). |
| Circumstances, revision feedback | Information for this run only. |

What reaches the model (stored on the proposal as `candidates`; `id_map` with people, ambulances and guidance ids stays on the
server): per shift the ambulances (short key, capacity, free places, operator, who is seated by short id), the candidates, the
existing boarding order and the D-88 ambulance order; per person (short id) level, `last_participation_days_ago` or "unknown",
`attendance_pending`, trainee case facts, boarding-only and late-cancellation recency (60 days), self/manager registration, arrival time and the texts of
active guidance (with refs); Saturday either-shift people and approvals; the circumstances, the revision feedback and the previous
version's seats. Never names, user ids, emails, phones, sensitive notes or their shares, or mentor feedback. Short ids are not
anonymization: free text written by managers can still identify people.

## Migrations (integrated with develop 2026-12-05)

- **Chain on this branch after merging `origin/develop` (266e8fb):**
  `0001_initial_schema → 0002_password_reset_and_google → 0003_sso_registration → 0004_sso_draft_lifecycle` (develop's,
  unchanged) `→ 0005_volunteer_participation → 0006_schedule_proposals → 0007_shift_exceptions_and_fill_proposals →
  0008_card_notes → 0009_proposal_versions_and_repairs → 0010_confirmed_attendance → 0011_review_workflow`. One head
  (0011). 0011 adds the LangGraph checkpoint tables (langgraph-checkpoint-postgres 3.2.1 SQL, frozen) and
  `schedule_proposals.thread_id` / `review`; the new runtime dependency is pinned in `requirements.txt`. The six agent migrations
  were renumbered from 0003–0008 and kept separate.
- **Production (read-only inspection 2026-12-05):** develop's 0001–0004, byte-identical files, `alembic_version` = 0004, none of
  this branch's tables. A release of this branch runs 0005–0010 on top.
- **Verified on isolated databases (synthetic data):** fresh install to 0010 (`alembic check`: no drift); a database built and
  seeded at 0004 with develop's own code (240 synthetic volunteers, 32 dates, 3,190 registrations, 75 rides, 20 mentoring
  summaries, a published schedule with boarding entries, an SSO draft, a session) upgraded to 0010 with all 37 existing tables
  unchanged (row count and content hash per table, over the columns that existed at 0004) and no attendance inferred; downgrade
  to 0004 gives the same tables, columns, data and schema (indexes, constraints, triggers) as a pristine develop 0004;
  re-upgrade keeps the data; the fresh and upgraded schemas are identical.
- **Tests adapted for the longer chain:** `tests/test_sso_drafts.py` downgrades inside tests; it now ends the test session's
  transaction first (otherwise the 0010 downgrade waited forever on its read lock) and rolls a refused downgrade back
  completely. `tests/test_previous_release_compat.py` passes with `MDA_PREVIOUS_BACKEND` pointing at develop's backend: the
  released code runs against the 0010 schema.
- **Migration id register (to avoid collisions between branches):** 0001–0004 develop; **0005–0011 this branch**. The next free
  id is **0012**. `feature/remember-me` still has `0005_remember_me` (revises 0004); it was removed from the release and is not on
  develop. Whichever of the two lands on develop second renumbers: if this branch lands first, Remember Me becomes `0012`
  revising `0011`; if Remember Me lands first, this branch's seven move up by one (`0006`–`0012`). Re-check develop's head
  immediately before either merge.
- Local databases still at old ids of other lines (`mda_test`, `mda_e2e` at Remember Me's 0005, `mda_compat_test` at 0004) are
  not touched; `mda_agent2_test` was at this branch's old "0008" and must be recreated, never stamped.
- **Renumbered 2027-01-02 (D-106):** production took `0005` for `drop_personal_notes`, so the ids above moved up by
  one: the agent migrations are `0006` to `0012` and Remember Me is `0013`.
- Re-check production before a release:
  `ssh root@165.22.16.233 'ls /opt/mda/migrations/versions; sudo -u postgres env PGOPTIONS="-c default_transaction_read_only=on" psql -X -d mda -Atc "select version_num from alembic_version"'`

## Personal data locations for the planned account erasure (new or changed on this branch)

Account erasure is a separate planned feature; nothing here implements it. It must cover:
- `volunteer_participation` (permanent): `user_id`, `carried_date`, `corrected_by_id`, `correction_reason` (free text).
- `shift_attendance` (60 days): `user_id`, `replaces_user_id`, `recorded_by_id`.
- `shifts.attendance_confirmed_by_id` (permanent, the confirming manager).
- `card_notes` (permanent, D-94): `subject_id`, `content` (free text, sensitive notes included), author ids;
  `card_note_shares`: `shared_with_id`, `excerpt`, `shared_by_id`.
- `schedule_proposals` (now 60 days): `created_by_id`, `applied_by_id`, `manager_instructions`, `feedback` (free text),
  `candidates` and `payload` (short ids, guidance texts), `id_map` (short id → user id).
- LangGraph checkpoint tables `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` (60 days, with the proposals): the
  workflow state per run, which holds the model request (short ids, guidance texts, circumstances), the id map
  (short id → user id) and the manager's marks and comments.
- `schedule_proposals.review` (60 days): the manager's decision, marks (user ids) and comment.
- `shift_pair_exceptions` (now 60 days): `user_id`, approver and revoker ids.
- Audit (`audit_events`): `participation_correction` (permanent; object = volunteer, dates from/to); `attendance_confirm`
  and the other scheduling actions (payload and object cleared after 60 days, actor kept).
- Unchanged but still personal: mentoring cases, assessments, summaries, personal notes and progress corrections (permanent
  by their own rules), notifications, sessions.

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
| R-16 | **Permanent participation history** (Adi, after Step 1 review): `volunteer_participation`, written at publication and cancellation, never purged by retention. Last-shift dates and `first_shift` stay exact; ride count and last ride date come from the permanent progress data (D-39). See D-99. |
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
4. LLM: build crews        LLM     seats per ambulance, operator-aware, per D-70 (no evening/reinforcement trainees: D-102)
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

Revised while building (D-100): a seated trainee may also be on the boarding order (D-70 orders trainees, seated or not), and seat order inside an ambulance is not checked because the board always displays mentor → youth → trainee.

A hard failure sends the error list back to Step 4, at most 3 tries, then status `failed` with the errors.

**`schedule_proposals`**: id, activity_day_id, kind (`full` / `replacement`), created_by, created_at, base_published_version_id, draft_edit_count_at_start, manager_instructions, prompt_versions, model, status (`queued`/`running`/`ready`/`failed`/`applied`/`discarded`), payload jsonb, validation jsonb, attempts.

Tests: one per hard rule, a soft warning that doesn't block, the retry limit (fake LLM).

**STOP:** review with Adi.

---

## Steps 3 and 4: LLM calls (fake client first, real model after Adi's factors)

**Prerequisite from Adi:** the factor list plus 3 or more real "it depends" cases. Until then, a clearly marked placeholder.

- **Step 3 (boarding order):** input = trainees from Step 1, notes (Step 2, when built), `manager_instructions`, approved factors. Tool `submit_boarding_order`: `[{"id": "t1", "rank": 1, "reason": "...", "uncertain": false}]`. Code checks: permutation of input ids, non-empty reasons; retry ≤ 3.
- **Step 4 (crews):** input = Step 1 output, Step 3 order, notes, instructions. Tool `submit_crews`, board-shaped: per shift, per ambulance the seated ids in D-70 order with reasons, then the remaining boarding order, plus `notes_for_manager`. Since D-88/D-102 the crews call seats mentors and youth volunteers only in the evening and reinforcement shifts (trainees only in the morning); trainee seats there come from the boarding order, and the validator previews them (`trainee_seats`) exactly as apply will build them.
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
