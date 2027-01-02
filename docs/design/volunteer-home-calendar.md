# Volunteer home: calendar-first home, "המשמרות שלי" and personal calendar — design specification (revision 3)

Status: **revision 6 — final decisions, rebase and reconciliation (§32). Rebased onto `origin/develop` `266e8fb`; backend, frontend, typecheck, build and migration checks pass. Implementation not resumed. Not pushed, merged or deployed.**
Branch: `feature/volunteer-home-calendar`, worktree `/Users/adikoren/Projects/mda/worktrees/volunteer-home-calendar`.
Base: `origin/develop` `266e8fb`, rebased in revision 6 (§32.6). Previous base `e798596`. Not pushed; not merged.
This document is the only design specification for this feature.

Conventions:

- **[V] Verified** — read in the repository (`e798596` plus commit `6fdd20a`), in `origin/develop`, in the agent branch `feature/agent-ai-proposals`, or in a test run. Line numbers refer to the file version named in the text.
- **[P] Proposed** — a rule or change this document recommends.
- **[D] Approved** — stated in review feedback. Not reopened.
- **[A] Assumption** — listed in §30.3.
- **[G] Gap** — a missing or contradictory requirement that needs a product decision (§18.3).

---

## 0b. Changes in revision 6 — read first

The final decisions, the rebase and the reconciliation are in §32, which is authoritative for this revision. Holiday notices use the approved wording and per-date deduplication keys (§32.5). The holiday guard is removed and operational flexibility applies (§32.2–§32.3). The Youth Manager shortcut is resolved by D-107 (docs/PERMISSIONS.md; §32.4, §32.11). The rebase is done (§32.6). Verification results are in §32.7.

## 0a. Changes in revision 5

Final design review. Details in §31. Summary:

- Holiday mornings stay manager-opened; holiday eves allow youth self-registration (§31.2).
- The fallback notifies managers. There is no action item, no acknowledgement and no new table (§31.3).
- Management shortcut `לניהול הסידור`, and managed-weekday dates in the calendar for Day Managers (§31.6).
- Approved Hebrew copy replaces the earlier wording (§31.5).
- Measure before ETag; neighbour prefetch not required (§31.7–§31.8).
- Accessibility gaps and the `HomeCalendar.tsx` split are required before release (§31.9).
- API fields that the UI does not read are flagged for removal (§31.10).
- Holiday guard removed. Operational flexibility after registration opens, the shortcut for authorized roles, and the notification-only fallback (§32).

## 0. Changes in revision 3

| Review item | Change |
|---|---|
| 1 Defect fix | Implemented as an isolated commit `6fdd20a` on this branch, with a regression test. The scheduling agent was checked first (§16.4). |
| 2 Independence | Reaffirmed (§6.1). Manual scheduling remains available with or without the agent. Calendar release does not wait for the agent. |
| 3 Holiday rules | Existing rules reviewed in docs, code and config. Holiday formats and eligibility are used as already defined. Contradictions and gaps reported individually (§18.3). The `holidays` library is integrated into `days`, not into a parallel mechanism (§18.4). |
| 4 Pre-registration override | Simplest solution found: the manager creates the exceptional date ahead of its window through a new `days` endpoint that wraps the existing `create_day`. No migration (§18.5). |
| 5 Approved decisions | All kept (listed in §30.1). |
| 6 Outputs | Blockers, contradictions, override approach, migration assessment, regression risks and final phases are in §18, §25, §26, §30 and the final report. |

Revision 2 changes (calendar-first home, shift list rules, refresh design, module layout) are kept as written. Their verification notes are in §16 and Appendix B.

---

## 1. Executive summary

The volunteer home currently shows one "השיבוץ הבא שלי" card, a list of registration dates and notifications. The feature replaces this with a calendar-first home, a list alternative, and automatic refresh.

- **No database migration is needed for the calendar.** All statuses are derived from existing tables and rules.
- **One read model** in a new `backend/app/calendar/` domain, with two read-only endpoints: `GET /api/me/calendar` (bounded month data) and `GET /api/me/shifts` (complete upcoming list). Both use one service function.
- **Scheduling agent independence:** the calendar reads only officially published schedules, however they were produced.
- **Defect fixed (commit `6fdd20a`):** a volunteer who cancelled their own assignment was reported as `unassigned` by a later publication. One filter in `_snapshot` removes the spurious notification. Regression test included.
- **Holidays:** the approved `holidays` library identifies dates. Existing kinds and formats decide the operational meaning. Four gaps need decisions (§18.3). The most important is a contradiction: holidays are currently created automatically as ordinary days.
- **Pre-registration override:** a Day Manager creates the exceptional date before its window opens. The existing `create_day` service already supports the kind and shift types. Only a route is missing. No migration.

---

## 2. Objectives and non-goals

### Objectives

- Calendar-first home page with a list alternative. Both read one authoritative state.
- Personal list **המשמרות שלי** of upcoming relevant shifts.
- Automatic refresh while the home page is open.
- Holiday identification that feeds the existing `days` classification and formats.
- Preservation of notices, required actions, notification access and navigation.

### Non-goals

- No change to scheduling, eligibility, registration timing, publication or cancellation rules (except the approved defect fix, done).
- No new registration or editing form in the calendar. Actions open existing screens.
- No projected or synthetic activity dates.
- No separate historical archive. No retention change.
- No offline calendar, offline registration or IndexedDB for personal scheduling data.
- No WebSockets or SSE.
- No Google Calendar integration, OAuth scope, token or table.
- No training, education or station event types (the module leaves room for them; nothing is built).

---

## 3. Current system analysis

### 3.1 Stack and conventions [V]

- Backend: FastAPI, SQLAlchemy 2, Alembic, PostgreSQL. Modular monolith in `backend/app/`: `access`, `accounts`, `admin`, `audit`, `core`, `days`, `mentoring`, `notifications`, `registration`, `scheduling`.
- Frontend: React 18, React Router 6, Vite. Runtime dependencies: `react`, `react-dom`, `react-router-dom` only (`frontend/package.json`).
- Backend runtime dependencies (`backend/requirements.txt`) do not include `holidays`. It is approved for integration; the version is pinned when added (§18.7).
- Tests: pytest on a database whose name ends in `_test` (`backend/tests/conftest.py:40`). Frontend unit tests with `node --test tests/`. E2E with Playwright, `phone` and `desktop` projects, synthetic `@example.test` accounts.
- Time: UTC instants; local wall clock Asia/Jerusalem via `local_dt`, `local_midnight_after`, `local_today` (`core/timeutil.py`). Weekday 0 = Sunday (D-01).

### 3.2 Decisions in force that matter here [V]

| Decision | Effect |
|---|---|
| D-04 | Holidays use the registration template of their weekday. |
| D-05 | Day kind is classified manually. Kind changes only before any activity on the date. |
| D-46 | Sunday–Friday morning shifts are created hidden (`self_selectable = false`). A manager opens them. Saturday morning is always open. |
| D-59 / D-60 | Publication moves a date from registration to schedule. No late request joins after publication. |
| D-61 / D-62 | Volunteer cancellation is recorded in `assignment_cancellations`. Republication notifies only real changes. |
| D-63 | "השיבוץ הבא שלי" = nearest live assignment that has not ended. |
| D-64 | Retention: 60 days after the last shift ends; schedule rows deleted; version header kept with `purged_at`. |
| D-65 | A cancelled registration choice is an explicit state ("בוטל"). |
| D-66 | A recorded assignment grants access to that date's schedule with no time window. |
| D-67 | Shift types per date. Evening mandatory. Reinforcement refused on Friday, Saturday, holiday and holiday eve. |
| D-76 / D-77 | One self-service rule set, Admin included. Labels in `lifecycle.ts`; the server decides rights. |
| D-81 | Saturday: every active volunteer with a level may register and see Saturday. |
| D-85 | Activity dates are created automatically when their registration window opens. |
| D-86 | Automatically created Saturdays get morning and evening. Automatically created Sunday–Friday dates get evening only. **Holiday mornings remain a manager action.** |
| D-41 / D-44 | Offline drafts for the journal only. API responses never cached. |
| D-42 | Persistent notice when push is off. |

### 3.3 Current volunteer home [V]

`frontend/src/pages/Volunteer.tsx`, `Home()` (lines 111–253): header; `NotificationNotice` (`Journal.tsx:919`); `נדרשת פעולה` (direct-add confirmations, `:153–165`); `השיבוץ הבא שלי` (`GET /api/me/next-assignment`, `:167–189`); `הרשמה למשמרות` (`GET /api/registrations`, `:191–228`); `הודעות` (`:230–244`); quick links.

### 3.4 Registration, schedule and history reads [V]

- `GET /api/registrations` (`registration/router.py:34`): future dates only, at most 60 days (`:41–42`).
- `GET /api/schedule?start&end` (`scheduling/router.py:35`): published dates, at most 120 days, no personal status.
- `GET /api/schedule/{day_id}` (`scheduling/router.py:55`, `views.py:75–120`): full crew with names; phone numbers for managers. The calendar must not reuse it.
- `GET /api/me/history` (`views.py:244–265`): viewer's published assignments only.

### 3.5 Publication and cancellation [V]

- `_ensure_draft_locked` (`scheduling/service.py:88`): copies the last publication into a draft; live assignments (`:115`) and live boarding (`:119`) only.
- `publish()` (`service.py:573`): locks the day; checks `expected_edit_count`; **refuses a publication with no draft edits (`409 nothing_to_publish`, `:587–588`).**
- `_snapshot` (`service.py:460`): Assignment query at line 471 — **now filtered with `live_assignment()` (commit `6fdd20a`)**. Boarding at `:474` already used `live_boarding`.
- `_day_schedule_changed` (`service.py:641`); `_publication_notifications` (`:654`) writes outbox rows with `dedup_key = publication:{version}:{user}`.
- Event text: `unassigned` → "השיבוץ שלך בוטל" (`notifications/outbox.py:25`).
- Volunteer cancellation: `scheduling/cancellations.py:30` notifies managers only (`volunteer_cancelled`).
- Live predicates: `scheduling/liveness.py:12` (`live_assignment`), `:21` (`live_boarding`), `:30` (`is_cancelled`).

### 3.6 Offline [V]

- Journal drafts only (`frontend/src/offline.ts:48–62`). Shell-only service worker cache; `/api/` never cached (`frontend/public/sw.js`).
- `frontend/src/main.tsx:32–39`: offline sessions see `OfflineHome` except on `/journal` and `/mentor`.

### 3.7 Push and service worker [V]

- `sw.js` `push` handler shows a notification from a generic payload. It does not message open pages.
- `notificationclick` focuses or opens a same-origin window.
- `backend/app/notifications/push.py:71` `send()`: "The payload carries no personal data."

### 3.8 Background requests and sessions [V]

- Frontend: `api.get(url, background)` sets `X-MDA-Background: 1` (`frontend/src/api.ts:32–37`, `:59`).
- Backend: `access/dependencies.py:18` defines the header; lines **58–61** skip the `last_activity_at` update for background requests. Polling does not extend the 30-day idle session (`core/config.py:18`).

### 3.9 Design language [V]

- Tokens in `frontend/src/styles.css:2–13`. "No green outside the WhatsApp logo" and "notices are neutral, not yellow" (`:9–10`). The calendar status palette is approved separately (§9.2). Brand rules are unchanged.

---

## 4. Relevant repository files

| Area | File | Key symbols |
|---|---|---|
| Actor, auth | `backend/app/access/context.py`, `access/dependencies.py` | `Actor`, `get_active_actor` (`:66`), `now_dep` (`:21`), background header (`:18`, `:58–61`) |
| SQL predicates | `backend/app/access/queries.py` | `published_schedule_visible` (`:19`), `registerable_days` (`:58`, Saturday by weekday `:71`), admin listing (`:63`) |
| Policies | `backend/app/access/policies.py` | `require_manage_day` (`:63`, weekday managers or admin), `is_published_assignee` (`:74`), `can_view_published_schedule` (`:100`), `can_register_for_day` (`:158`) |
| Self-service rules | `backend/app/registration/service.py` | `shift_state` (`:25`), `self_service_rights` (`:41`), `window_state` (`:65`), `registration_view` (`:93`) |
| Schedule API | `backend/app/scheduling/router.py` | `GET /schedule` (`:35`), `GET /schedule/{day_id}` (`:55`), `GET /me/next-assignment` (`:95`), `POST /manage/days/{id}/shifts` (`:250`), `POST /manage/shifts/{id}/unassign` (`:340`) |
| Read models | `backend/app/scheduling/views.py` | `day_summary` (`:20`), `published_schedule` (`:75`), `my_history` (`:244`) |
| Cancellation | `backend/app/scheduling/cancellations.py` | `volunteer_cancel` (`:30`), `next_assignment` (`:87`) |
| Liveness | `backend/app/scheduling/liveness.py` | `live_assignment` (`:12`), `live_boarding` (`:21`) |
| Drafts, publication | `backend/app/scheduling/service.py` | `_ensure_draft_locked` (`:88`), `publish` (`:573`), `_snapshot` (`:460`), `_day_schedule_changed` (`:641`), `_publication_notifications` (`:654`) |
| Models | `backend/app/scheduling/models.py`, `registration/models.py`, `days/models.py` | `ScheduleVersion` (`:23`), `Assignment` (`:75`), `AssignmentCancellation` (`:100`), `BoardingEntry` (`:115`); `Registration` (`:11`), `RegistrationChoice` (`:30`), `Invitation` (`:66`); `ActivityDay` (`:54`), `Shift` (`:76`) |
| Day kinds | `backend/app/core/types.py` | `DAY_KINDS` (`:24`), `SPECIAL_DAY_KINDS` (`:25`) |
| Days service | `backend/app/days/service.py` | `ORDINARY_SHIFTS`, `SPECIAL_SHIFTS`, `shift_templates_for`, `allowed_shift_kinds` (`:53`), `default_kind` (`:62`), `create_day` (`:176`), `generate_days` (`:202`), `day_has_activity` (`:216`), `change_kind` (`:230`), `compute_timing` (`:109`), `opens_by_default` (`:132`), `build_shift` (`:139`) |
| Auto-open | `backend/app/days/auto_open.py` | `auto_shift_kinds` (`:~33`), `candidate_dates` (`:51`), `due_dates` (`:59`), `ensure_open_dates` (`:73`; creates with `create_day(..., shift_kinds=auto_shift_kinds(d))`, skips existing dates) |
| Admin day routes | `backend/app/admin/router.py` | `PATCH /api/days/{id}/timing` (`:215`), `PATCH /api/days/{id}/kind` (`:226`, guard `require_manage_day`), `POST /api/admin/days/generate` (`:317`, admin only, default kind) |
| Retention | `backend/app/scheduling/retention.py` | `expired_day_ids` (`:19`), `purge_expired` (`:28`) |
| Notifications | `backend/app/notifications/outbox.py`, `push.py`, `push_router.py` | `EVENT_TEXT_HE` (`outbox.py:16`), `enqueue` (`:38`), `send` (`push.py:71`) |
| Time | `backend/app/core/timeutil.py` | `local_dt` (`:25`), `local_midnight_after` (`:30`), `local_today` (`:39`) |
| Frontend routes | `frontend/src/main.tsx` | `/register/:dayId` (`:58`), `/schedule/:dayId` (`:60`), `/notifications` (`:66`), `/manage/:dayId` (`:76`), `/admin/calendar` (`:82`) |
| Home and day screens | `frontend/src/pages/Volunteer.tsx` | `Home` (`:111`), `RegisterDay` (`:263`), `ScheduleView` (`:515`) |
| Admin UI copy | `frontend/src/pages/admin/Admin.tsx` | line 169: "חגים מסומנים ידנית … עדיין אין חיבור ללוח חגים" (to update, §18.7) |
| Shared lifecycle, labels | `frontend/src/lifecycle.ts`, `frontend/src/he.ts` | `dayLifecycle` (`:38`); `he.ts` kind labels `holiday` = "חג", `holiday_eve` = "ערב חג" (`:11–12`) |
| API client | `frontend/src/api.ts` | `request` (`:32`), `api.get(url, background)` (`:59`) |
| Tests (closest) | `backend/tests/test_auto_open.py`, `test_calendar.py` (day timing, kind changes), `test_shift_setup.py`, `test_cancellation.py`, `test_publication_notifications.py`, `test_republication_after_self_cancel.py` (new, committed) | |

---

## 5. Architecture and module responsibilities

### 5.1 Layers [V]

```
Routers (FastAPI) → Services (write rules, locks, outbox) → Models (SQLAlchemy)
        │                       │
        └── access/policies (single object), access/queries (SQL predicates)
```

Rules kept: deny by default; lists use `access/queries.py`; single objects use `access/policies.py`; time passed in (`now_dep`); outbox rows written in the caller's transaction.

### 5.2 `backend/app/calendar/` — read-only composition domain [P]

```
backend/app/calendar/__init__.py   # package marker
backend/app/calendar/service.py    # shift_states(), personal_calendar(), upcoming_shifts()
backend/app/calendar/router.py     # GET /api/me/calendar, GET /api/me/shifts
backend/app/calendar/schemas.py    # response models
```

It composes information from authoritative domains and decides nothing new. It must **not** own or duplicate volunteer profiles, personal information, registration records, assignments, mentoring data, participation statistics, eligibility rules or holiday rules. It creates no tables and writes nothing.

Dependencies go one way: `calendar` imports `access`, `registration` (rules), `scheduling` (liveness only), `days` (kind and timing) and `core`. No other domain imports `calendar`. Removing the module is one `include_router` line.

### 5.3 Date creation and the manager's pre-registration endpoint [P]

A new file `backend/app/days/router.py` holds one route: `POST /api/manage/days` for a Day Manager (§18.5). It calls the existing `days.service.create_day`. Placing it in `days` avoids editing `scheduling/router.py`, which the agent branch also changes (§6.3, G3).

### 5.4 Holidays: `backend/app/days/holidays.py` [P]

- Identification only: holiday dates and names from the `holidays` library, filtered by the approved scope (§18.2).
- Mapping from a date to a classified kind uses the existing kinds and rules.
- The calendar reads `ActivityDay.kind` and shifts. It never calls the library to decide operational meaning.

### 5.5 Diagram

