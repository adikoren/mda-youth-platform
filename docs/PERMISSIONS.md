# Permissions — authoritative matrix and audit

Status: **decided (D-107, 2026-12-06, clarified the same day). Confirmations (a)–(e) approved 2026-12-31. Authorization code is NOT changed yet; implementation of §6 waits for an explicit go-ahead.**

> Update 2026-12-31 (D-106): private summaries are removed from the product and their stored data is to be deleted. Every row, rule and test about private summaries in this file is superseded and falls away when D-106 is implemented. Until then they describe the current code.
>
> 2027-01-02: D-106 is now in `main`; the private-summary rows below are history.

This file is the single active definition of application permissions. Where an older document says something different about a role, that older text is superseded by this file and by `docs/DECISIONS.md` D-107, and the older text carries a pointer here.

Principles (D-107):
- Youth Managers (אחראי נוער) have the same application-level access and management permissions as Admins, and remain a distinct role for organisational purposes.
- **Exception 1 — private summaries.** Youth Managers have no access to private summaries, in any form (§2, §4).
- **Exception 2 — volunteer-account approval.** Defined in §2 (it is a new explicit rule for all roles, not a restriction on Youth Managers).
- No other role gains permissions. Authentication, sessions, CSRF, audit logging, data-integrity rules, infrastructure, deployment credentials, database credentials and secrets are outside this decision.

---

## 1. Roles

| Role | Stored as | Scope |
|---|---|---|
| Volunteer (trainee, youth volunteer, mentor, guest) | volunteer level, home day, invitations, assignments | own data; schedules by the rules in §2 |
| Day Manager (אחראי יום) | `manager_day_scopes` (permanent) or `temporary_day_manager_appointments` (valid interval) | managed weekdays, including Saturday for the Saturday manager |
| Youth Manager (אחראי נוער) | `authority_roles`, role `youth_manager` | all dates and all management functions (D-107), **except private summaries** |
| Admin (אדמין) | `authority_roles`, role `admin` | all dates and all functions, including the admin interface; private summaries as today (audited) |

A person may hold several roles (D-06, D-53). Youth Manager and Admin remain separate role values.

## 2. Revised matrix

`Y` = allowed. `—` = not allowed. `Vol` = volunteer rules. `DM` = Day Manager for the managed weekday(s). `YM` = Youth Manager. `Adm` = Admin. Letters in brackets refer to confirmations in §5.