```mermaid
flowchart TB
    subgraph Frontend
      HOME[Home: notices, actions, view switch] --> CAL[PersonalCalendar]
      HOME --> LIST[MyShiftsList]
      CAL --> SHEET[DateSheet]
      LIST --> API
      CAL --> API
      SHEET --> NAV[Existing screens]
      REFRESH[Refresh: poll, visibility, online, push message] --> API
    end
    subgraph Backend
      API[GET /api/me/calendar, GET /api/me/shifts] --> SVC[calendar/service.shift_states]
      SVC --> RULES[registration rules, scheduling/liveness,<br/>access/queries, days kind and timing]
      SVC --> DB[(Existing tables, read only)]
      MGR[POST /api/manage/days] --> CREATE[days/service.create_day]
    end
    PUSH[Web Push from worker] -.-> SW[sw.js push event] -.-> REFRESH
```

---

## 6. Git integration and independence

### 6.1 Independence from the scheduling agent [D] + [V]

- The calendar reads only the published schedule (`latest_published_version_id` and live predicates). It never reads drafts, proposals or agent tables.
- It works whether an assignment came from manual scheduling, a proposal, the agent or any other authorised workflow.
- Manual scheduling remains available with or without the agent.
- The calendar can be built, tested and released from `develop` alone. Calendar release does not wait for the agent.

### 6.2 Holiday phase dependency [P]

- The calendar does not depend on holiday work. It shows whatever `kind` and shifts exist.
- Holiday work changes how **new** dates are classified and created. It does not change how the calendar reads them.

### 6.3 Git integration risks (not architectural) [V]

| # | Risk | Evidence | Handling |
|---|---|---|---|
| G1 | Migration numbering | `origin/develop` now has `0001`–`0003` and `0004_sso_draft_lifecycle.py`. The agent branch has `0003_volunteer_participation.py` (same `down_revision` `0002`) and `0004`–`0006`. | The calendar adds no migration. Holiday work adds none (§18.6). Other migrations take the next free number at merge time. |
| G2 | Decision numbering | `D-90` means "Resend only" on develop and "double-shift approvals" on the agent branch. The agent branch also uses `D-95`, `D-96`. | Next free number assigned at merge. |
| G3 | Shared files | The agent branch changes `scheduling/router.py`, `scheduling/service.py`, `scheduling/cancellations.py`, `notifications/worker.py`, `main.py`. | Calendar: one `include_router` line in `main.py`. Manager endpoint in `days/router.py` (§5.3). Defect fix: one line in `service.py` (committed). |
| G4 | Base is behind develop | `origin/develop` = `7f50117`, six commits past this branch's base `e798596`. The newer commits add SSO and auth, a migration, and `config.py`, `worker.py`, `DEPLOYMENT.md` changes. | Rebase or merge onto `origin/develop` before release (P8). Not done now (no merge without approval). |
| G5 | Main checkout | `/Users/adikoren/Projects/mda/youth-platform` (branch `feature/agent-ai-proposals`) has uncommitted work from another session. | Not touched. |
| G6 | Agent branch commits | Agent commits are local and unpushed. | Out of scope. Nothing is pushed from this branch. |

Merge order (D-M1, §30.1) is a git decision, not a technical prerequisite for the calendar.

---

## 7. Requirements traceability

| ID | Requirement | Where |
|---|---|---|
| FR-1 | Calendar is the default home view; list is an alternative; choice remembered | §8.1, §8.5 |
| FR-2 | No registration or assignment lists under the calendar | §8.2 |
| FR-3 | Actions reached by selecting a date | §8.4 |
| FR-4 | Notices, required actions, notification access preserved | §8.1 |
| FR-5 | List: future published assignments; open registrations; closed-but-unpublished registrations | §10.2, §11.2 |
| FR-6 | List excludes published-not-assigned, cancelled, completed, unpublished-unassigned, proposals; immediate after publication; per shift | §10.2 |
| FR-7 | Upcoming list not limited to the displayed month and not silently truncated | §11.2, §21 |
| FR-8 | White card; shift information right; status label and icon left; no card colour | §8.3 |
| FR-9 | Monthly grid with Sunday first, today, selection, accessibility, mobile, Hebrew RTL | §8.2, §8.4, §9.4 |
| FR-10 | Dedicated `backend/app/calendar/` domain, no tables | §5.2 |
| FR-11 | Calendar independent of how the schedule was produced | §6.1, §10.1 |
| FR-12 | Automatic refresh: push, 15-second visible polling, return, actions, boundaries, reconnect | §14 |
| FR-13 | Polling without push; paused when hidden; no overlapping or stale responses; no session extension | §14.3 |
| FR-14 | Calendar palette, dedicated status icons, dark-grey selection, no red in calendar | §9.2–§9.4 |
| FR-15 | Approved Hebrew terms | §8.6 |
| FR-16 | Grey only for existing relevant dates; no projection; holiday labels never imply shifts | §10.1, §18.8 |
| FR-17 | Admin sees all existing dates and published schedules; personal icons only for own assignments | §17.2 |
| FR-18 | Holiday identification in `days/holidays.py` with the `holidays` library; operational rules stay in `days` | §18 |
| FR-19 | Manager can configure an exceptional date before its registration opens | §18.5 |
| FR-20 | Retention: no archive; purged dates never read as "not assigned" | §19 |
| FR-21 | Republication defect: verified by test and fixed in isolated commit | §16 |
| FR-22 | Self-cancel: confirmation on existing screen; refresh; no extra volunteer notification | §10.4 |
| FR-23 | Offline online-only; stale data never presented as current | §15 |
| FR-24 | Google Calendar not implemented | §23 |

---

## 8. Calendar-first experience and wireframes

### 8.1 Home page structure [P]

Top to bottom, for every volunteer and for the Admin:

1. Header: `שלום, {name}`, home weekday and level (unchanged).
2. `NotificationNotice` when push is off (D-42). Visible in both views.
3. `נדרשת פעולה` (unchanged).
4. View switch: `לוח שנה` | `רשימה`. Calendar when no choice is stored.
5. The selected view (§8.2 or §8.3).
6. Notifications entry: one row `הודעות` with the first line of the latest message, linking to `/notifications`.
7. Quick links (history, journal, notes for trainees), unchanged.

Removed from the home page: the "השיבוץ הבא שלי" card (endpoint kept) and the registration rows. Their actions move to the date sheet and the list cards. Bottom navigation (`ui.tsx:130`) unchanged.

### 8.2 Calendar view (default) [P]

```
┌──────────────────────────────────────┐
│ שלום, דנה                    [נוער]   │
│ ⚠ ההתראות כבויות — להפעלה ›            │  NotificationNotice (unchanged)
│ נדרשת פעולה (if any)                  │
├──────────────────────────────────────┤
│  [ לוח שנה ● ]  [ רשימה ]               │  view switch (calendar default)
├──────────────────────────────────────┤
│   ‹     דצמבר 2026     ›     [היום]     │
│  א    ב    ג    ד    ה    ו    ש       │
│  ·    ·    1    2    3    4    5       │
│  6    7   [8]   9   ✓10  11   ◌12       │
│ ...                                    │
│ ■ פורסם  ■ ההרשמה פתוחה  ■ ממתין לפרסום │  legend
│ ■ ההרשמה טרם נפתחה  ✓ שובצת  ▤ נרשמת   │
│ ✕ לא שובצת  · ללא פעילות                │
├──────────────────────────────────────┤
│ הודעות: "{latest message}"   ›          │
│ הסברים ותמיכה                           │
└──────────────────────────────────────┘
```

No registration or assignment list is rendered under the grid. Selecting a date opens the date sheet (§8.4).

### 8.3 List view and card rules [P]

```
┌──────────────────────────────────────┐
│ [ לוח שנה ]  [ רשימה ● ]                │
│ המשמרות שלי                              │
│ ייתכנו שינויים בשיבוצים. במקרה של שינוי   │
│ יישלח אליך עדכון.                        │
│ ┌──────────────────────────────────────┐ │
│ │ יום שלישי 08.12.26        ✓ שובצת     │ │  shift info right · status left
│ │ משמרת ערב · 15:00–23:00              │ │
│ │ הגעה 14:30 · לצפייה בסידור ›          │ │
│ └──────────────────────────────────────┘ │
│ ┌──────────────────────────────────────┐ │
│ │ יום שבת 12.12.26        ▤ נרשמת        │ │
│ │ משמרת ערב · ההרשמה פתוחה              │ │
│ │ עדכון הרשמה ›                         │ │
│ └──────────────────────────────────────┘ │
└──────────────────────────────────────┘
```

- White card (`--card`), existing radius and spacing. **No status colour on the card.**
- Shift information on the right (inline start in RTL). Status label and icon on the left (inline end).
- One card per **shift**. A shift that is excluded (§10.2) is not shown, even when another shift on the same date is shown.
- Labels: `שובצת`, `נרשמת`, `ממתין לשיבוץ`, `המשמרת מתבצעת`. Meaning never rests on colour alone.
- Empty state: `מתי המשמרת הבאה שלך? מתגעגעים אליך בתחנה ❤️` (`Volunteer.tsx:170`).

### 8.4 Calendar cell and date sheet [P]

> Revision 5 (§31.6, §31.9): the sheet adds the management shortcut `לניהול הסידור` when `links.manage` is true; focus is trapped inside the sheet and restored to the opening cell on close.

Cell: day number; lifecycle background (§9.1); personal icon (§9.3). Accessible name includes the date and both labels. Dates with no relevance carry no information and are not interactive.

Date sheet (`role="dialog"`, `aria-modal`, focus trapped, `Esc` closes and returns focus to the cell). Own data only, one section per shift:

| Scenario | Sheet content | Action (existing screen) |
|---|---|---|
| Existing date, registration not open | `ההרשמה טרם נפתחה` and opening time | none |
| Open, not registered, permitted | `עדיין לא נרשמת` | `להרשמה` → `/register/:dayId` |
| Open, registered | `נרשמת`, `ההרשמה פתוחה` | `עדכון הרשמה` → `/register/:dayId` |
| Closed, registered, unpublished | `נרשמת`, `ממתין לשיבוץ`, `טרם פורסם סידור` | `לפרטים` → `/register/:dayId` |
| Closed, not registered, late request allowed | `ההרשמה נסגרה` | `בקשה להרשמה באיחור` → `/register/:dayId` |
| Published, assigned | `שובצת`: ambulance, hours, arrival | `לצפייה בסידור` → `/schedule/:dayId` |
| Published, registered, not assigned | `לא שובצת`, per shift | `לצפייה בסידור` when permitted |
| Published, not registered | the schedule is published; no personal outcome | `לצפייה בסידור` when permitted |
| Cancelled by volunteer | `בוטל` and time | none |
| In progress | `המשמרת מתבצעת` | `לצפייה בסידור` |
| Unpublished, shift ended | `טרם פורסם סידור` | none |
| Purged (older than 60 days) | `פרטי השיבוץ לא זמינים עוד`; registration facts shown | none |

Footer when the last refresh failed: `הנתונים עשויים להיות לא מעודכנים` (§14.3). The sheet has no forms.

### 8.5 View switch and persistence [P]

- Two buttons with `aria-pressed`: `לוח שנה` and `רשימה`.
- `localStorage` key `mda.home.view`, values `calendar` or `list`. Missing or unknown values resolve to `calendar`.
- Per device. Not sent to the server.
- Switching does not refetch fresh data.
- Route alternative (`/calendar`) rejected for v1 (§24).

### 8.6 Hebrew copy [D] + [P]

> Revision 5: superseded by §31.5 (approved table). The `טופל` acknowledgement is not part of the design (§31.3).

Approved, used verbatim: `המשמרות שלי`, `שובצת`, `נרשמת`, `ממתין לשיבוץ`, `טרם פורסם סידור`, `לא שובצת`, `ההרשמה פתוחה`, `ההרשמה טרם נפתחה`, `עדכון הרשמה`, `לצפייה בסידור`, `המשמרת מתבצעת`, `בוטל`.

General notice (approved): "ייתכנו שינויים בשיבוצים. במקרה של שינוי יישלח אליך עדכון."

Proposed, awaiting approval (§30.1 D-J): `הנתונים עשויים להיות לא מעודכנים`; `אין עדכון אחרון מהשרת. נסו לרענן.`; the release note (§28).

### 8.7 Admin variant [P]

- Same layout and default view.
- Calendar shows **every existing activity date** with lifecycle and publication state (§17.2).
- Personal icons refer to the Admin's own assignments and registrations only.
- Sheet links (`לצפייה בסידור`, `לניהול היום`) appear only when the server reports the permission.

---

## 9. Status model

### 9.1 Cell lifecycle (per date) [P]

| Order | Condition | `lifecycle` | Background | Note |
|---|---|---|---|---|
| 1 | published and not purged | `published` | published | Not "assigned". |
| 2 | published and purged | `published_archived` | none | Schedule rows deleted (§19). |
| 3 | unpublished, `now < registration_opens_at` | `not_open` | not-open | Existing date only. |
| 4 | unpublished, `opens_at ≤ now < closes_at`, and a selectable shift not yet started | `open` | open | Aggregated over shifts. |
| 5 | unpublished, `closes_at ≤ now < local midnight after the date` | `closed_awaiting` | awaiting | |
| 6 | unpublished, `now ≥ local midnight after the date` | `ended_unpublished` | none | Sheet: `טרם פורסם סידור`. |
| 7 | none of the above | `none` | none | Neutral. |

### 9.2 Palette [D]

| Lifecycle | Background | Text |
|---|---|---|
| published | `#DCFCE7` | `#166534` |
| open | `#DBEAFE` | `#1E40AF` |
| awaiting | `#FEF3C7` | `#854D0E` |
| not-open | `#F3F4F6` | `#4B5563` |
| none | `#FFFFFF` | `--muted` |

Contrast of each text colour on its background, calculated: 6.5:1 (published), 7.2:1 (open), 6.2:1 (awaiting), 6.9:1 (not-open). All above WCAG AA 4.5:1. Re-checked by a unit test in P3.

Selection: dark-grey outline `#374151`. Today: 2 px inset ring in `--ink`. No red in calendar selection or status. Green means "published", not "assigned"; the legend says so.

### 9.3 Personal icon (per date) [P]

| Priority | Condition | `personal` | Icon | Label |
|---|---|---|---|---|
| 1 | any live assignment or live boarding on the date | `assigned` | check | `שובצת` |
| 2 | no assignment; a usable choice; date unpublished | `registered_pending` | clipboard | `נרשמת, ממתין לשיבוץ` |
| 3 | no assignment; a usable choice; date published | `registered_not_assigned` | neutral X | `לא שובצת` |
| 4 | otherwise | `none` | none | — |
| — | published version purged | `outcome_unavailable` | none | sheet explains (§19) |

A usable choice means `available = true` and `cancelled_at IS NULL`. A boarding place counts as assigned, consistent with `is_published_assignee` (`policies.py:74–97`) and `next_assignment` (`cancellations.py:97–103`).

### 9.4 Accessibility [P]

- Every colour has a text label in the legend and in the accessible name. Swatches are `aria-hidden`.
- Keyboard: arrows move between cells; `Home`/`End` to start and end of the week; `PageUp`/`PageDown` change month; `Enter`/`Space` select.
- Mobile: 7 columns, cells at least 44 px high; legend wraps.

### 9.5 Mixed states [P]

- Window and publication are date-level; shift times and self-selectability are per shift (`build_shift`, `days/service.py:139`; `set_morning_registration`, `scheduling/service.py:412`).
- The same date may hold an assignment for one shift and an unassigned registration for another (D-67, D-81).
- Cell icon priority: `assigned` > `registered_pending` > `registered_not_assigned` > `none`. The sheet lists each shift.
- A cancelled choice never produces an icon. Never compute "registered" from `available` alone (`shift_pools`, `pool.py:65–70`).

---

## 10. Relevance, upcoming list and status decisions

### 10.1 Which dates the calendar shows [V] + [P]

> Revision 5 (§31.6): Day Managers also see every existing date on their managed weekdays (temporary appointments included while valid), with their own rows only. Admin is unchanged. Youth managers: superseded by D-107 (Admin-equivalent).

**Volunteers** — union of:

1. `registerable_days(actor)` (Saturday by weekday for every active volunteer with a level; home weekday; invitations; `access/queries.py:58–78`);
2. dates with a live assignment or boarding place in the latest published version (`queries.py:32–40`; D-66);
3. dates with any `Registration` row for the volunteer;
4. dates with a `RegistrationChoice` that carries a cancellation.

There is **no separate eligibility rule for holidays, Fridays or special kinds** [V]: `registerable_days` checks the weekday and invitations, not `ActivityDay.kind`.

**Admin** — every existing activity date (admin listing, `access/queries.py:63`). No crew.

**Day managers** — volunteer rules for their personal calendar [A, A2]. **Youth managers** — Admin-equivalent (D-107): all dates and the management shortcut. Management screens are linked only when permitted.

**Dates that do not exist** are never shown. Nothing is projected from templates.

**Grey** only for an existing relevant date whose registration has not opened.

### 10.2 Upcoming list: per-shift rules [P]

| # | Shift state | Date published | Live assignment | Usable choice | In "המשמרות שלי" | Icon | Label |
|---|---|---|---|---|---|---|---|
| 1 | not ended | yes | yes | any | **yes** | check | `שובצת` (before start) or `המשמרת מתבצעת` (started) |
| 2 | not started | no | no | yes | **yes** — `registration_open` (window open) or `awaiting_assignment` (closed) | clipboard | `נרשמת` + `ההרשמה פתוחה` / `ממתין לשיבוץ` |
| 3 | not started | yes | no | yes | **no** (excluded from publication on) | neutral X | sheet only: `לא שובצת` |
| 4 | not started | no | no | none | no | none | — |
| 5 | not started | yes | no | none | no | none | — |
| 6 | started, not ended | no | no | yes | **no** | clipboard until `ends_at` | sheet: `ממתין לשיבוץ` |
| 7 | started, not ended | yes | yes | any | **yes** | check | `המשמרת מתבצעת` |
| 8 | ended | any | any | any | no | history only | — |
| 9 | any | any | cancelled | any | no | none | sheet: `בוטל` |
| 10 | any | purged | not available | any | no | `outcome_unavailable` | sheet: `פרטי השיבוץ לא זמינים עוד` |

Resolution of the earlier inconsistency: an unpublished registration whose shift has started is not in the list (row 6). It stays in the calendar with the clipboard until `ends_at`. After `ends_at` the date becomes `ended_unpublished` (§9.1).

Other rules: manager-added participants and direct-add assignments follow the same rules. Invitations without a usable choice are not list items; they remain in `נדרשת פעולה`.

### 10.3 Shift-end rule [P]

A shift leaves the upcoming list at `Shift.ends_at` (server instant), consistent with D-63. A shift in progress stays (row 7).

### 10.4 Self-cancellation [D] + [P]

The cancellation screen confirms. Calendar and list refresh at once. Manager notification unchanged (`volunteer_cancelled`). No extra message to the volunteer (D-H in §30.1).

### 10.5 Date boundaries [P]

Comparisons use `now` (`now_dep`). "Today" is `local_today(now)`. A date is past when `now ≥ local_midnight_after(date)`. Shift timing uses `starts_at` and `ends_at`.

---

## 11. API contracts

Both endpoints are additive, `GET`, read-only, and take no user parameter.

### 11.1 `GET /api/me/calendar?from&to` [P]

> Revision 5: `links.manage` is computed with the existing `manages_day` (no new wrapper). Fields the UI does not read are flagged for removal before release (§31.10).

Bounded: `from ≤ to`, span at most 62 days, default the current local month. Returns one entry per existing or relevant date in the range.

```json
{
  "server_now": "2026-12-08T09:14:00Z",
  "from": "2026-12-01",
  "to": "2026-12-31",
  "scope": "personal",
  "days": [
    {
      "activity_day_id": "7b1c2a1e-6a6f-4f0e-9d2b-2f7e9c4a1001",
      "date": "2026-12-08",
      "weekday": 2,
      "weekday_name": "שלישי",
      "kind": "regular",
      "lifecycle": "closed_awaiting",
      "personal": "registered_pending",
      "publication": { "published": false, "purged": false, "revision": null },
      "window": "closed_late_allowed",
      "opens_at": "2026-12-03T18:00:00Z",
      "closes_at": "2026-12-06T16:00:00Z",
      "links": { "register": true, "schedule": false, "manage": false },
      "shifts": [
        {
          "shift_id": "0b8e0d7c-7e3e-4b77-9f4b-0c1e0a2b3002",
          "kind": "evening",
          "state": "before",
          "starts_at": "2026-12-08T13:00:00Z",
          "ends_at": "2026-12-08T21:00:00Z",
          "arrival_at": "2026-12-08T12:30:00Z",
          "registration": { "available": true, "cancelled_at": null, "arrival_time": "14:30", "is_late": false },
          "assignment": null,
          "boarding": null
        }
      ]
    }
  ]
}
```

Rules:

- `lifecycle` and `personal` values as §9.1 and §9.3.
- `links` decided by the server: `can_register_for_day` (`policies.py:158`), `can_view_published_schedule` (`:100`), and a boolean form of `require_manage_day` (`:63`) added in P2 as a wrapper with no new rule.
- `assignment.ambulance` is the viewer's own ordinal. No crew, names of others, phone numbers or drafts.
- Times are UTC instants, formatted in Asia/Jerusalem by the client (`fmtTime`, `he.ts:23`).