| Capability | Volunteer | Day Manager | Youth Manager | Admin | Source |
|---|---|---|---|---|---|
| Own registration and cancellation | Vol (D-76) | Vol | **(b)** Vol recommended; today as Adm | Override for any date (today) | D-76, D-58, `policies.can_register_for_day` |
| Published schedule, any date | Home day, Saturday, own assignments | DM weekdays | **Y, all dates** | Y | `policies.can_view_published_schedule` |
| Draft schedule: read, edit, publish | — | DM weekdays | **Y, all dates** | Y | D-15, D-18, D-107 |
| Board: assign, move, unassign, boarding order | — | DM weekdays | **Y** | Y | `policies.require_manage_day` |
| Registration list, open or close a morning, manager-added participants | — | DM weekdays | **Y** | Y | `queries.managed_days`, D-46 |
| Date create, timing, kind change, shift types | — | DM weekdays | **Y** | Y | `admin/router.py`, calendar design §32.2–§32.3 |
| Registration templates: read | — | DM weekday | **Y** | Y | `admin/router.py:184` |
| Registration templates: edit | — | DM weekday | **Y** | Y | `admin/router.py:193–196` |
| **Volunteer-account approval: pending applicants** | — | **Applicants whose requested weekday they manage** | **Y, all applicants** | **Y, all applicants** | §2a below |
| **Volunteer-account approval: approve** | — | **Requested weekday they manage** | **Y, any weekday** | **Y, any weekday** | §2a below |
| Volunteer level and home-day changes | — | DM within scope | **Y** | Y | `policies.can_change_level` |
| Permanent Day Manager appointments | — | — | **Y** | Y | `policies.can_appoint_day_managers` (unchanged) |
| Temporary Day Manager appointments | — | — | **Y** | Y | D-73 (unchanged) |
| Trainee progress list (all trainees, weekday filter) | — | Home-day trainees | **Y** | Y | D-39, `mentoring/service.py` `manager_trainees` |
| Journal content: rides, assessments, shift-level mentoring summaries (professional feedback) | Own; mentors in window | Home-day trainees | **Y (c)** | Y | D-32–D-37, `access/journal.py` |
| Edit a trainee's case description; correct records | Own description | Home-day corrections | **Y (c)** as Admin | Y | D-81(6), `JournalAccess.can_edit_description` |
| Reopen mentor access; progress corrections | — | Home-day manager | **Y (c)** | Y | D-35, `JournalAccess.can_manage` |
| **Private summaries** (`personal_notes`, the trainee's personal summaries): read, edit, export | Author only | Shared summaries of home-day trainees (read only) | **— (exception 1, D-107)** | Read and edit as today, audited | D-40, `mentoring/service.py` `notes_for_reader`, `update_note` |
| Phone and contact details on published schedules and profiles | — | Managed dates | **Y (d)** | Y | D-13, `scheduling/router.py:61`, `policies.can_view_profile` |
| Admin interface: users, approvals, generate dates, outbox, audit | — (404) | — (404) | **Y** | Y | D-12, `admin/router.py` `require_admin` |
| Grant or revoke the admin role | — | — | **— (a) recommended** | Y | `admin/router.py:301–302`, D-12 |
| Grant or revoke the youth-manager role | — | — | **Y** | Y | `admin/router.py:303–304` |
| Scheduling proposals (agent) | — | Date's managers | **Y**, excluding private summaries (agent branch to change) | Y | agent D-99 on `feature/agent-ai-proposals` |
| Calendar shortcut `לניהול הסידור` | — | Managed dates | **Y, all dates** | Y | calendar design §32.4 |
| Calendar all-dates scope | — | — | **Y** | Y | calendar design §8 |
| Holiday fallback and reminder recipients | — | Responsible managers | **(e)** | Admins (today, fallback) | `notifications/outbox.py:101`, calendar §32.5 |
| Infrastructure, deployment, database and secrets | — | — | none (unchanged, not application permissions) | operator only | DEPLOYMENT.md |

### 2a. Volunteer-account approval (approved, D-107 exception 2)

Approval means: accepting a pending volunteer account, setting its volunteer level and home day, and activating it. Rules:

| Actor | Sees pending applicants | Approves |
|---|---|---|
| Admin | All pending volunteer accounts | All volunteer accounts |
| Youth Manager | All pending volunteer accounts, regardless of weekday | All volunteer accounts, regardless of weekday |
| Day Manager (permanent or valid temporary appointment) | Applicants whose requested weekday is one they manage right now | Only those applicants |
| Regular volunteer | Nothing (404) | Nothing |

- A pending person sees only their own profile and onboarding (D-11). A requested weekday is a preference: it becomes the home day only through approval (2026-10-17 decision, `accounts/signups.py`).
- Approval never grants a role. The level and home day chosen at approval are the only grants.
- Approval is audited (`signup_approve`, with actor, level and home day).

**What already exists (verified in code, 2026-12-06):**
- Day Manager approval is implemented and tested: `backend/app/accounts/signups.py` (`GET /api/manage/signups`, `POST /api/manage/signups/{id}/approve`), scoped by `policies.can_approve_for_weekday` (admin or managed weekday, temporary appointments included). Tests: `backend/tests/test_signup_approval_scope.py` (`test_day_manager_sees_and_approves_applicants_for_the_managed_day`, `test_cross_day_approval_is_refused_and_the_applicant_stays_pending`, `test_requested_weekday_grants_no_access_before_approval`, `test_temporary_manager_approves_only_inside_the_appointment_interval`).
- Admin approval is implemented: `POST /api/admin/users/{id}/approve` (`require_admin` and `can_approve_signups`, which is admin only), and the pending list `GET /api/admin/users?status=pending` in the admin area (`frontend/src/pages/admin/Admin.tsx`). The admin route also accepts a home-day override, which only Admin may use.
- Approval screen: `frontend/src/pages/manage/Manage.tsx` `SignupApprovals` at `/manage/signups` (guard `need="manager"`), linked from the day-manager hub ("אישור משתמשים").
- Youth Manager approval does not exist: `can_approve_signups` is admin only (D-14), the scoped list returns nothing for them, and the Youth Manager hub has no link to the approval screen (`Manage.tsx` `YouthManagementHub`).

**What the rule changes:** Youth Managers gain the approval list and approve action for all applicants (the scoped list already exists, so it is extended, not rebuilt). `can_approve_signups` and `can_approve_for_weekday` become one policy, `can_approve_signup(actor, requested_weekday)`, used by both routes. The Admin route's home-day override stays Admin only. Regular volunteers keep no approval permission.

## 3. Discrepancies found (before implementation)

Locations refer to `origin/develop` at `266e8fb`, the base of this branch.

### 3.1 Backend (`backend/app`)

| ID | Location | Today | Required by D-107 |
|---|---|---|---|
| B1 | `access/policies.py:29–31` `can_approve_signups` | Admin only (D-14) | Replaced by `can_approve_signup` (§2a) |
| B2 | `access/policies.py:34–39` `can_approve_for_weekday` | Admin or managed weekday | Youth Managers approve any weekday (§2a) |
| B3 | `access/policies.py:47` `can_change_level` | Admin only, outside own weekday | YM as Admin |
| B4 | `access/policies.py:58` `manages_day` | Admin or managed weekday | YM as Admin (drives board, drafts, timing, calendar `links.manage`) |
| B5 | `access/policies.py:63` `require_manage_day` | YM gets 403/404 on the board | YM allowed |
| B6 | `access/policies.py:153` `can_see_open_registration` | Admin sees every date | YM as Admin |
| B7 | `access/policies.py:166` `can_register_for_day` | Admin may answer for any date | YM as Admin, **approved (b)** |
| B8 | `access/queries.py:45` `managed_days` | Admin only, unfiltered | YM as Admin |
| B9 | `access/queries.py:63` `registerable_days` | Admin listing override | YM as Admin, **approved (b)** |
| B10 | `access/journal.py:106–132` `JournalAccess.is_admin` | Drives content, description edit, assessment, reopen, corrections | YM as Admin for journal content, **approved (c)**; must NOT extend to private summaries |
| B11 | `access/journal.py:142–144` `journal_access` | `is_admin=actor.is_admin` | Split: a full-access flag for the journal, a separate private-summary rule |
| B12 | `mentoring/service.py:165, 174` | Admin may write any ride/description | YM as Admin, **approved (c)** |
| B13 | `mentoring/service.py:596` `update_note` | Admin edits any private note | **Stays Admin only (exception 1)**; not extended |
| B14 | `mentoring/service.py:620` `notes_for_reader` | Admin reads all private notes, audited | **Stays Admin only (exception 1)**; not extended |
| B15 | `mentoring/service.py:475` and `:658` | Admin read audit; progress list journal flag | Audit as Admin for journal; private summaries never |
| B16 | `scheduling/router.py:61` `include_phone` | Admin or manager of that date | YM as Admin, **approved (d)** |
| B17 | `admin/router.py:34–36` `require_admin` | Admin only: users, approvals, user patch, day generate, outbox, audit | YM allowed |
| B18 | `admin/router.py:301–302` admin-role grant and revoke | Admin only | **Stays admin only, approved (a)** |
| B19 | `admin/router.py:193–196` `put_template` | Admin or managed weekday | YM as Admin |
| B20 | `accounts/signups.py:35–37` `_scope_days` | Admin: all; YM: managed weekdays (none), so YM sees no applicants | YM sees all applicants (§2a) |
| B21 | `accounts/signups.py:56–62` `approve_signup` | Scoped by `can_approve_for_weekday` | Keeps working; YM passes the policy (§2a) |
| B22 | `admin/router.py:256–261` `approve` (admin route) | `require_admin` and `can_approve_signups` | Uses `can_approve_signup`; home-day override stays Admin only |
| B23 | `accounts/service.py:67`, `notifications/outbox.py:101` | Admin recipients for holiday fallback | **(e)** |
| B24 | `accounts/router.py:65–66` `/api/me` flags | `is_admin`, `is_youth_manager` only | Add one server-computed full-access flag and an approval flag (§6, P1) |
| B25 | `calendar/service.py:261` (feature branch) | `scope` is `all_dates` only for Admin | YM as Admin |
| B26 | `mentoring/router.py:201–204` `GET /journal/trainees/{id}/notes`, `/notes` routes | Admin, home-day manager (shared only), author | **No change for YM**; add explicit tests that YM gets 404 |

Reviewed, no change: `policies.can_view_day_volunteers`, `can_read_day_registrations`, `can_view_published_schedule`, `can_view_profile`, `can_search_users`, `can_appoint_day_managers`, `temporary_router`, `admin/router.py:116` and `:186` (both roles already allowed).

### 3.2 Frontend (`frontend/src`)

| ID | Location | Today | Required |
|---|---|---|---|
| F1 | `main.tsx:42` `Guard need="admin"` | `/admin`, `/admin/calendar`, `/admin/outbox`, `/admin/audit` refuse YM | Full-access guard; admin-role controls hidden from YM under (a) |
| F2 | `main.tsx:41` `Guard need="manager"` with `isManager` | `/manage/:dayId` (board) refuses YM | Full-access guard |
| F3 | `auth.tsx:93–94` `isManager` | admin or managed weekdays; used by `ui.tsx:127`, `Manage.tsx`, `ScheduleDays.tsx` | One helper `hasFullAccess(me)`; `isManager` kept for weekday-scoped views |
| F4 | `ui.tsx:128` nav item `אדמין` | Admin only | Shown to full-access users (admin area) |
| F5 | `Journal.tsx:769` link to `/manage/trainees` | Admin only | Full-access |
| F6 | `Journal.tsx:274–275` `can_assess`, `can_edit_description` | from `access.is_admin` | Server flags, not role names |
| F7 | `admin/Admin.tsx:122–125` role toggles | Admin and YM checkboxes | Admin-role toggle admin only, approved (a) |
| F8 | `main.tsx:43`, `Youth.tsx:22`, `Manage.tsx:82, 177, 200`, `ScheduleDays.tsx:72` | already allow YM | Move to the shared helper so the rule is written once |
| F9 | `main.tsx:75` `Guard need="manager"` on `/manage/signups` | refuses YM | Allow approvers (§2a) |
| F10 | `Manage.tsx` `YouthManagementHub` (line 86 onward) | no link to "אישור משתמשים" | Add the link for Youth Managers (navigation gap) |
| F11 | `admin/Admin.tsx:39–47` pending list | admin area only | Visible to YM through F1 |
| F12 | `Journal.tsx:716` loads `/api/journal/trainees/{id}/notes` for every journal view | server returns 404 for YM | Show the notes panel only when the server flag `can_read_private_summaries` is true |

### 3.3 Tests (encode today's restrictions; must be changed with the code)

| ID | Test | What it asserts today | Change under D-107 |
|---|---|---|---|
| T1 | `backend/tests/test_admin_authorization.py:177–182` | YM gets 404 on `/api/admin/users`, 403 on template edit, 404 on approve | Flip to allowed; admin-role grant stays refused for YM |
| T2 | `backend/tests/test_journal.py:118` `test_youth_manager_and_guest_day_manager_see_progress_only` | YM sees progress only; guest DM unchanged | YM reads journal content; guest DM unchanged |
| T3 | `backend/tests/test_registration.py:95` `test_registration_list_visible_to_youth_manager_and_scope_only` | YM sees one weekday only | All dates |
| T4 | `backend/tests/test_scheduling.py:310` `test_youth_manager_reads_published_only_and_cannot_edit` | YM refused board, draft, assign | Allowed |
| T5 | `backend/tests/test_signup_approval_scope.py:96` `test_admin_keeps_full_access_and_youth_manager_keeps_no_approval_right` | YM may not approve | YM approves any weekday; Day Manager scope tests unchanged |
| T6 | `backend/tests/test_registration_requests.py:117–122` | comment names youth manager; assertion uses a volunteer | Comment corrected only |
| T7 | `frontend/e2e/requirements.spec.ts:121–130` "a youth manager sees trainee progress but not the case content" | YM cannot open the journal | YM opens journal content; private notes panel absent |
| — | `test_youth_day_volunteers.py`, `test_trainee_day_scope.py`, `test_temporary_day_managers.py`, `test_accounts.py:96` | already consistent | none |

**New tests (planned):** see §6 P4 and `docs/TEST_STRATEGY.md` §8.

### 3.4 Documents (active specs)

| ID | Document | Conflicting text | Action in this update |
|---|---|---|---|
| X1 | `docs/DECISIONS.md` D-12, D-13, D-14, D-53, D-76, D-81 item 7 | Youth limited or approval admin-only | Marked superseded by D-107 |
| X2 | `PRODUCT_REQUIREMENTS.md` lines 21, 63, 134, 199, 252, 263 | "limited oversight", progress only | Updated to D-107 |
| X3 | `DESIGN_REVIEW.md` lines 104, 114, 127–141, 267 | Youth column read-only | Superseded markers (historical design review) |
| X4 | `CLAUDE_START.md` line 14 | Youth reads published only | Superseded marker |
| X5 | `DATA_MODEL.md` line 66 | Youth receives progress summary only | Superseded marker |
| X6 | `OPEN_QUESTIONS.md` lines 25, 63, 74, 87, 99 | Youth oversight; approval; phone rule | Resolved or superseded by D-107 |
| X7 | `docs/TEST_STRATEGY.md` §8 | Test list | Updated (§3.3) |
| X8 | `docs/design/volunteer-home-calendar.md` §0b, §31.6, §32.2, §32.4, §32.11, §32.12, A2 | Youth shortcut excluded | Updated |
| X9 | `docs/archive/DESIGN_REVIEW_2026-10-05_phase0.md` | `youth_oversight` (archived) | Banner: historical, superseded |
| X10 | `DEVELOPMENT_PLAN.md` acceptance line "youth cannot assess" | Could be read as covering Youth Managers | Clarified: youth volunteers |
| X11 | `README.md`, `frontend/public/privacy.html` | No permission definitions or role statements | Reviewed, no change. Privacy text reviewed as part of P6 |

Pre-existing (not caused by D-107): `PRODUCT_REQUIREMENTS.md` §6 says private summaries are "trainee only", while `CLAUDE_START.md` item 10 and `DESIGN_REVIEW.md` say Admins may read them, and the code gives Admins access. Exception 1 keeps Admin access as it is and removes Youth Managers from it. The conflict between the trainee-only wording and Admin access remains open. P6 was skipped at the owner's request on 2026-12-31, so this plan does not resolve it.

### 3.5 Other active branches (read only, not modified)

| ID | Branch | Finding | Conflict |
|---|---|---|---|
| G1 | `feature/agent-ai-proposals` (`f735df6`) | `backend/app/agent/candidates.py:40` `require_agent_access` refuses YM with 403; agent D-99 and `docs/SCHEDULING_AGENT_PLAN.md:42` exclude YM. The agent uses notes only as excluded: `fill.py:513` "Never sensitive notes or mentor feedback" | **Direct conflict with D-107 for agent access.** Agent must keep private summaries excluded for YM. Owner of the agent branch must change it. Its uncommitted work in `/Users/adikoren/Projects/mda/youth-platform` was not touched. |
| G2 | `feature/agent-ai-proposals` | `policies.can_view_profile` change (D-98) | Compatible |
| G3 | `feature/password-reset-*`, `feature/production-backups`, `chore/merge-main-into-develop` | Edit `DECISIONS.md`, `README.md`, `OPEN_QUESTIONS.md`, `CLAUDE.md` | Textual conflicts likely with the D-107 entry. No access-code conflict. |
| G4 | `feature/google-signup`, `feature/remember-me`, `feature/auto-open-dates`, `preview/auth-integration`, `fix/e2e-invitation-window-clock` | No access or permission change | None |
| G5 | `feature/volunteer-home-calendar` (this branch) | Calendar uses admin-only scope and `links.manage` as board policy | Changes in implementation phases (§6) |

Decision number: D-107 is the first free number on `develop`. The agent branch uses D-88–D-102, so there is no ID collision. Both branches append to the end of `DECISIONS.md`, so a textual conflict is certain at merge time.

## 4. Security implications

1. **Private summaries are excluded by policy, not by the frontend (exception 1).** Private-summary functions (`notes_for_reader`, `update_note`, `create_note`, the `/notes` routes, `GET /journal/trainees/{id}/notes`) keep their explicit author, Admin and home-day-manager rules. They must not call `has_full_access`. Youth Managers receive 404 on every route that exposes a private summary or its existence.
2. **No indirect access (exception 1).** Private summaries must not appear in: API responses for journal, progress or profile; counts; search results; volunteer profiles; dashboards; the calendar; notifications; exports; or AI-generated text (the agent). Current code: `PersonalNote` is referenced only in `mentoring/` (routes and service); no export endpoint exists; progress counts do not read notes. Keep it so, and test it.
3. **Mentoring feedback and shift journals are not private summaries.** They are professional feedback (`mentoring_summaries`, rides, assessments). Youth Managers may read them as Admins do (confirmation (c)), with the same audit as Admin access.
4. **Journal content (B10–B12, B15).** Youth Managers would read all rides and assessments, edit case descriptions, reopen mentor access and make progress corrections. Today they see progress counts only. Approved (c).
5. **Contact details (B16).** Phone numbers on published schedules and profiles would reach Youth Managers, as they reach Admins now. Approved (d).
6. **Admin role (B18).** Without a restriction, a Youth Manager could demote an Admin. `ensure_admin_remains` protects only the last admin. Recommended: admin-role grant and revoke stay admin only (a).
7. **Self-service override (B7, B9).** Admins may answer availability for any date without a home day. Equal rights would extend this to Youth Managers. Recommended: own registration follows volunteer rules for everyone (b).
8. **Approval (§2a).** Youth Managers can approve any applicant and so choose any level and home day. Approval already requires a requested weekday and never grants a role. Audited. Day Managers keep the existing weekday scope.
9. **Audit (B13–B17).** Overrides stay audited with the actor. Recommended: add `role=youth_manager` to audit metadata for overrides. No audit row may be deleted or hidden.
10. **Integrity.** Scheduling invariants, `lock_day`, `FOR UPDATE` locks, database constraints and the advisory lock stay. No override bypasses them. Youth Managers gain no database or infrastructure access.
11. **Frontend is not an authority.** Server policies decide. Guards and the notes panel only hide what the server would refuse.
12. **Agent (G1).** The agent may run for Youth Managers on any date, but must never use private summaries for them.
13. **Fallback notifications (B23).** Today Admins receive holiday fallback notices when no Day Manager is responsible. Equal rights do not by themselves mean equal notifications: decision (e).

## 5. Confirmations — approved 2026-12-31

- **(a)** Approved: grant and revoke of the admin role stays admin only. Youth Managers keep the youth-manager role control.
- **(b)** Approved: Youth Managers' own registrations follow volunteer rules, not the admin override.
- **(c)** Approved: Youth Managers read and edit journal content, mentoring feedback and progress corrections, as Admins do, with audit. Private summaries are excluded by exception 1 and are not part of (c).
- **(d)** Approved: Youth Managers see phone numbers on published schedules and profiles, as Admins do.
- **(e)** Approved: Youth Managers do not receive holiday fallback notices. Recipients stay the responsible Day Managers and, when none, Admins.

Recorded in D-107 on 2026-12-31. These confirmations do not start implementation: phases P1–P7 in §6 wait for an explicit go-ahead.

Resolved earlier (2026-12-06): private summaries are excluded from Youth Managers (exception 1); volunteer-account approval rules (exception 2, §2a).

## 6. Implementation plan (awaiting explicit go-ahead; no code changed)

**Integration strategy.** Ship D-107 as its own small change on `develop`, before the calendar release, so the calendar consumes the final policy. The calendar branch rebases after it. The agent branch adds the Youth Manager clause to `require_agent_access` and keeps private summaries excluded when its owner rebases.

| Phase | Work | Tests |
|---|---|---|
| P0 | Done: (a)–(e) approved 2026-12-31 (§5) | none |
| P1 | Central helpers in `access/policies.py`: `has_full_access(actor)` (Admin or Youth Manager), `is_admin_role(actor)`, `can_approve_signup(actor, requested_weekday)` (replaces `can_approve_signups` and `can_approve_for_weekday`), and separate private-summary functions `can_read_private_summary`, `can_edit_private_summary`, which use explicit author, Admin and home-day rules and never `has_full_access`. Expose `full_access`, `can_approve_signups` and `can_read_private_summaries` in `/api/me` and journal responses (B24). One frontend helper set (F3, F8). | unit tests for each helper, including "YM never passes the private-summary helpers" |
| P2 | Replace each Admin-only check in B1–B12, B16–B17, B19 and B22 with the helper. Keep B18 admin-only under (a). Keep B13–B14 and B26 on the private-summary rules. | API tests per row |
| P3 | Route guards and navigation (F1, F2, F4–F7, F9, F10, F11). Notes panel gated on the server flag (F12). Admin-role checkbox hidden from YM under (a). | Playwright: YM reaches the board, approval screen and admin area; YM sees no notes panel and cannot grant admin |
| P4 | Update the tests in §3.3 and add: YM approves any weekday; DM approval scope unchanged; regular volunteer has no approval; YM 404 on every private-summary route and on any response containing private-summary text or counts; no export route for private summaries; agent excludes private summaries for YM. | backend suite, frontend unit tests, Playwright |
| P5 | Audit metadata `role=youth_manager` on overrides (§4.9). | audit tests |
| P6 | Skipped at the owner's request (2026-12-31). The privacy text and the trainee-only wording in `PRODUCT_REQUIREMENTS.md` §6 are not updated under this plan. | none |
| P7 | Agent branch: owner applies G1 when rebasing on `develop`. Calendar: B25 and `links.manage`. | agent tests; calendar tests |

**Testing and release gates** (unchanged from `docs/TEST_STRATEGY.md`): backend suite, frontend unit tests, typecheck, build, migrations (none expected), Playwright journeys for each role, and the previous-release compatibility test.

## 7. Revision history

- 2026-12-31 (D-106): private summaries removed from the product and their data deleted, pending implementation approval. Private-summary rules in §2–§6 are superseded.

- 2026-12-06 (D-107): Youth Managers receive Admin-equivalent application permissions. Matrix, discrepancy inventory and implementation plan recorded.
- 2026-12-31: confirmations (a)–(e) approved as recommended (§5). P6 skipped at the owner's request. No code changed; implementation awaits go-ahead.
- 2026-12-06 (D-107 clarified): (1) private summaries are excluded for Youth Managers in all forms and enforced in the backend; (2) volunteer-account approval: Admins all, Youth Managers all, Day Managers their managed weekdays, regular volunteers none. The existing Day Manager approval (2026-10-17) is preserved.