**Admin** (`scope: "all_dates"`, set by the server from the actor's role): `days` contains every existing activity date in range with `lifecycle`, `publication`, `kind` and `links`. `shifts` contain only the Admin's own `registration` and `assignment` (`null` for others). No crew, no shift capacity.

Errors: `400 calendar_range_invalid` (bad range, span over 62 days); `403 account_not_active` (existing dependency `get_active_actor`).

### 11.2 `GET /api/me/shifts` — upcoming list [P]

Complete and unbounded. Returns every upcoming item for the actor under §10.2, sorted by `starts_at`.

```json
{
  "server_now": "2026-12-08T09:14:00Z",
  "items": [
    {
      "shift_id": "0b8e0d7c-7e3e-4b77-9f4b-0c1e0a2b3003",
      "activity_day_id": "7b1c2a1e-6a6f-4f0e-9d2b-2f7e9c4a1002",
      "date": "2026-12-12",
      "weekday": 6,
      "weekday_name": "שבת",
      "shift_kind": "evening",
      "status": "assigned",
      "starts_at": "2026-12-12T13:00:00Z",
      "ends_at": "2026-12-12T21:00:00Z",
      "arrival_at": "2026-12-12T12:30:00Z",
      "ambulance": 2,
      "arrival_time": null,
      "links": { "schedule": true, "register": false }
    }
  ]
}
```

`status`: `assigned` (published, live, not started) · `in_progress` · `registration_open` · `awaiting_assignment`.

- No `from`/`to`, no pagination in v1. Volume is bounded by the viewer's own rows. A volume test is not part of v1; the candidate set is the viewer's own dates, so the work grows with those dates only.
- If the response ever needs a limit, cursor pagination is an additive change.

### 11.3 One authoritative state [P]

`calendar/service.py` has one function, `shift_states(db, actor, dates, now)`, returning per shift: ids, date, kind, times, `state` (before / started / ended), `published`, `purged`, own `assignment`, own `boarding`, own `registration`, `window`, `self_service`, `links`. `personal_calendar()` aggregates per date (§9); `upcoming_shifts()` filters with §10.2. Neither queries directly.

### 11.4 Unchanged endpoints [V]

`GET /api/registrations` (used by registration flows), `GET /api/me/next-assignment` (kept for old bundles and tests), `GET /api/schedule`, `GET /api/schedule/{day_id}`.

---

## 12. Backend design

### 12.1 Module files [P]

- `schemas.py`: response models; no input bodies in the GET endpoints.
- `service.py`: `shift_states`, `personal_calendar`, `upcoming_shifts`; pure helpers `cell_lifecycle()`, `personal_status()`, `is_upcoming()` on plain values.
- `router.py`: two `GET` routes under `/api/me`.
- `__init__.py`: package marker.

### 12.2 Algorithm [P]

`personal_calendar(from, to)`:

1. Validate range.
2. Candidate dates — one query on `activity_days` with `OR` of `registerable_days(actor)`, live assignment, live boarding, any registration. Admin: all dates in range.
3. Shifts of candidate dates — one query.
4. Choices joined to registrations — one query.
5. Live assignments and boarding in latest published versions — two queries.
6. Publication and purge from `latest_published_version_id` and `ScheduleVersion.purged_at` — one query.
7. Compose per shift (`shift_state`, `self_service_rights`, `window_state`), then per date (§9).

`upcoming_shifts()`:

1. Live assignments and boarding of the actor with `ends_at > now`, in latest published versions — two queries.
2. Usable choices of the actor on unpublished dates with `starts_at > now` — one query.
3. Compose per §10.2.

Batch queries are fixed in number for each endpoint. Two small policy checks run per date for the links (`can_see_open_registration`, `can_view_published_schedule`), so the count grows with the number of dates in the response, not with the number of shifts.

### 12.3 Reused functions [V]

`registration/service.py`: `shift_state`, `self_service_rights`, `window_state`. `scheduling/liveness.py`: `live_assignment`, `live_boarding`. `access/queries.py`: `registerable_days`, `published_schedule_visible`, admin listing. `access/policies.py`: `require_manage_day`, `can_view_published_schedule`, `can_register_for_day`. `core/timeutil.py`: `local_midnight_after`, `local_today`, `local_dt`.

### 12.4 Authorization [P]

`get_active_actor`; subject is `actor.user_id` only; output contains only the actor's own rows and publication state; Admin scope set by the server; role changes apply on the next request.

### 12.5 Transactions [P]

Read-only. No locks, outbox or audit rows. Read committed may show two publications across statements; the next refresh converges.

---

## 13. Frontend design

### 13.1 Components [P]

| Component | Responsibility | Location |
|---|---|---|
| `HomeViewSwitch` | two buttons; stores `mda.home.view` | `pages/Volunteer.tsx` (small, local) |
| `PersonalCalendar` | visible month and neighbours | `frontend/src/pages/home/PersonalCalendar.tsx` |
| `CalendarGrid`, `CalendarCell`, `CalendarHeader`, `CalendarLegend` | presentation | `frontend/src/pages/home/` |
| `DateSheet` | selected-date content and links | `frontend/src/pages/home/DateSheet.tsx` |
| `MyShiftsList`, `ShiftCard` | list cards | `frontend/src/pages/home/` |
| `useHomeData` | shared fetch, sequence guard, polling (§14) | `frontend/src/pages/home/useHomeData.ts` |
| `calendarState.ts` | **pure**: `cellTone(lifecycle)`, `personalIcon(personal)`, `monthGrid(y, m)`, `neighbourMonths(y, m)` | `frontend/src/calendarState.ts` |
| `calendarDates.ts` | date-string arithmetic | `frontend/src/calendarDates.ts` |

The frontend maps server fields to tones, icons and labels. It holds no eligibility, status or holiday rule (D-77).

### 13.2 Loading [P]

`useHomeData()` returns `{ data, asOf, status, refresh }`. Local state and the existing `useLoad` pattern. The calendar loads through `React.lazy`.

---

## 14. Data refresh and synchronisation

### 14.1 Investigation results [V]

- The service worker's push handler does not message open pages. Adding a message is a small change to `sw.js`.
- Push subscriptions exist only for devices that enabled notifications. Push alone is not enough.
- The background header is honoured (`access/dependencies.py:58–61`).
- No WebSocket or SSE infrastructure exists.

### 14.2 Triggers [P]

| Trigger | Action |
|---|---|
| Page visible (`visibilitychange`) | refresh now |
| Window focus | refresh if last successful load is older than 5 s |
| Reconnect (`online`, and the app's `/api/me` check) | refresh now |
| Relevant action (registration, cancel, confirmation) | refresh after success |
| Registration boundary (opening or closing instant of a visible date) | refresh at that instant (`server_now` plus timestamps, as `ClosingCountdown` does) |
| Push message from the service worker (§14.4) | refresh now |
| Polling while visible | every **15 seconds** |

### 14.3 Polling rules [P]

> Revision 5 (§31.7): ETag is deferred until measured. Neighbour-month prefetch is not required (§31.8). Refresh logic moves into pure, unit-tested functions (§31.15 phase 4).

- Chained `setTimeout`, not `setInterval`.
- One request in flight. A trigger during a request sets `pending`; one follow-up runs afterwards.
- Sequence number per request. A response is applied only if it is newer than the last applied one.
- Polling stops when hidden; resumes with an immediate refresh.
- Polling uses `api.get(url, true)`, so it does not extend the session. A 401 or 403 stops polling and returns to sign-in.
- Backoff on errors (polling only): 15 s, 30 s, 60 s, maximum 120 s; reset on success.
- After two failed polls: stale banner with the time of the last successful load. Data kept but labelled.
- Optional `ETag` (hash of the canonical body) and `If-None-Match` → `304`. Saves transfer, not database work. Added in P7 if simple.

Load estimate: a few hundred volunteers; a few dozen pages visible at once; about 2–4 requests per second, each with about six small queries. Acceptable for one process.

### 14.4 Push-triggered invalidation [P]

```mermaid
sequenceDiagram
    participant W as Worker (existing)
    participant P as Push service
    participant SW as sw.js push event
    participant C as Open home page
    participant API as /api/me/calendar, /api/me/shifts
    W->>P: push (generic payload, no personal data)
    P->>SW: push event
    SW->>SW: showNotification (existing)
    SW->>C: postMessage {type: "mda:refresh"} (same origin, no data)
    C->>API: GET (background, sequence n)
    API-->>C: authoritative state
    C->>C: apply if n is newest
```

- The push message carries no state. The page fetches the authoritative state.
- Schedule-related events trigger a refresh: `assigned`, `unassigned`, `changed`, `waiting`, `schedule_published`, `new_ambulance`, `schedule_changed*`, `shift_type_added`.
- Push delivery is not guaranteed in time. Polling covers gaps.

### 14.5 No WebSockets or SSE [P]

Nothing in the current infrastructure holds long-lived connections. Polling plus push covers the requirement with less risk.

### 14.6 Expected latency [P]

- Page visible: up to about 15 seconds, plus request time. Not instantaneous.
- Push to an open page: typically seconds; not guaranteed.
- Page hidden or closed: no refresh until return or push.
- After the volunteer's own action: immediate after the server confirms.

The release note states this (§28).

---

## 15. Offline behaviour [D] + [P]

- Calendar and list are **online only** in v1. No offline cache, no IndexedDB for personal scheduling data, no offline registration.
- The existing offline screen is unchanged.
- If the connection fails while the page is open, data stays on screen labelled with the last successful time (§14.3). Actions are checked by the server.
- On reconnect the page refreshes at once.

---

## 16. Publication, cancellation and notification integration

### 16.1 Requirements and verdict [V]

| Requirement | Verdict |
|---|---|
| Unpublished edits never visible to volunteers | satisfied (live reads use the latest published version) |
| Agent proposals invisible until publication | satisfied on develop; re-verify on any merge |
| Newly published and changed assignments visible | satisfied |
| Cancelled assignments leave the upcoming list | satisfied |
| Volunteers receive update and cancellation messages | satisfied after the fix in §16.4 |
| Self-cancel confirmation | manager only, by decision (§10.4) |
| Not-originally-assigned volunteer later added | satisfied (draft edit, then `assigned`) |

### 16.2 Publication flow [V]

1. `publish()` sets `latest_published_version_id` and `published_at` under the day lock (`service.py:573`).
2. `_publication_notifications` (`:654`) writes one outbox row per person per publication.
3. Attention rows are resolved.
4. The calendar reads the new version on its next request. No calendar-specific write exists.

### 16.3 Verification (before the fix) [V]

Test file `backend/tests/test_republication_after_self_cancel.py` on the dedicated database `mda_calendar_test`:

| Scenario | Result before the fix |
|---|---|
| Volunteer `thu_youth` assigned, cancels; manager assigns `thu_trainee` to the second evening slot and publishes | **FAILED**: `thu_youth` received `unassigned` (evening). Expected none. |
| Same cancellation, then a publish with no edits | PASSED: `409 nothing_to_publish`. No notification. |

The scenario in the review ("republish without change") cannot be reached through `publish()`. The defect appears when a real change is published for the date.

Root cause: `_snapshot` read all assignments of the previous version. The draft copy drops cancelled rows (`_ensure_draft_locked`, `:114–117`). The previous snapshot therefore still contained the volunteer and the new one did not, so the volunteer was classified `unassigned`. `_day_schedule_changed` also treated the removal as a real change for the date (code reading; not separately observed).

### 16.4 Fix — committed on this branch [V]

- Commit `6fdd20a` — `fix(scheduling): do not report self-cancelled assignments in republication`.
- Change: `backend/app/scheduling/service.py:471` now selects `Assignment` rows with `live_assignment()`, the same predicate used by `_ensure_draft_locked` (`:115`) and the boarding query (`:474`).
- Tests (`backend/tests/test_republication_after_self_cancel.py`, four tests, all pass):
  1. Unrelated republication: the cancelled volunteer gets nothing; the trainee gets `assigned`.
  2. Control: a manager's removal of a volunteer still produces `unassigned`.
  3. Cancelled volunteer re-assigned by the manager gets `assigned`, not `unassigned`.
  4. Publication with no edits is refused (`nothing_to_publish`).
- Full backend suite on the same database after the fix: no failures.

**Scheduling-agent check (requested) [V]:**

- On `feature/agent-ai-proposals`, `_snapshot` has the same body as on develop (diff empty).
- `_snapshot` is called only from `_publication_notifications` (`service.py:724–725` on the agent branch). Nothing else calls it.
- The agent branch's test `test_agent_repair.py:285` calls `_publication_notifications` directly to check that a retry adds no notifications. It does not depend on cancelled volunteers being reported `unassigned`. Not executed on the agent branch in this review; to be run at merge.
- The agent's own live-state code (`agent/fill.py:78`, `cancellations.py`, `mentoring/service.py`, `notifications/worker.py:130`) already uses `live_assignment()`. The fix makes publication consistent with them.
- The fix changes no function signature and adds no table or migration.

**Regression assessment [P]:**

- No change for volunteers the manager actually removed (control test 2).
- Notifications for volunteers who cancelled are not sent (intended).
- Day-level "changed" classification no longer includes a self-cancel alone.
- Agent integration: verify its repair test at merge (§6.3 G3).

### 16.5 "Assignment updated" marker [P]

Optional, deferred (D-M in §30.1). Client-side only if added later.

---

## 17. Security and privacy

### 17.1 Verified controls [V]

Fresh actor per request; inactive and pending refused (`access/dependencies.py:66`, D-11); deny-by-default policies; drafts and phone numbers excluded for volunteers (`views.py:95`, D-13); CSRF for non-GET (`api.ts`, D-08). Both new endpoints are GET.

### 17.2 Admin access [D] + [P]

- Admin sees every existing activity date with lifecycle, publication and permitted links.
- Personal indicators and the `shifts` array refer only to the Admin's own rows.
- No other volunteer's assignment, name or phone in the calendar.
- `scope: "all_dates"` only for admin actors, decided by the server.

### 17.3 Endpoint requirements [P]

Subject is `actor.user_id` only. No crew, names, phones, capacities or drafts. Purged dates return `outcome_unavailable`. Temporary Day Manager appointments do not change relevance.

### 17.4 Tests [P]

Cross-user isolation; admin scope not available to volunteers; drafts absent; pending and inactive 403; purged date; no phone and no other `user_id` in payloads; manager create endpoint refused for other weekdays (§18.5).

---

## 18. Holidays and operational configuration — analysis (revision 3; decisions superseded by §18A)

> The analysis in §18.1–§18.2 remains correct. §18.3 (gaps G-1 to G-4), §18.4 (proposed model), §18.5 (override approach) and §18.8 (phasing) are **superseded by §18A** where they differ.

Review item 3 and 4 asked for the existing rules to be used. This section reports what the repository already defines, what is missing, and the approach.

### 18.1 Existing rules (verified) [V]

| Topic | Rule | Where |
|---|---|---|
| Day kinds | `regular`, `friday`, `saturday`, `holiday`, `holiday_eve` | `core/types.py:24–25`; CHECK constraint in `migrations/versions/0001_initial_schema.py:80` |
| Ordinary format | morning 07:00–15:00 (not self-selectable, 3 slots); reinforcement 12:00–20:00 (manager-assigned, 1 slot); evening 15:00–23:00 (self-selectable, 2 or more) | `ORDINARY_SHIFTS`; PRODUCT_REQUIREMENTS §3 |
| Special format (Friday, Saturday, holiday, holiday eve) | morning 07:00–15:00 (self-selectable, 2); evening 15:00–23:00 (self-selectable, 2); **no reinforcement** | `SPECIAL_SHIFTS`; `allowed_shift_kinds` (`days/service.py:53`); PRODUCT_REQUIREMENTS §3 ("אין תגבור בשישי, שבת, חג וערב חג"); DESIGN_REVIEW §2 |
| Morning opening | Sunday–Friday morning created hidden (D-46); Saturday morning always open; `opens_by_default` (`days/service.py:132`) | D-46, D-86 |
| Automatic creation | Sunday–Friday: evening only; Saturday: morning and evening; **holiday mornings a manager action** | D-85, D-86, `auto_open.py` |
| Default kind | `default_kind` returns `friday`, `saturday` or `regular` only (`days/service.py:62–66`) | code |
| Registration timing | weekday template for every date, holidays included | D-04 |
| Eligibility | Saturday for everyone with a level; otherwise home weekday and invitations; no holiday rule | D-81; `access/queries.py:58–78` |
| Manual kind change | `PATCH /api/days/{id}/kind` requires `require_manage_day` (weekday manager or admin); only while the date has no activity (`change_kind`, `days/service.py:230`; `day_has_activity`, `:216`) | `admin/router.py:226` |
| Timing change | `PATCH /api/days/{id}/timing` requires `require_manage_day` | `admin/router.py:215` |
| Date creation by hand | `create_day(db, d, now, by, kind, shift_kinds, open_registration)` supports kind and shift types and returns an existing date unchanged (`days/service.py:176`). Routes: `POST /api/admin/days/generate` (admin only, default kind, `admin/router.py:317`). **No manager route creates a date.** | |
| Adding a shift type later | managers may add an allowed type, including after publication (D-67); reinforcement refused on special kinds | `scheduling/router.py:250` |
| Holiday provider | "There is no holiday provider yet" | D-05 |

### 18.2 The `holidays` library and the approved scope [V] + [G]

Inspected in a scratch environment only (version `0.110`). Nothing installed in the repository.

For 2026 (Israel):

| Library category | Entries (2026) | Examples |
|---|---|---|
| `public` (default) | 9 | פסח (Apr 2), שביעי של פסח (Apr 8), **יום העצמאות (Apr 22)**, שבועות (May 22), ראש השנה (Sep 12, 13), יום כיפור (Sep 21), סוכות (Sep 26), שמחת תורה/שמיני עצרת (Oct 3) |
| `optional` | 15 | פורים (Mar 3), חול המועד פסח (Apr 3–7), **יום הזיכרון לחללי מערכות ישראל (Apr 21)**, יום ירושלים (May 15), תשעה באב (Jul 23), חול המועד סוכות (Sep 27–Oct 1) |

The library gives names per day. It has no "eve" entry.

**[G-1] Scope: which library entries are operational holidays.** The project defines the kind `holiday` and its format but never lists which dates count. Taking the whole `public` category would make **Independence Day (Apr 22) and its eve (Apr 21) holiday dates**, with special formats. Taking `optional` would add Chol HaMoed and memorial days. Neither choice is documented. PRODUCT_REQUIREMENTS §13 (line 271) lists "מקור חגים וחופשות" as open. **Decision needed.**

**[G-2] Eve rule.** The project defines `holiday_eve` as a kind and format, but not how a date becomes an eve automatically. Proposed: a date is `holiday_eve` when the next civil day begins a block of consecutive holiday days in the approved scope. Example that needs a decision: Pesach 7th day (Apr 8) has the eve Apr 7 (Chol HaMoed day). Under this rule Apr 7 is an eve. Yom Kippur eve is Sun Sep 20; Rosh Hashana eve is Fri Sep 11. **Decision needed.**

### 18.3 Contradictions and gaps [V] + [G]

| # | Finding | Type | Evidence |
|---|---|---|---|
| **C1** | **Holidays are not classified automatically.** A holiday date created by auto-open is `regular` with evening only. The ordinary format then applies: reinforcement may be added by a manager (D-67) and the morning baseline is 3, not 2. This contradicts the approved table ("אין תגבור בשישי, שבת, חג וערב חג"). Existing dates are not changed, but future ones are. | Contradiction | `default_kind` has no holiday case (`days/service.py:62–66`); `auto_open.py` creates with `auto_shift_kinds(d)` and the default kind; PRODUCT_REQUIREMENTS §3 line 76 |
| **G-3** | **No manager route creates an exceptional date before its window opens.** The requirement (review item 4) cannot be met without one. | Missing requirement | §18.1 "Date creation by hand" |
| **G-1** | Scope of operational holidays (§18.2). | Missing requirement | library categories; PRODUCT_REQUIREMENTS §13 |
| **G-2** | Eve rule (§18.2). | Missing requirement | `holiday_eve` defined only as a manual kind |
| **G-4** | Holiday on Friday or Saturday: which kind applies. | Missing precedence rule | `default_kind` (Friday, Saturday); D-86 Saturday rules are by weekday |

Resolved or not contradictions:

- **D-46 open question** ("holidays on Sunday–Friday: weekday rule or Saturday?") is answered by **D-86** (2026-11-28): holiday mornings remain a manager action. Sunday–Friday holidays follow the weekday rule. Saturday holidays follow the Saturday rule. Not a contradiction.
- **Eligibility** for holidays follows the weekday and invitation rule everywhere in the docs and code. Not a contradiction.
- **Holiday timing** (DESIGN_REVIEW: "5/2/1 offsets, with editable overrides"; D-04: weekday template): both give the same result. Not a contradiction.
- **Holiday kind and format** are identical to the Friday and Saturday formats, so a Friday, Saturday or holiday classification changes only the automatic weekday behaviour, which is preserved by using the weekday for Saturday rules.

### 18.4 Proposed holiday model (uses existing rules; decisions G-1 to G-4 first) [P]

- **Identification:** `days/holidays.py` returns, for a civil date, `None` or the library holiday block it belongs to, filtered by the approved scope (G-1). Nothing else.
- **Kind suggestion** (`default_kind` extended): precedence `holiday_eve` > `holiday` > `saturday` > `friday` > `regular` (G-4 to confirm the Friday or Saturday precedence). Formats are unchanged; only the kind label changes.
- **Auto-created dates:** shift types unchanged from D-86, based on weekday. A holiday on Sunday–Friday gets evening only; a holiday on Saturday gets morning and evening. The Saturday rule for registration stays by weekday. Consequence: this fixes C1 without changing any approved format.
- **Capacity:** special baseline (2 and 2) for `holiday` and `holiday_eve`, unchanged.
- **Registration timing and eligibility:** unchanged.
- **Existing dates:** never changed. Their kind and shifts are kept (D-05, `auto_open.py` "existing dates are never touched").
- **Display:** a holiday name may be shown as a label from `days/holidays.py` (for example `יום כיפור`). It never implies a shift or registration. Shown even if no activity date exists.

### 18.5 Pre-registration override (review item 4) [P]

**How the manager configures an exceptional day before registration opens.**

- Auto-open creates a date at the moment its window opens (D-85). Once it exists, registration can start at once. So for auto-created dates there is no pre-registration window to configure, and the current system does not offer one.
- Dates cannot be created early by managers today. Admin can create dates in bulk with default kinds (`generate`), which the review rules out as generating unnecessary future dates.

**Simplest compatible solution (no new column, no migration):**

1. **New route** `POST /api/manage/days` in `backend/app/days/router.py`. Body: `{ date, kind, shift_kinds }`.
   - Authorization: `require_manage_day`-style check on the weekday of `date` (weekday managers or admin).
   - Refused unless the date does not exist and `now < registration_opens_at` (computed from the weekday template). This keeps the rule "before registration opens".
   - Calls the existing `create_day(db, d, now, by, kind, shift_kinds)`. Validation (`validate_shift_kinds`, `allowed_shift_kinds`) is the existing one. Audited as `day_create`.
   - Creates only the requested date. No projection.
2. **Existing routes** for the rest of the pre-opening configuration: `PATCH /api/days/{id}/timing` (timing) and `PATCH /api/days/{id}/kind` (kind, while no activity). `POST /api/manage/days/{id}/shifts` (add an allowed type).
3. **Auto-open leaves the date alone:** `ensure_open_dates` skips existing dates (`auto_open.py`, "saved timing, overrides and shifts ... left exactly as they are").
4. **Calendar** shows the pre-created date as grey (`not_open`) until its window opens. This matches the approved rule for existing dates.

**Why no new column:** `kind` already carries the operational format, and `create_day` already accepts it. The holiday **name** is a label read from the library, so it does not need to be stored. A format different from the category (for example a holiday run in ordinary format) is possible by setting `kind` to `regular` before opening; the name label still shows the holiday.

### 18.6 Migration assessment [P]

**No migration is needed** for the calendar, for the holiday classification (C1), for the manager endpoint (G-3), or for the override in §18.5. A new column would only be needed if the product wants to store the holiday name or a separate "classification" field alongside the format. Neither is required by the approved rules.

### 18.7 Regression risks [P]

| Risk | Impact | Mitigation |
|---|---|---|
| C1 change affects future auto-created holiday dates only | dates created before the change stay `regular`; mixed history | release note; read-only admin report of dates whose kind differs from the library; no retroactive change |
| Library data is wrong or changes yearly | wrong dates | pin the version; tests against a fixed 2026 and 2027 fixture; decision G-1 limits scope |
| Eve rule off by one at block boundaries | wrong eve kind | test every block in the fixture; G-2 decision |
| Holiday on Friday or Saturday | wrong precedence | G-4 decision; tests with each combination |
| Manager pre-creates a date that auto-open also wants | race | existing check and savepoint in `ensure_open_dates`; `create_day` returns an existing date unchanged |
| Manager creates a date after its window opened | unexpected open date | refused by the rule in §18.5 |
| Dependency `holidays` added to runtime | install size and version drift | pinned version in `requirements.txt`; import only in `days/holidays.py` |
| Admin copy says holidays are manual | misleading UI | update `Admin.tsx:169` and `:203` (copy only) |
| Calendar shows holiday label without a shift | confusion | label text only; never a status |

### 18.8 Phasing [P]

The holiday work is a separate phase. The calendar release does not wait for it.

- **H1** — `days/holidays.py` and the `default_kind` extension (C1), with tests for the approved scope. Blocked by G-1, G-2, G-4 decisions.
- **H2** — `POST /api/manage/days` in `days/router.py` (G-3, §18.5), with tests. Blocked by approval of §18.5.
- **H3** — Admin copy and calendar holiday labels (text only). After the calendar release.

---

## 18A. Approved holiday rules (revision 4)

These rules were approved in the final review. They supersede §18.3–§18.8 and the holiday phases in §26. Existing business rules are kept unless a row below says "exception" or "change".

### 18A.1 Operational scope (G-1) [D]

- **Operational holiday** = an official non-working day in Israel. Source: the `holidays` library, category `public`, excluding Independence Day. Other library observances are not operational. The library is used for dates and names only.
- **Yom Kippur:** holiday format (two morning ambulances, two evening, no reinforcement).
- **Other operational holidays:** holiday format.
- **Independence Day (22 Apr 2026):** regular weekday by default. The Day Manager may override it with the manual route (§18A.9).
- **Chol HaMoed** (intermediate days of Pesach and Sukkot), memorial days and other optional observances: regular weekday format, subject to existing weekday rules and manual overrides.

2026 operational holidays from the library, checked against the Israeli calendar: Pesach 2 Apr and 8 Apr (7th day); Shavuot 22 May; Rosh Hashana 12–13 Sep; Yom Kippur 21 Sep; Sukkot 26 Sep; Shemini Atzeret / Simchat Torah 3 Oct. Independence Day 22 Apr is excluded by default.

### 18A.2 Holiday eves (G-2) [D] + exception

- **Format:** same as the Friday format: two morning ambulances, two evening, no reinforcement.
- **Identification (accepted starting point, verified):** a date is a holiday eve when the next civil day is the first day of a block of consecutive operational holidays. Verified 2026 cases:

| Eve date | Next day (block start) | Note |
|---|---|---|
| Wed 1 Apr | Thu 2 Apr (Pesach) | |
| Tue 7 Apr | Wed 8 Apr (Pesach 7th day) | 7 Apr is a Chol HaMoed day; it becomes an eve because 8 Apr starts a block |
| Thu 21 May | Fri 22 May (Shavuot) | |
| Fri 11 Sep | Sat 12 Sep (Rosh Hashana) | Friday eve, holiday eve kind |
| Sun 20 Sep | Mon 21 Sep (Yom Kippur) | |
| Fri 25 Sep | Sat 26 Sep (Sukkot) | |
| Fri 2 Oct | Sat 3 Oct (Shemini Atzeret) | 2 Oct is Hoshana Rabbah |

- Limitation: the rule is civil-date based. Jewish days begin at sundown, which is not modelled. This is accepted as the starting point.
- **Precedence:** a date that is both an eve and a holiday is a holiday.
- **Independence Day eve (21 Apr):** not an eve, because Independence Day is not operational by default. If the manager configures Independence Day as a holiday, the manager also configures its eve.

- **Exception (approved, recorded):** on holiday eves, youth volunteers may register independently for morning and evening shifts, subject to existing eligibility. This is an explicit exception to D-46 (morning hidden on Sunday–Friday) and D-86 (holiday mornings remain a manager action), for holiday eves only. Friday registration is unchanged.

### 18A.3 Precedence and weekday rules (G-4) [D]

- Kind precedence: holiday eve > holiday > weekday kind (Friday, Saturday, regular).
- Operational format follows the kind. Holiday and holiday eve use the special format (`SPECIAL_SHIFTS`, `days/service.py`).
- **Weekday eligibility is not affected by the kind.** `registerable_days` (`access/queries.py:58–78`) checks `_weekday_col() == SATURDAY` and the home weekday, never `ActivityDay.kind`. A holiday on Saturday keeps Saturday registration for every active volunteer with a level. The rule is verified by a test (§27).
- Saturday morning rules (D-46, D-86) apply to a holiday on Saturday by weekday.

### 18A.4 Proposed configuration by category (single source) [D] + [P]

| Category | Kind | Shifts | Capacity | Morning at opening | Reinforcement |
|---|---|---|---|---|---|
| Regular weekday (Sun–Fri), incl. Chol HaMoed, Independence Day | `regular` / `friday` as today | evening (automatic, D-86) | unchanged | hidden (D-46) | unchanged (manager may add) |
| Saturday | `saturday` | morning + evening (D-86) | 2 / 2 | open (D-46, Saturday) | none |
| Holiday, Sun–Fri (Yom Tov) | `holiday` | morning + evening | 2 / 2 | hidden until the manager opens it (D-46, D-86) — **assumption A9** | none |
| Holiday, Saturday | `holiday` | morning + evening | 2 / 2 | open (Saturday rule) | none |
| Holiday eve (any weekday) | `holiday_eve` | morning + evening | 2 / 2 | **open (approved exception, §18A.2)** | none |

- Capacities are the existing special-day baseline (`SPECIAL_SHIFTS`): morning 2, evening 2.
- Registration timing: the weekday template (D-04), unchanged.
- Eligibility: existing rules, unchanged.

**Assumption A9 — resolved in revision 5 (§31.2): holiday mornings stay manager-opened.** Former text: Yom Kippur and other holiday **mornings** keep the existing rule that a manager opens them. The approved text specifies the ambulances but not the morning opening. If the Day Manager needs them open by default, that is a change to one line of the proposal table.

### 18A.5 Proposal is computed, not stored (no migration) [P]

`days/holidays.py` exposes one pure function, `operational_proposal(d, library)`. It returns `None` for a regular day, or `{kind, shift_kinds, reason, block_start}` for a holiday or holiday eve. It uses only the library, the approved scope and the existing templates.

Three consumers use the same function, so they cannot disagree:

1. **Auto-open** (`ensure_open_dates`): creates a due date with the proposal (fallback, §18A.7).
2. **Manager proposal list** (§18A.6): read-only display.
3. **Reminder pass** (§18A.8): decides whether to notify.

No activity-day row is created for a proposal. Only dates whose registration window is open are created (D-85), or dates a manager creates (§18A.9).

### 18A.6 Presenting upcoming exceptional dates to managers (H-1) [P]

- New read-only route `GET /api/manage/holiday-proposals` for the actor's managed weekdays (admin: all). Lists dates in the next **35 days** whose proposal exists and whose registration has not yet opened, and dates that already have a configured row. Each item: date, weekday, reason, proposed kind and shifts, capacity, `registration_opens_at`, and state `proposed` (no row yet) or `configured` (row exists: kind, shifts, and `source` = `manual` or `auto`, from the audit record).
- Shown as a card in the Day Manager hub: **חגים וערבי חג קרובים**, with a link to the manual route (§18A.9).
- Early enough: a proposal appears 35 days before its date. Templates open a date at most 14 days before it, so under the templates every proposal is visible at least 21 days before registration opens.

### 18A.7 Fallback when the manager does not respond (approved) [D] + [P]

> Simplification (§31.3): the fallback sends one notification to each responsible manager through the existing outbox, delivered by the existing push and in-app mechanisms. There is no persistent action item, no acknowledgement button or endpoint, no new table and no migration.

- At `registration_opens_at`, auto-open creates the date from `operational_proposal(d)`. **Registration opens on time** regardless of confirmation.
- The created date is a normal activity date from then on. Later changes follow existing rules: timing changes; shift types may be added; kind may be changed only while the date has no activity (existing `change_kind` rule).
- Notice: approved wording and per-date deduplication in §32.5. One informational notification to each responsible manager when the fallback creates the date. No action item and no acknowledgement (§31.3).

### 18A.8 Reminder timing and deduplication (H-1) [P]

- **Timing:** one reminder per proposal, at **`registration_opens_at − 2 days`**, sent at the first worker pass at or after that instant. If the window opens less than two days after the first pass, the reminder is sent at the first pass. Reason: default templates open dates 5 days ahead, so the reminder goes out roughly three days before the holiday. Managers have time to review and the reminder comes well before opening.
- **Who:** `day_manager_ids(db, weekday, now)` (`notifications/outbox.py:70`), which includes temporary managers and falls back to admins.
- **Event:** `holiday_config_needed`. Approved text (§32.5): "יום הפעילות בתאריך {date} זוהה כחג או ערב חג. יש לבדוק את מתכונת הפעילות לפני פתיחת ההרשמה." The date is rendered from the payload.
- **Dedup:** prefix `holiday_proposal:{activity_date}`. `enqueue` appends the recipient (`outbox.py:54`), and `dedup_key` is globally unique. One reminder per date and manager, regardless of worker restarts (§32.5).
- **Stop condition:** the reminder pass skips a date as soon as a row exists for it.
- **Implementation point:** a new function beside `enqueue_due_reminders` (`notifications/worker.py:68`), called from the same worker pass.

### 18A.9 Manual configuration route (H-2) [D] + [P]

`POST /api/manage/days` in `backend/app/days/router.py` (new file; keeps the agent-conflicting `scheduling/router.py` untouched). Body: `{date, kind, shift_kinds}`.

| Rule | Implementation |
|---|---|
| Only dates under the manager's responsibility | weekday of `date` in the actor's `managed_weekdays`, or admin. Non-managers get the existing not-found or forbidden response (`require_manage_day` pattern). |
| Before registration opens | the date's `registration_opens_at` (weekday template, `compute_timing`) must be in the future. Otherwise `409 registration_open`. |
| No overwrite | an existing row for the date returns `409 day_exists`. The response includes the existing configuration so the manager sees it. `create_day` itself returns an existing date silently; the route must not use that behaviour. |
| No duplicate dates, no race with auto-open | take `pg_advisory_xact_lock(AUTO_OPEN_LOCK_KEY)` (`days/auto_open.py`) in the same transaction, then check existence. The unique constraint `(station_id, local_date)` is the backstop; an `IntegrityError` maps to `409 day_exists`. |
| Validation | `kind` in `DAY_KINDS`; `validate_shift_kinds` (evening mandatory; allowed types per kind; no reinforcement on special kinds, `allowed_shift_kinds`). Capacities from existing templates. |
| Creation | existing `create_day(db, d, now, actor, kind, shift_kinds)`; audit `day_create` with the actor. |
| Date not in the future | `400` for past dates. |
| Confirmation | the created row is the confirmation. No separate confirmation state (§18A.10). |

**Superseded by §32.3 (C1, C2).** The guard proposed here is removed by decision 3, and the earlier "refuse kind changes after opening" fix is withdrawn. The required change is different: `change_kind` must keep registrations, assignments and shifts.

### 18A.10 Migration assessment [P]

**No migration.** The data model already supports the requirements:

- Proposals are computed (§18A.5).
- Confirmation is the existence of the activity-date row, created by the manager (§18A.9).
- Manager identity and time are in the existing audit table (`record`).
- Reminder dedup uses the existing outbox `dedup_key` (`ON CONFLICT DO NOTHING`).
- The source of an existing date (`manual` or `auto`) comes from the audit record of `day_create` / `day_auto_create`.

A new table would be justified only for storing a manager's *dismissal* of a proposal with a reason. The approved workflow does not require that, so it is not introduced.

### 18A.11 Changes to existing code (for H1–H2) [P]

- `days/holidays.py` (new): library wrapper, scope, eve rule, `operational_proposal`.
- `days/service.py`: `opens_by_default` accepts the day kind, so morning is open on holiday eves (approved exception); `default_kind` is not changed (the proposal decides the kind).
- `days/auto_open.py`: `ensure_open_dates` creates from `operational_proposal(d)` when it returns a proposal; otherwise `auto_shift_kinds` as today.
- `days/router.py` (new): `POST /api/manage/days`; `GET /api/manage/holiday-proposals`.
- `admin/router.py:226`: refuse kind changes after opening (§18A.9).
- `notifications/worker.py`: reminder pass for holiday proposals; fallback notice.
- `notifications/outbox.py`: two new `EVENT_TEXT_HE` entries.
- `backend/app/main.py`: one `include_router` line for `days/router.py`.
- Frontend: Day Manager card (H3); Admin copy at `Admin.tsx:169` and `:203`.

### 18A.12 Phasing and independence from the calendar [P]

- **Core calendar (P2–P8, approved):** no dependency on any of this section. It shows whatever `kind` and shifts exist.
- **H1 — classification and proposal:** `operational_proposal`, the scope and eve rule, auto-open integration, the morning-on-eve exception. The kind guard is not part of H1 (§32.2–§32.3). Tests in §27.1.
- **H2 — manual route and reminders:** `POST /api/manage/days`, `GET /api/manage/holiday-proposals`, reminder pass and fallback notice.
- **H3 — manager card and copy:** Day Manager hub card; Admin copy. After H2.

### 18A.13 Regression risks [P]

| Risk | Mitigation |
|---|---|
| Future holiday dates now get holiday kind and morning-plus-evening shifts | only dates created after H1 are affected; existing dates are untouched; release note; admin report of dates whose kind differs from the proposal |
| Eve exception opens morning registration on eves | limited to `holiday_eve`; tests that Friday mornings stay hidden and holiday mornings stay hidden |
| Library data changes yearly | version pinned; tests against fixed 2026 and 2027 fixtures |
| Civil-date eve rule differs from halakhic sundown start | documented limitation; manager review (§18A.7–8) catches misses; manual route for corrections |
| Manual creation races with auto-open | advisory lock, existence check, unique constraint, `409` mapping |
| Reminder floods | one dedup key per date and manager |
| Manager configures after opening | refused by §18A.9 |

### 18A.14 Decisions

- **Approved and recorded:** G-1, G-2 (including the eve morning exception), G-4, H-1, H-2, the fallback, the reminder timing (§18A.8), and the no-migration approach.
- **Still to confirm (not blocking the core calendar):** assumption A9 (holiday mornings opened by the manager). The optional fallback notice (§18A.7).
- **Gap found and proposed fix:** the kind-change route after opening (§18A.9).

---

## 19. Retention and historical personal status

### 19.1 Verified retention [V]

D-64: 60 days after the last shift ends, `purge_expired` (`scheduling/retention.py:28`) deletes schedule rows (slots, assignments, cancellations, attention rows, boarding) and sets `purged_at`. `Registration` and `RegistrationChoice` rows are not deleted. Nothing reads them by date range.

### 19.2 What remains after the purge [V]

Remains: activity dates, shifts, the version header with `purged_at`, registrations and choices. Deleted: assignments, boarding, cancellations.

### 19.3 Calendar rule [P]

For a purged date the calendar cannot know whether an assignment existed. It shows `outcome_unavailable` and the sheet says `פרטי השיבוץ לא זמינים עוד`. A registration fact may still be shown. The calendar does not reconstruct history from registrations.

### 19.4 Volunteer statistics and profiles [D] + [P]

Long-lived information (last actual participation date, completed rides for trainees, relevant professional and mentoring information) is owned by the volunteer domains. The scheduling agent consumes it from there. The calendar does not depend on `volunteer_participation`. No retention policy is changed by this feature.

---

## 20. Date and time handling

Instants in UTC; formatting in Asia/Jerusalem. Local dates as `YYYY-MM-DD`. Weekday 0 = Sunday (D-01). DST via `local_dt` (D-02). The frontend grid works on date strings, not `Date` arithmetic across midnight. Shift in progress until `ends_at`; completion as `historical` in `/api/schedule` (`scheduling/router.py:44–50`). Holiday dates are civil dates from the library, mapped to `local_date` without offset.

---

## 21. Performance and load

Volume: one station, a few hundred volunteers. Calendar range at most 62 days. Constant query count per endpoint. Response under about 20 KB for a month. Upcoming list: the viewer's own rows, a few per week. No caching layer. Polling load per §14.3. Calendar bundle lazy-loaded.

---

## 22. Impact on existing workflows

| Workflow | Change | Risk | Tests |
|---|---|---|---|
| Volunteer home | calendar-first; list alternative; card and registration rows leave home | mobile layout; discoverability of actions | e2e `phone`, `desktop` |
| Registration, edit, cancel, late requests | unchanged; calendar reflects them | none | `test_registration*.py`, `test_cancellation.py`, `test_registration_requests.py` |
| Publication and republication | defect fixed (`6fdd20a`) | agent integration (§16.4) | `test_publication_notifications.py`, `test_republication_after_self_cancel.py` |
| Auto-open date creation | holiday kind suggestion (H1, after G-1, G-2, G-4) | future holiday dates change format | `test_auto_open.py`, new holiday tests |
| Manager date creation | new route (H2, after approval) | race with auto-open | `test_auto_open.py`, new route tests |
| Kind and timing changes | unchanged routes | none | `test_calendar.py` |
| Web Push and service worker | `sw.js` posts refresh message (P7) | service worker review | `test_push.py`; device check |
| Notifications page and notice | compact entry; notice unchanged | none | e2e |
| Admin calendar `/admin/calendar` | unchanged; Admin's home calendar is separate | confusion | e2e |
| Scheduling agent | calendar reads published state only; agent tests run at merge | git conflicts (§6.3) | agent tests at merge |
| Existing API consumers | endpoints unchanged | none | full suite |

Home sections: "השיבוץ הבא שלי" replaced (endpoint kept); "הרשמה למשמרות" rows move to the sheet and list (endpoint kept); "הודעות" becomes one entry; "נדרשת פעולה" and the notice unchanged.

---

## 23. Future Google Calendar compatibility

Not implemented. External calendar name when built: **התנדבות מד״א**. Boundaries kept now: assignments identified by `(version_id, shift_id, user_id)` (`uq_assignment_person_shift`, `scheduling/models.py:82`); the API exposes stable `shift_id` and `activity_day_id`; a future sync reads `shift_states()`; publication outbox events are the trigger; UTC plus Asia/Jerusalem local dates. The external event schema is not designed here.

---

## 24. Alternatives and trade-offs

- **Read model:** extend `GET /api/registrations` (rejected: future-only, 60-day cap, changes contract); client-side join (rejected: crew exposure, rules in browser, D-77); **dedicated read model with two endpoints (recommended)**; persisted status table (rejected: redundant state, migration); calendar on its own route (rejected for v1; §8.5).
- **Frontend calendar:** third-party library (rejected: size, RTL, accessibility, dependency); date picker only (rejected: no status); **in-house monthly grid (recommended)**.
- **Refresh:** return or action only (rejected: review item 6); **polling plus push plus triggers (recommended)**; WebSockets or SSE (rejected for now; §14.5).
- **Holiday creation:** automatic kind from the library in `default_kind` (**recommended**, fixes C1); manual-only classification (current; contradicts the approved format table); **pre-creation by manager with `create_day` (recommended for exceptions, §18.5)**; a stored override column (rejected: migration not needed under the approved rules).

---

## 25. Risks

> Revision 5 adds these risks (mitigations in §31):
> - R27: Day Managers' managed-weekday dates appear in the calendar; their rows must stay their own (§31.6, tests required).
> - R28: the management shortcut is navigation only; the backend policies must refuse any write or read not allowed (§31.6).
> - R29: fallback notices to several managers, or after a change of responsibility (§31.3).
> - R30: resolved by decision 3 (§32.2). No guard; registrations and assignments are preserved (§32.3).
> - R31: polling load is unmeasured; ETag is decided by measurement (§31.7).
> - R32: time-dependent lifecycle transitions can be missed by any change-detection shortcut (§31.7).
> - R33: publication-to-client latency is up to 15 seconds with the page visible and depends on push delivery otherwise (§31.7).
> - R34: the home component is large and its focus behaviour is untested (§31.9).

| # | Risk | Status and mitigation |
|---|---|---|
| R1 | Palette reads as "assigned" | legend text; check icon; green = published |
| R2 | Retention makes past assignments invisible | `outcome_unavailable`; tests |
| R3 | Republication notifies a cancelled volunteer | **fixed** (`6fdd20a`); test |
| R4 | Few "not yet open" dates exist | grey only for existing dates |
| R5 | Guest invitation expires | sources 2–4 keep the date visible |
| R6 | Guest removed; `direct_add` invitation stays pending | neutral display; optional follow-up |
| R7 | Morning or reinforcement toggled after registration | per-shift self-selectability; §9.5 |
| R8 | Publication while the volunteer views | refresh; actions re-check under lock |
| R9 | Two tabs | refresh on focus; `expected_revision` |
| R10 | Shift started, never published | `ended_unpublished`; §10.2 row 6 |
| R11 | Merge conflicts with agent branch | new modules; one include line; §6.3 |
| R12 | Migration numbering (origin/develop now has `0004`) | calendar and holiday work add none |
| R13 | Decision-number collisions | next free number at merge |
| R14 | Hebrew copy | approve §8.6 before P4 |
| R15 | Offline expectations | §15 decided |
| R16 | Service worker change (P7) | small change; device check; polling covers failures |
| R17 | Polling load | 15 s, visible only, backoff; measure |
| R18 | Stale responses overwrite newer | sequence guard; tests |
| R19 | Polling extends session | background header; test |
| R20 | `Volunteer.tsx` grows | new components in `pages/home/` |
| R21 | Admin sees more than volunteers | server scope; tests |
| R22 | **Holiday contradiction C1 in production** (future holiday dates created as ordinary) | fix in H1 after G-1, G-2, G-4 decisions |
| R23 | Holiday scope and eve rule undefined (G-1, G-2) | decisions required before H1 |
| R24 | `app.calendar` name shadows stdlib in some import paths | imported by package path; import test |
| R25 | Manager endpoint creates dates against the rule | refused after opening; weekday authorisation; tests |
| R26 | Calendar release depends on develop rebase (G4) | rebase onto `origin/develop` before P8 |

---

## 26. Implementation plan and phases

Nothing beyond the completed items starts before the final plan is reviewed.

### Completed

- **P0 — Decisions (partly done):** defect approved; agent independence confirmed; holiday library approved. Open items in §30.1.
- **P1 — Defect fix:** commit `6fdd20a` on this branch with regression tests. Full suite passed.
- **P2 — Backend calendar domain (implemented, revision 4):** `backend/app/calendar/{__init__,service,schemas,router}.py`; `main.py` one include line; `backend/tests/test_calendar_personal.py` (13 tests). Full backend suite green on `mda_calendar_test`.
- **P3 — Frontend pure logic (implemented):** `frontend/src/calendarDates.ts`, `frontend/src/calendarState.ts`; `frontend/tests/calendarDates.test.ts`, `frontend/tests/calendarState.test.ts`. `npm test` green.
- **P4–P7 (implemented):** `frontend/src/pages/home/HomeCalendar.tsx` (switch, month grid, legend, date sheet, list cards), `frontend/src/pages/home/useHomeData.ts` (refresh rules §14), `Volunteer.tsx` home switched by `VITE_HOME_CALENDAR=1`, styles appended to `styles.css`. Not yet implemented: neighbour-month prefetch, the `sw.js` push refresh message (P7 sub-item), ETag. Typecheck and build green.

> Revision 5: the ordering in §31.15 supersedes the phase lists below. Revision 6: §32.8 supersedes §31.15. Completed items keep their status here.

### Calendar phases (after review)

- **P2 — Backend calendar domain.** New `backend/app/calendar/{__init__,service,router,schemas}.py`; `backend/tests/test_calendar_personal.py`; one `include_router` line in `main.py`; boolean `require_manage_day` wrapper. Done when tests pass on `_test`, no other person's data, admin scope tested, 300-item list test passes.
- **P3 — Frontend pure logic.** `calendarState.ts`, `calendarDates.ts` and unit tests; palette contrast test. Done when every row of §9 and §10.2 has a test.
- **P4 — Home shell.** `Volunteer.tsx` home section: switch, preference, removal of next-assignment card and registration rows, notifications entry. Behind a feature flag. Done when preference persists and notices are visible in both views.
- **P5 — Calendar grid, legend, sheet, Admin variant.** Components in `pages/home/`; `styles.css` calendar tokens. Done when keyboard and screen-reader labels, RTL at 375 px and desktop, no red status, sheet links match server `links`.
- **P6 — List.** `MyShiftsList`, `ShiftCard`. Done when card layout matches §8.3 and §10.2, including the same-date case, and the list is not limited to the month.
- **P7 — Refresh engine.** `useHomeData.ts`; `sw.js` refresh message; optional ETag. Done when sequence guard, hidden-page pause, 401 stop, stale banner and push refresh are tested.
- **P8 — Release.** Rebase or merge `origin/develop` (G4) and run every gate. E2E journeys (§27.3), accessibility pass, release note, feature flag on in staging. Gate: full backend suite; `npm test`; typecheck; e2e `phone` and `desktop`.

### Holiday phases (separate, after the decisions)

- **H1** — `days/holidays.py` and `default_kind` extension (C1); tests for approved scope, eve rule and precedence. Blocked by G-1, G-2, G-4.
- **H2** — `POST /api/manage/days` in `days/router.py` (§18.5). Blocked by approval.
- **H3** — Admin copy and calendar holiday labels (text only). After P8.

### Dependency graph and critical path

```mermaid
flowchart LR
    P1[P1 defect fix - done] --> P8[P8 release]
    P2[P2 backend calendar] --> P4[P4 home shell]
    P3[P3 pure frontend logic] --> P4
    P4 --> P5[P5 grid, sheet]
    P4 --> P6[P6 list]
    P5 --> P7[P7 refresh]
    P6 --> P7
    P7 --> P8
    H1[H1 holiday classification] -.-> H2[H2 manager creation]
    H2 -.-> H3[H3 labels]
    P8 -.-> H3
```

Critical path: **P2 → P4 → P5 → P7 → P8**. P3 runs alongside P2. The holiday phases are independent of the calendar: they can start once their decisions are made, and nothing in P2–P8 waits for them. The calendar does not depend on the scheduling agent.

---

## 27. Testing strategy

> Revision 5: the test lists below remain. Their current status and the expanded gates (automated, browser and device) are in §31.14.

### 27.1 Backend [P]

New file `backend/tests/test_calendar_personal.py`:

- Relevance: Saturday for volunteers with and without level; home weekday; invitation before and after expiry; admin scope.
- Registration states: none, yes, no, cancelled, reopened, late.
- Personal statuses: assigned; registered pending; registered not assigned after publication; none; boarding counts as assigned.
- Published versus draft; republished assignments visible.
- Multiple shifts per date; started evening; checkmark plus per-shift detail.
- Upcoming list: assignment beyond the calendar range returned; 300 items; ended and cancelled excluded; started unpublished registration excluded.
- Exceptional assignment on a non-home weekday visible (D-66).
- Cancellation removes assignment; cancelled choice has no icon.
- Purged dates: `outcome_unavailable` (use `purge_expired`).
- Authorization: inactive, pending, other user, admin scope, volunteer refused admin scope.
- Time: local midnight; DST; shift ending at `now`.
- Range validation: 400 for span over 62 and `from > to`.
- Import: `app.calendar` imports under the test runner.
- Compatibility: `test_next_assignment.py`, `test_registration.py`, `test_schedule_history.py`.

Holiday tests (H1–H2): library scope per G-1; eve per G-2 on every block of the 2026 fixture; Friday and Saturday holiday combinations per G-4; auto-created holiday is `holiday` with evening only (Sun–Fri) and morning plus evening (Saturday); existing dates unchanged; manager route refused for other weekdays and after opening; route respects `create_day` validation; race with auto-open.

### 27.2 Frontend unit tests [P]

`calendarState.test.ts` (tones, icon priority, cancelled choices, month grid including leap February and year change); `calendarDates.test.ts` (date arithmetic across month and year ends); palette contrast ≥ 4.5:1.

### 27.3 End-to-end journeys [P]

1. Register → list shows `נרשמת · ההרשמה פתוחה`; calendar shows clipboard.
2. Registration closes → `ממתין לשיבוץ`; cell `closed_awaiting`.
3. Publish → `שובצת` with check; cell `published`.
4. Republish with change → new ambulance after refresh.
5. Cancel before start → card leaves the list; sheet shows `בוטל`.
6. Registered, not assigned after publication → X icon; no card (same-date case included).
7. Month navigation, `היום`, selection, ring.
8. View switch persists; default is calendar.
9. Push message causes a refresh (test double).
10. Connection loss → stale banner after two failed polls; recovers.
11. Admin: all dates; personal icons only for own assignment; links match permissions.
12. Mobile layout; RTL alignment (shift right, status left).
13. Unpublished draft never appears.

### 27.4 Safety [P]

`world` fixture and `@example.test` accounts. Backend refuses non-`_test` databases (`conftest.py:40`). Use a dedicated test database per branch (`mda_calendar_test` was created for this work). E2E only against the local synthetic stack.

---

## 28. Deployment, rollback and release

> Revision 5: flag behaviour and default view are in §31.13. Release gates are in §31.14.

- Deployment is a separate action after merge and a release decision. Tasks do not deploy.
- Migrations: **none** for the calendar; **none** for holiday work under §18.6.
- Feature flag (D-N): `VITE_HOME_CALENDAR=1` enables the calendar-first home. Off means the current home.
- Backend endpoints are additive and may stay in place with the flag off.
- Rollback: switch the flag off or revert the frontend build. No data changes.
- Holiday work: pinned `holidays` version; release note explains that future holiday dates are classified automatically; no change to existing dates.
- Release note (Hebrew, copy to approve): the calendar and list; updates appear within about 15 seconds while the page is open; not instant.
- The service worker change needs a new shell version; verify on a device.

---

## 29. Acceptance criteria

> Revision 5: criterion 22 is amended by §31.3 (fallback notification, no action item). Additional release criteria are in §31.14: management shortcut, accessibility checks, contrast test, measurement thresholds, end-to-end journeys, browser and device checks.

1. The calendar is the default home view for a device with no stored choice; the list is one tap away; the choice persists on the device.
2. The home page shows no registration or assignment list under the calendar.
3. Selecting a relevant date opens a sheet whose actions are existing screens.
4. A published live assignment appears in the list as `שובצת`; white card; shift information right; status left.
5. After publication, a registered but unassigned shift is not in the list, even when another shift on the same date is assigned.
6. Cancelled, ended and unpublished-unassigned shifts are not in the list.
7. The upcoming list contains every future relevant item, whatever the calendar month.
8. Drafts and agent proposals never appear in a volunteer's responses.
9. A volunteer's own cancellation removes the item at once.
10. Shifts leave the list at `ends_at`.
11. Only existing relevant dates show a status; no future date is projected.
12. Lifecycle and personal icon are separate; every status has a text label.
13. Selection: dark-grey outline; today: ring; no red in calendar.
14. Admin sees every existing date and its state; personal icons refer only to the Admin's own assignments.
15. A purged date never shows "not assigned".
16. Refresh within about 15 seconds while visible, on return, after actions, at boundaries, on reconnect and on push; polling does not extend the session; stale responses never overwrite newer ones.
17. Offline, the calendar is not presented as current; failed refresh is labelled.
18. Notification-off notice, required actions and notifications entry remain visible.
19. No response for a volunteer contains data about other people.
20. No migration for the calendar.
21. **Done:** republication defect fixed with regression test (`6fdd20a`).
22. Holiday criteria (after H1–H2): a date in the approved scope is created with its holiday kind and approved shift types; existing dates unchanged; a Day Manager can create an exceptional date before its window opens and cannot after; no unrequested dates are generated.
23. Backend tests, frontend unit tests, typecheck and e2e pass on the local stack after the branch is rebased on `origin/develop`.

---

## 30. Decisions, gaps and assumptions

### 30.1 Decisions requiring your answer

> Revision 5: items resolved in §31.1 are closed. The open items are listed in §31.17. The table below is kept for traceability.

| # | Item | Options | Recommendation |
|---|---|---|---|
| **G-1** | **Which library entries are operational holidays** (§18.2). Options: `public` category only (includes Independence Day); public minus Independence Day; Yom Tov only; plus `optional` days (Chol HaMoed, memorial day). | as listed | Yom Tov only (exclude Independence Day and memorial days; Chol HaMoed follows the weekday rule). Confirm. |
| **G-2** | **Eve rule** (§18.2): the civil day before each block of consecutive holiday days in scope. Pesach 7th day then has an eve on Apr 7. | block-start rule / first day of Yom Tov only | block-start rule |
| **G-4** | **Holiday on Friday or Saturday**: kind precedence (§18.4). | holiday wins; Friday or Saturday kind wins | holiday wins; weekday Saturday rules unchanged |
| **H-1** | Approve **automatic holiday kind at auto-creation** (fixes C1). This changes future dates only. | approve / keep manual | approve after G-1, G-2, G-4 |
| **H-2** | Approve **manager route** `POST /api/manage/days` (§18.5), weekday authorisation, refused after window opens. | approve / keep Admin only | approve |
| **D-M1** | Merge order with the agent branch and rebase onto `origin/develop` (G1–G4). Calendar release does not depend on the agent. | agent first / calendar first | calendar first; agent rebases |
| **D-J** | Hebrew copy (§8.6, §28). | approve drafts | approve |
| **D-N** | Feature flag during rollout. | include / not | include |
| **D-M** | "Assignment updated" marker in v1. | include / defer | defer |

Decisions already approved and not reopened: calendar-first default; list content and exclusion rules; in-house calendar; `backend/app/calendar/` read-only domain; no tables; independence from the scheduling agent; push-plus-polling refresh; palette in §9.2; approved Hebrew terms; no projection of future dates; Admin access to all dates and published schedules; retention 60 days; no dependency on `volunteer_participation`; offline online-only; Google Calendar later; defect fix (done).

### 30.2 Blocking dependencies

- Holiday phase H1 is blocked by G-1, G-2 and G-4.
- Holiday phase H2 is blocked by H-2.
- Calendar release (P8) is blocked by the rebase on `origin/develop` (G4) and by D-N, D-J.
- Nothing in the calendar phases is blocked by holiday decisions or by the agent.

### 30.3 Assumptions [A]

- A1. Saturday relevance = every active volunteer with a level, as in `registerable_days`.
- A2. Day managers see their personal calendar with volunteer rules plus managed-weekday dates. *Superseded by D-107:* Youth Managers and Admins both get the all-dates scope.
- A3. One active published schedule per date (`latest_published_version_id`).
- A4. `Shift.self_selectable` changes only through `set_morning_registration` and shift creation.
- A5. The PWA shell updates through network-first navigation.
- A6. Devices have `localStorage` for the view preference (verify in P4).
- A7. The calendar is the default for every device without a stored choice, including existing users.
- A8. The `holidays` library's `public` and `optional` categories are as observed in version `0.110`; the pinned version is verified at H1.

### 30.4 Verification notes

- Line references: `e798596` and `6fdd20a`; agent references on `feature/agent-ai-proposals`; `origin/develop` = `7f50117`.
- Defect: verified by running tests on `mda_calendar_test` before and after the fix. Existing backend suite passed after the fix.
- Agent branch: `_snapshot` body compared; call sites read; its repair test not executed here.
- Holiday categories: observed with `holidays` `0.110` in a scratch environment. Nothing installed in the repository.
- Push and session findings come from reading `sw.js`, `push.ts`, `api.ts` and `access/dependencies.py`. No device test was run.
- The main checkout (`/Users/adikoren/Projects/mda/youth-platform`) was not touched.

---

## 31. Revision 5 — final decisions, reconciliation and remaining plan

Revision 5 applies the decisions of the final design review. Where it changes an earlier section, that section carries a pointer here. Nothing is removed silently: superseded items are listed in §31.1 with their replacement.

### 31.1 Final decisions

| Topic | Decision | Status |
|---|---|---|
| Holiday morning registration | On operational holidays, including Yom Kippur, morning registration stays manager-opened under the existing rules. | Approved |
| Holiday eves | Youth volunteers may register independently for morning and evening, subject to existing eligibility. Format: two morning, two evening, no reinforcement (Friday format). | Approved |
| Independence Day | Regular day by default; the manager may override it before registration opens. | Approved |
| Fallback | If the manager does not confirm or modify the proposal before opening, the default holiday configuration is applied, registration opens on time, and the responsible managers are notified through the existing push and in-app notifications. **No persistent action item, no acknowledgement button, no table, no migration.** | Approved (supersedes the earlier action-item proposal) |
| Advance reminder | One reminder at `registration_opens_at − 2 days` (§18A.8). | Approved |
| Manager confirmation | Optional. Confirming means creating the date through the manual route before opening. | Approved |
| Hebrew copy | Approved table in §31.5. | Approved |
| Management shortcut | `לניהול הסידור` in the date sheet, shown only when the server reports management permission. | Approved |
| Measurement before ETag | Measure first, then decide (§31.7). | Approved |
| Neighbour prefetch | Not required for the initial release (§31.8). | Approved |
| Accessibility gaps | Focus trap, focus restoration, Home/End, status descriptions, palette test, RTL checks: all required before release (§31.9). | Approved |
| Rebase | Only after explicit approval to resume implementation (§31.12). | Approved in principle |
| Feature flag | Kept as the rollout fallback. Off in production until release is approved. Once enabled, calendar is the default for users without a saved preference (§31.13). | Approved |
| Holiday guard | Superseded by decision 3 (§32.2): no guard. Operational flexibility applies after registration opens. | Approved (§32) |
| Module boundaries | `app.calendar` is read-only; holiday logic stays in `days`; no `volunteer_participation` dependency; Google Calendar later as `התנדבות מד״א`. | Approved |

### 31.2 Holiday morning and eve rules (resolved)

- Assumption A9 is resolved: on operational holidays, morning registration follows the existing manager-opened rule, Yom Kippur included.
- Holiday eves are the only exception to D-46/D-86 for morning registration: youth volunteers may register independently, subject to existing eligibility. Eve format: two morning, two evening, no reinforcement.
- The civil-date eve rule (§18A.2) is kept. Manager review and manual configuration cover exceptions.

### 31.3 Fallback notification (replaces the action-item proposal)

**Simplification (final review).** The fallback notice uses only the existing notification and deduplication infrastructure: `enqueue`, the existing worker, existing push delivery and the in-app notification list. Nothing is added to the data model. Not added: an action item in `נדרשת פעולה`, an acknowledgement button or endpoint, persistent action-item state, a table, or a migration. The reminder (§18A.8) and optional manager confirmation (creating the date before opening) are unchanged.

**Lifecycle of a holiday proposal**

1. **Proposed:** the date does not exist yet. `operational_proposal(d)` (§18A.5) gives the configuration.
2. **Reminder:** at `registration_opens_at − 2 days`, the reminder pass notifies the responsible managers (§18A.8). Recipients are recomputed on each pass until opening, and the per-user dedup key prevents repeats.
3. **Confirmed or modified by the manager:** the manager creates the date through `POST /api/manage/days` before opening. The created row is the confirmation. No fallback follows.
4. **Fallback:** if no row exists at opening, `ensure_open_dates` creates the date from the proposal and registration opens on time. In the same transaction it enqueues `holiday_config_applied` for the responsible managers. The date is then a normal activity date.

**Recipients, dedup and responsibility changes**

- Recipients: `day_manager_ids(db, weekday, now)` (`notifications/outbox.py:70`). This includes permanent and temporary managers valid at that moment, and falls back to admins when nobody manages the day. Evaluated when the notice is enqueued.
- Multiple managers: every current responsible manager receives the notice. There is no single owner.
- Responsibility change before opening: a newly appointed manager receives the reminder on the next pass (if still before opening). A removed manager receives nothing new.
- Dedup: prefix `holiday_config_applied:{activity_date}`. `enqueue` appends the recipient (`outbox.py:54`), and `dedup_key` is globally unique. One notice per date and manager (§32.5).
- Delivery: the existing worker sends push where a subscription exists and writes the in-app notification. Read state follows the existing notification behaviour.
- Audit: the auto-creation is recorded (`day_auto_create`, with the proposal reason). Manual creation is recorded (`day_create`).

**Hebrew (approved, §32.5):** `holiday_config_applied`: "ההרשמה ליום הפעילות בתאריך {date} נפתחה בהתאם למתכונת החג המוגדרת במערכת."

**Not included:** no action item in `נדרשת פעולה`, no acknowledgement endpoint, no persistent action-item state, no table, no migration.

### 31.4 Holiday guard: affected operations (superseded by §32.2)

> Superseded. Decision 3 removes the guard. The table below is kept for traceability; §32.2 and §32.3 govern.

| Operation | Route | Affected by the guard? | Reason |
|---|---|---|---|
| Change day kind | `PATCH /api/days/{id}/kind` | **Yes:** refused with `409 registration_open` | The format change the review asks to block. |
| Change timing | `PATCH /api/days/{id}/timing` | No | Existing manager adjustment rule. |
| Add a shift type | `POST /api/manage/days/{id}/shifts` | **Open decision** | D-67 allows adding a type after publication. It changes the format's shift list. Recommendation: keep allowed, because it is an existing workflow; the kind guard is the format rule. |
| Open or close a morning | `POST /api/manage/shifts/{id}/registration` | No | D-46 manager action. |
| Edit ambulance slots and capacity | `PATCH /api/manage/slots/...` | No | Existing scheduling operation. |
| Assign, unassign, move, order | `/api/manage/...` | No | Manual scheduling must stay available. |
| Draft editing, publication, republication | scheduling routes | No | Unchanged. |
| Volunteer registration, cancellation, late requests | registration routes | No | Unchanged. |
| Manager-added participants | `POST /api/manage/shifts/{id}/participants` | No | Unchanged. |
| Manual date creation | `POST /api/manage/days` (new) | Refused after opening (`409 registration_open`) | Approved rule for manual configuration. |

### 31.5 Hebrew copy (approved)

| Context | Approved wording | Implementation today | Change needed |
|---|---|---|---|
| Archived schedule | פרטי הסידור אינם זמינים | "פורסם (הפרטים לא זמינים)" | Yes |
| Closed registration, awaiting publication (calendar legend) | ממתין לפרסום | "ממתין לשיבוץ" | Yes |
| Cancellation confirmation | האם לבטל את השיבוץ למשמרת? | "לבטל את השיבוץ למשמרת?" | Yes |
| Expired authentication | יש להתחבר מחדש למערכת | "פג תוקף ההתחברות. היכנסו שוב כדי לראות את העדכונים." | Yes |
| Arrival time | שעת הגעה | "הגעה" | Yes |
| No registration | לא נרשמת | "לא נרשמת" | No |
| Boarding assignment | שובצת בסדר העלייה | "שובצת · סדר עלייה" | Yes |
| Ambulance assignment | שובצת לאמבולנס N | "שובצת · אמבולנס N" | Yes |
| Stale data warning | לא ניתן לעדכן את הנתונים כרגע. ייתכנו שינויים בשיבוץ. | "הנתונים עשויים להיות לא מעודכנים" | Yes (banner and sheet footer) |
| Persistent acknowledgement | טופל | Not implemented | Not used (§31.3) |
| Management shortcut | לניהול הסידור | Not implemented | Add (§31.6) |

**Distinction kept:**
- `ממתין לפרסום` is the general lifecycle of the schedule (calendar legend and cell).
- `ממתין לשיבוץ` is the volunteer's personal pending registration (list card and sheet).

**Genuinely new holiday copy (approved in §32.5):**

- Reminder to managers (§18A.8, approved): "יום הפעילות בתאריך {date} זוהה כחג או ערב חג. יש לבדוק את מתכונת הפעילות לפני פתיחת ההרשמה."
- Fallback notice (§32.5, approved): "ההרשמה ליום הפעילות בתאריך {date} נפתחה בהתאם למתכונת החג המוגדרת במערכת."
- Manager card title (§18A.6, read-only): "חגים וערבי חג קרובים".
- API errors: `day_exists` — "כבר הוגדר יום לתאריך זה"; `registration_open` — "ההרשמה ליום זה כבר נפתחה. לא ניתן לשנות את סוג היום".

### 31.6 Management shortcut and manager relevance

**Gap found in the implementation:** Day Managers' dates are not in the calendar unless they are eligible for them. `relevant_days` has no clause for managed weekdays. A weekday manager who is not a home member of that weekday would not see their own dates.

**Revised relevance (approved in principle, now specified):** the calendar adds, for an actor with managed weekdays, every existing date on those weekdays (temporary appointments included while valid). Rows remain the actor's own; the only extra data is lifecycle and publication state. Admin is unchanged (every date).

**Shortcut:**

- `links.manage` is set by the server with `manages_day` (`access/policies.py:58`), which is admin or a managed weekday.
- The sheet shows `לניהול הסידור` only when `links.manage` is true. It links to `/manage/:dayId`, the existing board route, which is guarded by the existing `require_manage_day` on its API calls.
- The frontend check is navigation only. The backend is the boundary: every write and read on the board uses the existing policies.

**Permissions:**

| Actor | Dates in calendar | Management shortcut | Schedule link |
|---|---|---|---|
| Volunteer | Eligibility, assignments, own registrations | No | When published and permitted |
| Youth manager | Admin-equivalent (D-107) | Yes, all dates | Yes, as Admin |
| Day or Saturday manager (permanent or valid temporary) | Volunteer rules plus managed-weekday dates (lifecycle and publication, own rows only) | Yes, for managed weekdays | Yes |
| Admin | Every existing date (own rows only) | Yes, every date | Yes, every published schedule |

**Tests:** a manager sees managed-weekday dates with `links.manage` true; does not see other weekdays; receives no crew or names; a volunteer never gets `links.manage` true.

### 31.7 Refresh, ETag and performance: measure first

**Approved refresh strategy** (unchanged): 15-second polling while visible, push-triggered refresh, refresh on action, return, focus, reconnect and registration boundaries; no overlapping requests; stale-response protection; backoff; visible stale warning; background requests do not extend sessions.

**Measurement plan (before any ETag):**

- Scenarios: 30, 60, 120 and 240 active users. Each user keeps the home page visible and polls every 15 seconds with jitter. Run 10 minutes per scenario. Mid-run: one publication and one volunteer cancellation.
- Environment: local PostgreSQL and a single uvicorn worker on the developer machine, using a synthetic dataset of at least 240 volunteers. Production (DigitalOcean App Platform) is different and must be noted in results. The existing `seed-dataset` size is to be confirmed.
- Load generator: Python `asyncio` with `httpx` (already a dependency). No new dependency.
- Sessions: real logins with synthetic accounts.

**Metrics:**

- Latency p50, p95, p99 for each endpoint.
- Response size in bytes.
- Database statements per request (SQLAlchemy event counter in a measurement run, or `pg_stat_statements`).
- Server CPU and resident memory (sampled with `ps`).
- Error rate (non-2xx and timeouts).
- Overlapping polls per client (must be zero by design).
- Actual poll interval distribution.
- **Publication-to-frontend latency:** time from the publication's `published_at` to the first poll response that contains the new revision. Measured with a synthetic client that polls at 15 s. Push latency is measured separately on devices.

**Proposed thresholds (to confirm):** p95 under 300 ms for both endpoints at 240 users; zero errors; CPU under 50% of one core at 240 users; a busy volunteer's month response under 30 KB; publication-to-frontend latency at most 20 seconds with the page visible.

**Decision rule:**

1. If the thresholds are met, no ETag.
2. If not, first optimise the queries (batching, indexes).
3. Then ETag over the response body. This saves bandwidth, not database work.
4. A revision-only check is considered only after 3, and only with a time limit.

**Time-dependent lifecycle (for any change-detection design):** the response changes with time even when no row changes. Transitions include `opens_at`, `closes_at`, local midnight after the date, shift `starts_at` (cancellation and answer rights) and `ends_at` (leaves the upcoming list). A revision-only check must return `valid_until` (the next boundary), and clients must refetch at that instant. A body-hash ETag is correct by construction, because `now` is part of the body. The 15-second poll already catches transitions within 15 seconds; the boundary timer makes them precise.

**No caching infrastructure** is added without a measured reason.

### 31.8 Neighbour prefetch

Not required for the initial release. Each month is fetched when the user navigates to it. Reconsider only if browser testing shows a real usability or performance problem.

### 31.9 Accessibility and implementation quality

**Required before release (gaps from the implementation review):**

- Focus trap in the date sheet, with Tab and Shift+Tab kept inside it.
- Focus restoration: on close, focus returns to the cell that opened the sheet.
- Keyboard: arrows move between dates; Home and End go to the start and end of the week; PageUp and PageDown change month; Enter and Space select.
- Status descriptions: each cell's accessible name includes the lifecycle label and the personal label (already implemented). Add `aria-describedby` to the legend.
- Palette contrast: a unit test asserts each text colour against its background reaches 4.5:1. The values are in §9.2; the test does not exist yet.
- Management shortcut (§31.6).
- Mobile and desktop RTL checks with screenshots (§31.14).

**Size of `HomeCalendar.tsx`:** 290 lines, mixing the view switch, grid and keyboard logic, sheet, list cards and icons.

**Proposed split (only where responsibilities differ):**

- `pages/home/HomeCalendar.tsx`: container (view state, data hook, actions).
- `pages/home/calendar/CalendarPanel.tsx`: month header, grid, keyboard.
- `pages/home/calendar/CalendarLegend.tsx`.
- `pages/home/calendar/DateSheet.tsx`: dialog, focus trap, restoration.
- `pages/home/list/MyShiftsList.tsx`: list and cards.
- `pages/home/Icon.tsx`: shared icon.

This is not a copy of an earlier theoretical hierarchy. The split follows the responsibilities that changed.

### 31.10 API contract review

Fields in the calendar and upcoming responses, checked against the frontend code (grep of `frontend/src/pages/home` and `calendarState.ts`):

| Field | Used by the UI | Justification | Action |
|---|---|---|---|
| `server_now` | Yes (boundary timer) | Countdowns and boundaries use the server clock. | Keep |
| `from`, `to` | No | Echo of the requested range; useful for clients and tests. | Keep (cheap) |
| `scope` | No | Admin's view differs from a volunteer's. The UI could label it. | Keep, or remove before release if unused |
| `days[].lifecycle`, `personal` | Yes | Core contract. | Keep |
| `days[].publication.published`, `purged` | Yes | Core contract. | Keep |
| `days[].publication.revision` | No | Reserved for the optional assignment-updated marker (D-M). | Keep only if D-M is approved; otherwise remove |
| `days[].weekday`, `weekday_name` | `weekday` yes; `weekday_name` no | The name is a constant the UI already has. | Remove `weekday_name` |
| `days[].window`, `opens_at`, `closes_at` | Yes | Sheet and boundaries. | Keep |
| `days[].links.register`, `schedule`, `manage` | Yes | Server-decided navigation (§31.6). | Keep |
| `shifts[].self_selectable` | No | Server rule already applied to lifecycle. | Remove from payload |
| `shifts[].can_answer` | No | The UI uses links, not rights. | Remove, or use when the registration action is shown |
| `shifts[].can_request` | No | Same as above. | Remove |
| `shifts[].registration.is_late` | No | Not shown. | Remove |
| `shifts[].registration.arrival_time` | Yes (upcoming card) | Shown as arrival time. | Keep |
| `shifts[].assignment.ambulance` | Yes | Shown. | Keep |
| `shifts[].boarding` | Yes (status) | Shown as boarding assignment. | Keep |
| `shifts[].can_cancel` | Yes | Advisory only: the cancel route applies the rule and refuses after the start. | Keep |
| Upcoming `weekday_name` | No | As for the calendar. | Remove |
| Upcoming `arrival_at` | No | Not shown. | Remove |
| Upcoming `cancellable` | Yes | Advisory (as `can_cancel`). | Keep |

Authorization is unchanged for all fields. The contract changes are before release, so there are no external consumers.

### 31.11 Module boundaries and naming

- `app.calendar` is read-only, has no tables, and writes nothing.
- Holiday detection and operational configuration are in `days`.
- The calendar does not depend on `volunteer_participation`.
- Retention stays at 60 days.
- Google Calendar synchronisation is a separate future feature. The external calendar is named `התנדבות מד״א`.
- **Standard-library check:** `import calendar` resolves to the standard library (`/opt/anaconda3/lib/python3.12/calendar.py`) both from the `backend` directory and from `/`. `app.calendar` is a sub-package and does not shadow it. The backend tests import both.

### 31.12 Git and integration (after approval to resume)

1. Fetch `origin/develop` and review the new commits since `e798596`: SSO and authentication changes, migration `0004_sso_draft_lifecycle`, `config.py`, `worker.py`, deployment and auth documentation, and the `Auth.tsx` and `SsoSignup.tsx` changes.
2. Assess SSO and migration compatibility: confirm the calendar has no migration, and that the auth changes do not change the actor model used by the calendar.
3. Integrate without changing the scheduling-agent worktree. No unnecessary branches.
4. **Resolved (§32.6):** rebase approved and done. The merge alternative is withdrawn.
5. Resolve real conflicts only. Preserve the defect fix (`6fdd20a`) and the calendar commits.
6. After integration, run the backend suite, frontend tests, typecheck, build, and the calendar and republication tests.
7. Calendar development and the scheduling agent remain independent. Manual scheduling remains available.

### 31.13 Feature flag and default view

- `VITE_HOME_CALENDAR=1` is a build-time switch. Off means the existing home. Keep it as the rollout fallback.
- Production stays off until release is explicitly approved.
- Once enabled, the calendar is the default for devices without a saved preference. The list is the alternative. The choice is stored per device.
- No duplicated registration or assignment lists under the calendar.
- Required actions (`נדרשת פעולה`), `NotificationNotice` and the notifications entry remain.
- Rollback: rebuild without the flag. No data change.

### 31.14 Testing and release requirements

Each gate is labelled **[A]** automated, **[B]** browser (Playwright on the isolated synthetic stack, with screenshots), or **[D]** physical device. **Status** is as of revision 5.

**Backend [A]**

| Area | Status |
|---|---|
| Pending and inactive rejection on calendar endpoints | Not tested |
| Cross-user isolation (no other person's data) | Partly tested (no other user id in payload) |
| Admin visibility (all dates; own rows only) | Tested |
| Manager relevance and `links.manage` (§31.6) | Not implemented, not tested |
| Boarding assignment status | Not tested |
| Ambulance ordinal | Partly tested (assignment present, value not asserted) |
| Cancellation and republication (calendar level) | Tested (defect tests and calendar cancellation test) |
| Retention and purged dates | Tested (one test) |
| Multiple shifts on one date | Tested |
| Upcoming list completeness | Tested (range independence, ended, cancelled, started) |
| Holiday classification and manual overrides (H1–H2) | Not implemented |
| Fallback notification and deduplication (H3) | Not implemented |
| Concurrent manual creation and automatic opening (H2) | Not implemented |
| Kind change after opening keeps registrations, assignments and shifts (§32.2–§32.3) | Not implemented |
| Notification deduplication (general) | Existing tests only |

**Frontend [A]**

| Area | Status |
|---|---|
| Date grid, month arithmetic, time zone independence | Tested |
| Status-to-tone, icon and label mapping; boundary calculation | Tested |
| Palette contrast | Not written |
| Calendar-first rendering, list view, feature flag, persisted preference | Not tested |
| Date sheet, focus trap, focus restoration, Escape | Not tested |
| Keyboard navigation (arrows, PageUp/PageDown, Home/End) | Partly implemented (Home/End missing) |
| Management shortcut visibility | Not implemented |
| Registration and schedule navigation | Not tested |
| White cards, shift right, status left | Not tested |
| Polling, sequence protection, backoff, stale warnings, reconnect | Not tested. Requires extracting the scheduling logic from `useHomeData` into pure functions. |
| Persistent manager action items | Removed from scope (§31.3) |

**Typecheck and build [A]:** passing.

**End-to-end [B]** (isolated synthetic environment, not production):

- Volunteer registers → date appears in the list (`נרשמת`) and the calendar (clipboard icon).
- Registration closes → `ממתין לשיבוץ` in the list; cell `ממתין לפרסום`.
- Manager publishes → `שובצת` with check.
- Manager republishes with a change → volunteer sees the new ambulance after refresh.
- Volunteer self-cancels → card leaves the list at once; confirmation text is the approved one.
- Manager cancels a volunteer → volunteer sees the change on the home page while it stays open (automatic refresh).
- Registered but not assigned after publication → X icon; no card.
- Manager shortcut visible only to authorized users; the board opens.
- Manual scheduling workflow remains fully functional (no agent involved).
- The calendar works with the scheduling agent absent.

None of these journeys exists yet.

**Browser [B]:** mobile and desktop; RTL alignment; screenshots of home, calendar, list, sheet and manager shortcut; keyboard-only path; screen-reader names checked manually.

**Device [D]:** push-triggered refresh on a supported iPhone (installed PWA) and an Android device; service-worker update after a new build; notification opens the right screen.

**Load [A/measurement]:** §31.7 scenarios and thresholds.

**Release gates:** backend suite, frontend tests, typecheck, build, e2e, browser checks, device checks, load results, and DECISIONS entries for the holiday rules and the eve exception. Feature flag stays off until release approval.

### 31.15 Remaining implementation phases (recommended order, after approval)

> Superseded by §32.8 (order and content). Kept for traceability.

1. **Relevance and shortcut (backend):** managed-weekday clause in `relevant_days`; tests in §31.6.
2. **API contract cleanup:** remove the unused fields in §31.10 before release; update tests.
3. **Frontend accessibility and copy:** focus trap and restoration, Home/End, the approved Hebrew copy (§31.5), the `ממתין לפרסום` legend, the management shortcut, and the split of `HomeCalendar.tsx` (§31.9). Unit tests for the new pure parts.
4. **Refresh logic as testable units:** move the polling, backoff and sequence logic into pure functions with unit tests (§31.14).
5. **H1 holiday classification and proposal:** `days/holidays.py`, the operational proposal, the scope and eve rule, the morning-on-eve exception, auto-open integration. No table, no migration.
6. **H2 manual route and kind guard:** `POST /api/manage/days`, the kind guard after opening, concurrency tests (advisory lock and unique constraint).
7. **H3 reminders and fallback notification:** reminder pass and `holiday_config_applied` notification through the existing outbox; recipients, deduplication; notification tests. No action item, acknowledgement, table or migration.
8. **H4 manager card (read-only):** "חגים וערבי חג קרובים", no acknowledgement.
9. **Integration:** fetch, review and merge or rebase with `origin/develop` (decision in §31.17); run all suites.
10. **Measurement:** §31.7 scenarios; decide ETag only if the rule requires it.
11. **E2E:** the Playwright journeys in §31.14 on an isolated synthetic environment.
12. **Browser:** mobile and desktop, RTL, screenshots, keyboard and accessibility pass.
13. **Device:** push and service-worker checks on iPhone and Android.
14. **Release gate:** DECISIONS entries, "as built" documentation, flag stays off until release approval.

The calendar phases (1–4, 9–14) do not depend on the holiday phases (5–8). The holiday phases do not depend on the scheduling agent.

### 31.16 Dependency graph

> Superseded by §32.8. The H2 kind-guard node is removed (§32.2).

```mermaid
flowchart LR
    R1[1 managed relevance and shortcut] --> R2[2 API cleanup]
    R2 --> R3[3 accessibility and copy]
    R3 --> R4[4 testable refresh logic]
    R4 --> INT[9 integration with develop]
    R1 --> INT
    H1[5 holiday classification] --> H2[6 manual route and guard]
    H2 --> H3[7 reminders and fallback notice]
    H3 --> H4[8 manager card]
    H4 --> INT
    INT --> M[10 measurement]
    M --> E2E[11 end-to-end]
    E2E --> B[12 browser]
    B --> D[13 device]
    D --> REL[14 release gate]
```

### 31.17 Blockers and open decisions

> Superseded by §32.11 (resolved and new blockers).

**Genuine blockers:**

1. **Rebase or merge** (§31.12): rebase rewrites the commit hashes that "preserve existing commits" asks to keep. Merge keeps them. Which?
2. **Fallback notice copy** (§31.3, §31.5): approve the new Hebrew text.
3. **Shift-type additions after opening** (§31.4): keep them allowed (recommended), or include them in the guard?
4. **Frontend test dependency:** UI component tests need a test library that the project does not have. Options: add a dev dependency (for example React Testing Library), or cover the UI in Playwright only and keep unit tests for pure logic. Which?
5. **Youth managers' shortcut:** none in this release (recommended), or a link to the youth day screens?

**Non-blocking items:** removal of the unused fields in §31.10 (recommended before release); the load-test thresholds in §31.7 (to confirm); the production load environment (the measurement uses local synthetic data).

### 31.18 Current Git status

- Branch: `feature/volunteer-home-calendar`, unchanged. Commits, newest first: `24c1030` (design doc revision 4), `e5a8b2f` (calendar-first home behind the flag), `ace2264` (calendar API), `6fdd20a` (defect fix). Base `e798596`.
- Working tree: clean before this revision update. This revision edits `docs/design/volunteer-home-calendar.md` only.
- No branches created, nothing merged, pushed, rebased or deployed. The preview configuration is untouched.
- Local artifacts outside the repository: databases `mda_calendar_test` (tests) and `mda_calendar_view` (synthetic demo data), and a scratch virtual environment. Ignored build output: `frontend/node_modules`, `frontend/dist`.

## 32. Revision 6 — final decisions, rebase and reconciliation

This section is authoritative for revision 6. Where it conflicts with §18A, §31 or earlier revisions, this section wins. Superseded text keeps a pointer here, so nothing is removed silently.

### 32.1 Status

- The rebase onto `origin/develop` is done (§32.6). Backend, frontend, typecheck, build and migration checks pass (§32.7).
- Implementation is **not** resumed. H1–H3, the kind-change and shift-type changes in §32.3, and the shortcut are not implemented. No preview configuration was changed.
- Nothing is pushed, merged or deployed. The revision 6 design update is not committed.

### 32.2 Final product decisions

| # | Topic | Decision | Status |
|---|---|---|---|
| 1 | Holiday classification | Automatic detection in the `days` domain. Independence Day is regular by default, with a manual override. Chol HaMoed follows the regular weekday format. Yom Kippur and its eve: two morning, two evening, no reinforcement. Holiday eve: Friday format (two morning, two evening, no reinforcement). | Approved |
| 1 | Registration rules | Youth volunteers may register independently for morning and evening on holiday eves, subject to existing eligibility. On operational holidays, including Yom Kippur, morning stays manager-opened. Friday and Saturday eligibility rules are unchanged. | Approved |
| 1 | Proposal and manual override | The system proposes the configuration; the responsible manager reviews or modifies it; a manual route covers dates that automatic detection misses. | Approved |
| 2 | Advance reminder | One reminder to the responsible managers at `registration_opens_at − 2 days`, with the approved text in §32.5. | Approved |
| 2 | Fallback | If the manager does not respond: the predefined configuration is applied, registration opens on time, and each responsible manager receives one informational notification (§32.5). | Approved |
| 2 | Not introduced | No persistent action items, no "טופל" button, no acknowledgement endpoints or state, no tables, no migrations. | Approved |
| 3 | Operational flexibility | After registration opens, authorized managers may change the day kind, add a reinforcement shift even where the default format excludes it, open morning shifts under existing permissions, and use existing shift-management functions. Holiday configurations are defaults, not immutable restrictions. The guard proposed in §18A.9 and §31.4 is removed. | Approved |
| 3 | Exceptional change after scheduling | Handled manually by the Day Manager through existing screens. No automatic reconciliation, reassignment, rescheduling, conflict workflow or new screens. Registrations and assignments are preserved: a kind change never silently deletes, invalidates or modifies them. | Approved |
| 4 | Management shortcut | Label `לניהול הסידור` in the calendar date sheet, shown only when the server reports management permission. Navigation only. Approved for Day Managers, Saturday Managers, Youth Managers and Admins. Youth Managers resolved by D-107 (docs/PERMISSIONS.md). | Approved |
| 5 | Hebrew terminology | Previously reviewed wording stays. The new notification wording in §32.5 is added. | Approved |
| 6 | Testing | Existing tools only: pytest (backend), `node --test` (frontend unit), Playwright (E2E). No new test dependency. All gates in §31.14 are kept. | Approved |
| 6 | Refresh and performance | 15-second visible polling stays. ETag and neighbouring-month prefetch only if measurements justify them (§31.7). | Approved |
| 7 | Rebase | Approved and done (§32.6). | Approved |
| 8 | Architecture | Unchanged: calendar-first home with a list alternative; persisted view preference; feature flag; read-only `app.calendar`; calendar independent of the scheduling agent; manual scheduling always supported; published schedules authoritative; holiday detection in `days`; existing authorization policies authoritative; no unnecessary migrations; Google Calendar later; retention unchanged. | Approved |

### 32.3 Operational flexibility: contradictions and the simplest compatible change

Decision 3 contradicts three existing rules on `origin/develop` (`266e8fb`). Each contradiction is concrete. The proposed change is the simplest one that keeps the other rules. **Nothing here is implemented.**

**C1 — a kind change is refused once the date has activity, and it deletes shifts.** `change_kind` (`backend/app/days/service.py:230–250`) refuses with `409 day_in_use` when `day_has_activity` is true (registrations, schedules, invitations, manager-added participants or a manual order). Otherwise it deletes every shift row and rebuilds them (`:242–247`). Deleting shifts that have activity would silently remove registrations and assignments, which decision 3 forbids.

- Required change: `change_kind` sets `day.kind`, increments `row_version`, and writes the existing audit record `day_kind_change`. It does not delete or rebuild shifts, does not touch registrations, assignments, invitations or schedule versions, and does not refuse because of activity or registration state.
- Effect: the kind decides the template for shifts created later and the default shift types of new dates. Existing shifts keep their times and flags. Any adjustment is manual through existing screens.

**C2 — shift types are limited to the day kind.** `add_shift_type` (`backend/app/scheduling/service.py:484–495`) refuses any kind not in `allowed_shift_kinds(day.kind)` with `shift_not_allowed`. `allowed_shift_kinds` excludes reinforcement on Friday, Saturday, holiday and holiday eve (`backend/app/days/service.py:53–56`). Decision 3 requires authorized managers to add reinforcement on any date.

- Required change: for authorized managers the kind check is removed from `add_shift_type`. `shift_exists` (one shift of each kind per date) and the database check `ck_shifts_kind` (`morning`, `reinforcement`, `evening`) remain.
- Concrete gap: `template_for(day.kind, kind)` (`backend/app/days/service.py:49–50`) uses `next(...)`, which fails when the kind is not in the day's template list. Required: fall back to the ordinary template for that shift kind. Reinforcement keeps its manager-assigned flags (`self_selectable` false).
- `validate_shift_kinds` stays for default configurations (`create_day`, auto-open, H1).

**Checked, no contradiction — eligibility.** On `develop`, `day.kind` is read only by `shift_templates_for`, `allowed_shift_kinds`, `template_for`, `change_kind` and `default_kind`. Registration eligibility (including Saturday by weekday) does not read the kind, so Friday and Saturday eligibility is unaffected.

**Authorization and integrity.** `require_manage_day` (admin or managed weekday, `backend/app/access/policies.py:63`) stays the only gate. `lock_day` stays in every write. No new route is added for these changes.

### 32.4 Management shortcut: policy and one contradiction

- `links.manage` is computed by the same policy as the board: `manages_day` and `require_manage_day` (`backend/app/access/policies.py:58–63`). It is true for admins and for actors whose managed weekdays include the date's weekday (permanent or valid temporary appointment). Saturday Managers are covered through their Saturday weekday.
- **Resolved by D-107 (C4):** Youth Managers have the same application permissions as Admins, so they see `לניהול הסידור` on every date, as Admins do. The board policy admits them through the shared full-access check (docs/PERMISSIONS.md, B4–B5).
- `links.manage` follows the same policy as the board (full access, or a managed weekday).
- Tests: true for Admins and Youth Managers on every date and for managed weekdays; false for volunteers and for managers outside their weekday.

### 32.5 Holiday notifications (approved wording)

- **Reminder** (`holiday_config_needed`) at `registration_opens_at − 2 days`, sent to `day_manager_ids(db, weekday, now)`. Approved text: "יום הפעילות בתאריך {date} זוהה כחג או ערב חג. יש לבדוק את מתכונת הפעילות לפני פתיחת ההרשמה."
- **Fallback** (`holiday_config_applied`), created in the same transaction as the date when the predefined configuration is applied at opening. Recipients: `day_manager_ids` at that moment. Approved text: "ההרשמה ליום הפעילות בתאריך {date} נפתחה בהתאם למתכונת החג המוגדרת במערכת."
- **Recipients (approved 2026-12-31, D-107 (e)):** the responsible Day Managers and, when none, Admins. Youth Managers do not receive these notices.
- **Deduplication, verified against the code.** `enqueue` builds `dedup_key = f"{dedup_prefix}:{recipient}"` (`backend/app/notifications/outbox.py:54`), and `dedup_key` is globally unique (`uq_notification_outbox_dedup_key`, migration `0001_initial_schema`). The prefix must therefore name the activity date only, and `enqueue` appends the recipient. Prefixes: `holiday_proposal:{activity_date}` and `holiday_config_applied:{activity_date}`, with the ISO local date. The code resolves one station (`get_station`), so the date identifies the activity day. Earlier drafts used `{activity_day_id}:{user_id}`; that duplicated the recipient and is withdrawn.
- **Rendering.** `EVENT_TEXT_HE` is a static dictionary (`outbox.py:16`), returned unchanged by `backend/app/scheduling/router.py:128`. The approved wording needs `{date}` filled from the payload's `date`, which other events already carry (`backend/app/notifications/worker.py:99`). Required: one small function `event_text(event_type, payload)` used by the in-app list and by the push text. No table, no migration. The date is an activity date, not personal data.
- Delivery: the existing outbox worker, push where a subscription exists, and the in-app list. Nothing else.

### 32.6 Rebase: what was done

- Recovery reference: `refs/recovery/volunteer-home-calendar-pre-rebase` → `24c1030`, created before the rebase. It is a reference, not a branch.
- The uncommitted revision 5 design document was stashed before the rebase, restored afterwards, and verified byte-identical to a scratchpad backup.
- Rebased onto `origin/develop` `266e8fb`. No conflicts.
- Commits, old → new: `6fdd20a` → `29ffd80` (scheduling defect fix); `ace2264` → `7a63e24` (calendar API); `e5a8b2f` → `03e7d39` (calendar home behind the flag); `24c1030` → `a6fe509` (design revision 4).
- Incoming develop changes (`e798596..266e8fb`, 8 commits): Google sign-in drafts and migration `0004_sso_draft_lifecycle` (drops `sso_signups.used_at`, adds a unique `(provider, subject)`), the authentication manual checklist, the previous-release compatibility test, the E2E invitation clock fix, and removal of Remember Me from the release documentation. Nineteen files changed; none overlaps with a file this branch changes.
- Upstream tracking: the branch was created tracking `origin/develop`. Before any push, set the upstream explicitly (`git push -u origin feature/volunteer-home-calendar`) or unset it. Not changed in this revision.
- No remote feature branch exists. Nothing was pushed.

### 32.7 Verification after the rebase

| Check | Result |
|---|---|
| Backend suite (pytest, isolated `mda_calendar_test`, Python 3.12 virtualenv from `backend/requirements.txt`) | 365 passed, 1 skipped (previous-release test) |
| Previous-release compatibility test (`origin/main` as the previous release, temporary worktree removed afterwards) | 1 passed |
| Frontend unit tests (`npm test`) | 29 passed |
| Typecheck (`tsc -b --noEmit`) | passed, no errors |
| Production build (`tsc -b && vite build`) | passed |
| Alembic heads | single head `0004` |
| Alembic check (model and database drift) | no new upgrade operations |
| Migrations added by this branch | none |
| Playwright E2E, browser, device | not run |

Warning recorded: Pydantic reports that `register` shadows an attribute in `LinksOut` and `UpcomingLinksOut` (`backend/app/calendar/schemas.py:49, 80`). Fix in phase 2 (§32.8).

### 32.8 Remaining phases (replaces §31.15)

1. Relevance and `links.manage`: managed-weekday clause, board policy, tests (§31.6, §32.4).
2. API contract cleanup (§32.9), including the Pydantic warning; tests.
3. Accessibility fixes, approved copy, legend `ממתין לפרסום`, the shortcut in the sheet, and the split of `HomeCalendar.tsx`.
4. Refresh logic as pure functions with `node --test` (§31.14).
5. Operational flexibility (§32.3, C1 and C2, template fallback, shift additions). Requires approval before it starts.
6. H1 holiday classification and proposal, using the approved rules. No table, no migration.
7. H2 manual route `POST /api/manage/days` before registration opens; advisory lock and unique constraint; race tests with `ensure_open_dates`.
8. H3 reminder pass, fallback notification and `event_text` renderer; deduplication tests per date and recipient.
9. H4 read-only manager card.
10. Integration: all suites re-run on the rebased branch after each phase; the previous-release test included.
11. Measurement at 30, 60, 120 and 240 users (§31.7).
12. Playwright end-to-end journeys (§31.14).
13. Browser, mobile, RTL, keyboard and accessibility checks with screenshots.
14. Physical-device push and service-worker checks.
15. Release gate. The feature flag stays off until release is approved.

Phases 1–4 do not depend on 5–9. Phase 5 precedes 6 and 7, because the manual route and the kind rules must agree. The scheduling agent is independent of every phase (§32.10).

### 32.9 API contracts (changed or new)

| Route | Change |
|---|---|
| `PATCH /api/days/{id}/kind` | No `409 day_in_use` and no registration-open refusal for authorized managers. Response unchanged. Registrations, assignments and shifts preserved. |
| `POST /api/manage/days/{id}/shifts` | `shift_not_allowed` removed for authorized managers. `shift_exists` kept. |
| `POST /api/manage/days` (new, H2) | Creates an exceptional date. Refused with `409 registration_open` once registration has opened. |
| `GET /api/manage/holiday-proposals` (new, H1) | Read-only (§18A.6). |
| `GET /api/me/calendar`, `GET /api/me/shifts` | `links.manage` follows the board policy (§32.4). Unused fields removed (§31.10). |
| Notification `text` | Rendered with `{date}` from the payload (§32.5). |

No new table, no migration, no acknowledgement endpoint.

### 32.10 Scheduling-agent review (read-only)

Reviewed: branch `feature/agent-ai-proposals` at `f735df6`, read with `git grep`. Its worktree (`/Users/adikoren/Projects/mda/youth-platform`) was not modified. The agent code is not on `develop`.

- **Contradiction C5:** `backend/app/agent/fill.py` `relevant_kinds` returns `["morning", "evening"]` on Saturdays, so reinforcement is not treated as a blocker there. Decision 3 lets managers add reinforcement on any date. Simplest compatible solution: `relevant_kinds` always includes `reinforcement`; no other change. To be made in the agent branch by its owner.
- **Scope limit (not a contradiction):** the agent chooses target shifts by weekday, not by day kind (`target_kinds`). On a holiday weekday it proposes evening only, and a manager-opened morning is not filled by the agent. This matches the approved rule that holiday mornings stay manager-opened. Document it; no change in this release.
- `backend/app/agent/validate.py` has no day-kind rule. Its shift-kind checks (boarding limited to evening and reinforcement) are unaffected.
- The calendar does not depend on the agent (§31.1, module boundaries).

### 32.11 Blockers requiring your decision

1. ~~**Youth Managers' shortcut (C4).**~~ Closed by D-107 (docs/PERMISSIONS.md).
2. **Kind-change semantics (C1, C2).** Confirm that a kind change never deletes or rebuilds shifts, that existing shifts remain when the kind changes, and that the kind affects only shifts created later and new dates.
3. **Agent reinforcement scope (C5).** Confirm the one-line change in the agent branch, to be made by the agent's owner, or defer it to the agent's own release.
4. **Upstream tracking.** Confirm whether to set the upstream explicitly before any push, or unset it now.
5. **Load environment (non-blocking).** Confirm the measurement environment in §31.7.

Resolved since revision 5: rebase or merge (rebase approved and done); reminder and fallback wording (approved in §32.5); shift-type additions after opening (allowed, decision 3); UI test library (none added; Playwright and `node --test`, decision 6).

### 32.12 Requirements preserved and test mapping

Nothing was removed silently.

- Kind-guard tests (§31.4, §27) are replaced by: a kind change after opening keeps registrations, assignments and shifts; reinforcement can be added on Friday, Saturday, holiday and holiday eve; `shift_exists` still refuses duplicates; the template fallback; the audit record.
- Fallback and reminder tests (§18A.8, §31.3) become: one notice per date and recipient; recipient change; deduplication across worker restarts; rendered date text.
- Shortcut tests (§31.6) become: shown for admins and managed weekdays; true for Youth Managers on every date (D-107); absent for volunteers and for managers outside their weekday.
- Every gate in §31.14 remains.

## Appendix A — File-level impact matrix

| File or module | Change | Phase | Risk |
|---|---|---|---|
| `backend/app/scheduling/service.py` | `_snapshot` filter (line 471) | P1 done (`6fdd20a`) | low (one line) |
| `backend/tests/test_republication_after_self_cancel.py` | regression tests | P1 done | low |
| `backend/app/calendar/*` (new, 4 files) | read model, endpoints, schemas | P2 | low |
| `backend/app/main.py` | one `include_router` line per new router (calendar; days manage router in H2) | P2, H2 | low (merge) |
| `backend/tests/test_calendar_personal.py` (new) | calendar tests | P2 | low |
| `backend/app/access/policies.py` | boolean wrapper for `require_manage_day` | P2 | low |
| `backend/app/days/holidays.py` (new) | library identification, approved scope | H1 | medium |
| `backend/app/days/service.py` | `default_kind` extension | H1 | medium (C1) |
| `backend/app/days/auto_open.py` | none expected (uses `default_kind`) | H1 | low |
| `backend/app/days/router.py` (new) | `POST /api/manage/days` | H2 | medium |
| `backend/requirements.txt` | pinned `holidays` | H1 | low |
| `frontend/src/pages/admin/Admin.tsx` | copy at lines 169, 203 | H3 | low |
| `frontend/src/pages/Volunteer.tsx` | home section only | P4 | medium (layout) |
| `frontend/src/pages/home/*` (new) | calendar, list, sheet, refresh hook | P4–P7 | low |
| `frontend/src/calendarState.ts`, `calendarDates.ts` (new) | pure logic | P3 | low |
| `frontend/tests/*` (new) | unit tests | P3 | low |
| `frontend/public/sw.js` | refresh message on push | P7 | medium |
| `frontend/src/styles.css` | calendar tokens | P5 | low |
| `frontend/e2e/personal-calendar.spec.ts` (new) | journeys | P8 | low |
| `docs/DECISIONS.md` | new entries at merge, next free numbers | P8 | low |
| `backend/app/calendar/*` (implemented, `ace2264`) | read model, endpoints, schemas | P2 done | low |
| `backend/tests/test_calendar_personal.py` (implemented) | calendar tests | P2 done | low |
| `backend/app/calendar/service.py` `relevant_days` | managed-weekday clause (§31.6) | §31 phase 1 | low |
| `backend/app/calendar/service.py`, `schemas.py` | remove unused fields (§31.10) | §31 phase 2 | low |
| `frontend/src/pages/home/HomeCalendar.tsx` (implemented) | split into `calendar/`, `list/`, `Icon.tsx` (§31.9) | §31 phase 3 | low |
| `frontend/src/pages/home/useHomeData.ts` (implemented) | pure scheduling and sequence functions (§31.15 phase 4) | §31 phase 4 | low |
| `frontend/src/calendarState.ts` (implemented) | copy changes (§31.5), palette contrast test | §31 phase 3 | low |
| `frontend/public/sw.js` (implemented) | none further; device check | §31 phase 13 | medium |
| `backend/app/days/holidays.py` (new) | holiday scope, eve rule, operational proposal (§18A) | §31 phase 5 | medium |
| `backend/app/days/service.py` | `opens_by_default` eve exception; `change_kind` (no deletion, no refusal); `template_for` fallback | §32.8 phases 5–7 | high |
| `backend/app/scheduling/service.py` | `add_shift_type`: kind check removed for authorized managers (§32.3, C2) | §32.8 phase 5 | medium |
| `backend/app/days/auto_open.py` | fallback creation from proposal; fallback notice enqueue (§31.3) | §31 phases 5, 7 | medium |
| `backend/app/days/router.py` (new) | `POST /api/manage/days`; `GET /api/manage/holiday-proposals` | §31 phases 6, 8 | medium |
| `backend/app/notifications/worker.py` | reminder pass with per-pass recipients (§18A.8, §31.3) | §31 phase 7 | medium |
| `backend/app/notifications/outbox.py` | new `EVENT_TEXT_HE` entries (copy approval, §31.5) | §31 phase 7 | low |
| `backend/requirements.txt` | pinned `holidays` | §31 phase 5 | low |
| `frontend/src/pages/admin/Admin.tsx` | copy at lines 169 and 203 | §31 phase 8 | low |
| `backend/migrations/*` | **none** | — | — |

---

## Appendix B — Verification evidence

```text
git rev-parse --short origin/develop                       → 7f50117 (six commits past e798596)
git grep _snapshot (develop)                               → only service.py:460, 617, 661, 662
git show feature/agent-ai-proposals:…/service.py (_snapshot)  → identical body to develop
git grep _snapshot feature/agent-ai-proposals              → called only from _publication_notifications (service.py:724–725)
createdb mda_calendar_test                                 → dedicated test database created
pytest test_republication_after_self_cancel.py (before fix) → 1 failed (unassigned for cancelled volunteer), 1 passed (409 nothing_to_publish)
pytest test_republication_after_self_cancel.py (after fix)  → 4 passed
pytest backend suite (after fix, mda_calendar_test)        → no failures
git commit 6fdd20a                                         → service.py (1 line) and regression test file
holidays 0.110 (scratch environment only)                  → public: 9 entries in 2026; optional: 15 entries in 2026
```

Commit and branch facts: feature branch `feature/volunteer-home-calendar`, one commit ahead of `e798596`. Nothing pushed or merged.
