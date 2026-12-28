# Implementation decisions (reversible technical details)

These record how approved requirements were implemented where DESIGN_REVIEW.md leaves a technical choice open. None of them reopens an approved product decision. Items marked **[product question]** depend on an open item in DESIGN_REVIEW §9 and are a documented default until Adi decides.

Date: 2026-10-12 (milestones A, B and C; D-27 decided, D-43–D-45 added the same day).

## Data and time

- **D-01 Weekday numbering.** 0 = Sunday … 6 = Saturday everywhere (API, DB, templates). This matches PostgreSQL `EXTRACT(DOW)`, so SQL predicates and Python agree.
- **D-02 Local time.** Instants are stored as `timestamptz` in UTC. Product times are built as local wall-clock values in Asia/Jerusalem first and then converted, never "UTC + N hours". The test suite covers the DST change on 24/25 Oct 2026.
- **D-03 Guest window boundary.** Ordinary guests see the full date schedule until the **exclusive** next local midnight, computed in SQL with the PostgreSQL tz database. This means 23:59:59 is allowed and 00:00 is denied.
- **D-04 Registration templates.** There is one current row per weekday, and edits create a new row (history kept). Effective times are copied onto each activity date when it is created. Holidays use the template of their weekday, which reproduces the 5/2/1 rule and the Friday-14:00 opening exception.
- **D-05 Day kind changes.** Kind is classified manually: regular / friday / saturday / holiday / holiday_eve. Because shift structure depends on kind, kind can only change before any registration or schedule exists for that date. There is no holiday provider yet.

## Accounts and access

- **D-06 Day-manager authority = current `manager_day_scopes` rows.** There is no separate `day_manager` row in `authority_roles`, so a single source of truth avoids drift. `authority_roles` holds `admin` and `youth_manager`. Appointing requires current level *mentor*. Lowering a current day manager's level away from mentor is refused until the appointment is removed.
- **D-07 Sessions.** The cookie holds a random token and the DB stores only its SHA-256. Activity is refreshed at most every 5 minutes. Requests with header `X-MDA-Background: 1` (polling) never refresh it. Idle expiry is 30 days, the cookie max-age is 30 days, and logout revokes the server row.
- **D-08 CSRF.** Double-submit cookie `mda_csrf` plus header `X-CSRF-Token` is required on every non-GET request. In development the browser talks only to Vite, which proxies `/api`, so cookies stay first-party (no CORS).
- **D-09 Login rate limit.** In-process sliding window (8 failures / 15 min per email+IP). Valid for a single API process; it needs a shared store if the API is ever scaled out.
- **D-10 Email.** Format check only (no deliverability check), so synthetic `.test` addresses work.
- **D-11 Pending users** can log in and see only their own profile. All other endpoints return 403 `account_not_active`.
- **D-12 Admin interface concealment.** `/api/admin/*` returns 404 to non-admins. An admin cannot remove their own admin role.
- **D-13 Contact details.** People search returns name/level/home day only. Phone numbers appear on published schedules only for managers of that date and admins. Contact visibility for volunteers is still a product decision (original spec §9).
- **D-14 Approval delegation.** Approval is admin-only for now (initial rollout). `policies.can_approve_signups` is the single place to extend it per scope later.

## Scheduling

- **D-15 Versions.** Opening the manager board ensures one working draft. It is a copy of the latest publication, or baseline slots (capacity 3) the first time. Each edit is saved immediately; that is the "autosave". `edit_count > 0` means dirty.
- **D-16 Immutability.** A PostgreSQL trigger rejects INSERT/UPDATE/DELETE on `ambulance_slots`/`assignments` whose version is not `draft`. Removing someone from a draft deletes the draft row. Published rows remain as history.
- **D-17 Slot identity.** The API addresses slots by `slot_key` (stable across versions), never by row id, so a client cannot target a published row.
- **D-18 Concurrency.** Every draft mutation and publication locks the `activity_days` row (`FOR UPDATE`). This serialises cross-slot rules (same person twice in a shift, trainee reinforcement+evening). The unique constraint `uq_assignment_person_shift` is the DB safety net. Capacity is never locked, only reported.
- **D-19 Publish idempotency.** The client sends `draft_id` + `expected_edit_count`. A stale count returns 409 `stale_draft`. Re-sending for an already published draft returns `already_published: true` with no state change or messages. Publishing an untouched copy of the live schedule returns 409 `nothing_to_publish`.
- **D-20 Pools.** Ordinary evening = self availability. Reinforcement = trainees available for that date's evening, plus manager-added people. Ordinary morning = manager-added only. Special-day morning/evening = self availability. Manager-added people are also in every pool. Assigning someone not in a pool records them as manager-added, so provenance is never lost.
- **D-21 Moves.** Assigning a person who already holds a slot in that shift returns 409 `already_in_shift`. A separate *move* action replaces their slot.
- **D-22 Manual order** is stored per shift (`queue_order`). It is not versioned, so it survives cancellation and republication.
- **D-23 Withdrawal attention.** It is created when an assigned person (in the live publication) withdraws. It stays pending until a manager marks it handled, or until a publication no longer contains that assignment (auto-resolved with reason).
- **D-24 Invitations.** They expire at local midnight after the date. Answering availability confirms a personal invitation. Direct addition of a guest creates a confirmation request; confirming is optional and there is no refusal flow. Expiry never removes a published assignment.
- **D-25 Registration after the date** is refused (`day_ended`). An arrival time is accepted only for an ordinary evening.

## Notifications and worker

- **D-26 Outbox statuses.** `queued` → `accepted` (a real provider accepted it) | `failed` (after 5 attempts, exponential backoff) | `simulated` (no phone channel connected). Nothing is ever reported as *delivered*. Payloads contain ids/dates only.
- **D-27 Publication recipients — decided 2026-10-12 (DESIGN_REVIEW §10.7).** The provisional assigned-only rule is removed.
  - **When:** only inside the publish transaction. Draft edits, cancelling a slot in a draft and idle drafts never queue volunteer messages.
  - **Affected shift:** on the first publication, every shift. On a republication, a shift whose crew was added/removed/moved or whose set of active ambulances changed (a capacity-only change is not a crew change). If someone's edits cancel each other out, nothing is sent.
  - **Recipients per affected shift:** newly assigned (`assigned`), removed (`unassigned`), still assigned (`schedule_changed`) and waiting. Waiting = the board's derived list (pool − assigned in the new version; manager-added included, withdrawn availability excluded). Waiting people get `schedule_published` on the first publication, `new_ambulance` when that shift gained an ambulance, otherwise `schedule_changed_waiting`. Inactive users are skipped.
  - **Deduplication:** one message per person per publication, dedup key `publication:<version>:<user>` (unique in the DB). If a person is affected in several shifts, the type is the most personal one (assigned > unassigned > schedule_changed > new_ambulance > schedule_changed_waiting > schedule_published), and `payload.shifts` lists each shift with its change. A retried publish returns `already_published` and adds nothing; a later publication has a new version id and notifies again.
  - **Payload:** ids/dates/shift kinds only. Someone who was only removed gets `{date, shifts}` without schedule references. A notification never grants schedule access; the normal visibility rules still apply.
- **D-28 Reminders** are derived from DB state on each worker pass, so they survive restarts. (The closing-soon reminder and its `MDA_CLOSING_SOON_HOURS` setting were removed by decision §10.6.)
  - registration opened, for openings in the last 2 days, to eligible volunteers;
  - publication target, to the day's managers, never publishing;
  - dirty draft idle for 10 minutes, to the last editor. One reminder per idle period: the dedup key includes `last_edit_at`, so a new edit followed by more idleness produces exactly one more.

## Journal and mentoring (milestone C)

- **D-29 Two linked parts.** `rides` holds the trainee part (short case description, max 200 chars, with its own `description_version`). `ride_assessments` holds the mentor part: four markers plus a per-case summary, with its own `version`. They share the ride id. Each part has optimistic versioning, so a description edit never overwrites an assessment, or vice versa. A stale write returns 409 `version_conflict` together with the server's current copy.
- **D-30 Markers.** These are stored as jsonb `{blood_pressure|pulse|breathing|forms: success|failure|not_performed|partial}`. An absent key means "not selected yet". `not_performed` (חסר) is a completed answer. Unknown keys or values are rejected with 400.
- **D-31 Ride identity and retries.** The client generates the ride UUID, and `POST /api/journal/rides` is idempotent: the same id for the same trainee/shift returns the saved ride (200, `created: false`). The same id for a different trainee/shift returns 409 `ride_id_conflict`. Creation locks the trainee row, so concurrent retries create one ride. The sequence number (`max+1`, unique per trainee) is allocated on the first server save. It is display order only; it does not guarantee chronology when offline drafts arrive late.
- **D-32 Who may create.** The trainee may create rides only for shifts they were assigned to in the published schedule, from the start of that date. A mentor may create rides for a shift inside their access window or an extension. A ride created by a mentor has no description and shows "ממתין לתיאור שלך" to the trainee. Admin may create rides for any trainee and shift.
- **D-33 Formal mentor** = current level `mentor` (day managers included), in the same ambulance as the trainee in the date's **latest published** version, on an **evening** shift. Draft assignments grant nothing.
- **D-34 Mentor window.** The window runs from 13:30 on the shift date until 10:00 the next local day. It is built in local time, so it is DST-safe. During it, the mentor reads all of the trainee's per-case records and edits only the current shift's assessments and mentoring summary. They never see other shifts' summaries. Morning and reinforcement shifts grant no mentor access.
- **D-35 Reopened access** = a `mentor_access_extensions` row (mentor, trainee, shift; 1–72 h, default 12 h in the UI), granted by the trainee's current home-day manager or by an admin. It is revocable and audited.
- **D-36 Shift mentoring summary** = one row per trainee per shift. Each field is text or `*_none = true` ("אין הערות"); a DB check forbids both at once. Writes use optimistic versioning.
- **D-37 Completeness** is computed per trainee and shift:
  - Trainee part: every ride has a description. A shift with no rides needs nothing from the trainee.
  - Mentor part (only when a formal mentor exists): every ride has all four markers selected plus a per-case summary, **and** the shift summary has both fields completed, even if there were no rides.
- **D-38 Journal reminders** fire at shift end until 09:00 the next morning (phase `end`), and from 09:00 to 12:00 (phase `morning`), only while incomplete.
  - The trainee is reminded only when descriptions are missing.
  - Each formal mentor is reminded when the mentor part is missing.
  - Dedup is one per phase. A late worker pass after a phase's period sends nothing.
  - Trainee reminders also apply to morning and reinforcement shifts where the trainee recorded rides. Mentor reminders exist only for evening shifts.
- **D-39 Progress** = number of server rides + sum of `count_delta` corrections. Last ride date = the latest ride's `occurred_on`. If a correction sets a date, the latest such correction replaces it, and only rides created after that correction can move it later. Corrections are made by the current home-day manager or admin, with a reason, and are audited. Progress is readable by the trainee, all managers (day, youth, admin) and mentors in their window. It is shown on the manager board as context, never as a priority formula.
- **D-40 Personal notes.** Author = trainee.
  - Unshared notes: visible to the author and admins (admin reads are audited admin-only).
  - Shared notes: also visible to the author's current home-day manager, until unshared.
  - Managers see only shared notes, with no counts and no hint that others exist. Note audit rows are `admin_only`. Mentors never see notes.
  - The UI states this privacy rule explicitly; it does not claim trainee-only privacy.
- **D-41 Offline drafts** live in IndexedDB, in one database per user id (`mda-journal-<userId>`), so a shared phone never shows another account's drafts.
  - Every journal edit is written locally first, then synced. Sync runs on page open, on the `online` event and every 30 s while the page is open; there is no closed-app background sync.
  - A ride is synced before its parts.
  - On 403/404 the draft stays as "denied", with the server message and a "לנסות שוב" (retry) button. Drafts denied for reasons that can change (window closed, no access, signed out) are retried automatically when the journal is opened, so a draft refused before the manager reopened access goes through afterwards.
  - On 409 `version_conflict` the draft is merged safely (D-45); there is no blind "keep mine".
  - Network errors and gateway errors (502/503/504) leave the draft pending. A 401 also leaves it pending and asks the person to sign in again; it is never turned into "denied".
  - Progress changes only after the server confirms.
- **D-42 Notifications-off notice.** The persistent banner on the home screen shows unless browser permission is granted **and** the server reports a connected phone channel. No channel is connected yet, so it currently always shows. It links to instructions (iPhone home-screen install with iOS 16.4+, Android Chrome) and states plainly that phone delivery is not active yet. It never blocks registration.

## Offline reopening, duplicate rides and conflicts (before milestone D)

- **D-43 Duplicate-ride cancellation.** `POST /api/journal/rides/{id}/cancel` with `reason` (2–300 chars) and optional `duplicate_of_ride_id`; `POST …/restore` with a reason.
  - **Who:** the trainee's current home-day manager or an admin, the same authority as progress corrections (D-39). This is a reversible default: trainees and mentors cannot cancel today.
  - **Effect:** a soft cancellation. The row and its parts stay. The ride stops counting toward progress, completeness and reminders, disappears from mentors' views, and refuses description/assessment edits (409 `ride_cancelled`). An offline create retry with the same id returns the cancelled ride (`cancelled: true`) and never revives or recounts it.
  - **Visibility:** the trainee, home-day manager and admin see the cancelled ride with its reason and "duplicate of ride N".
  - **Integrity:** the DB check constraints require who/when/why together and allow `duplicate_of` only on a cancelled ride, never itself. The original must belong to the same trainee and not be cancelled. Repeating the request changes nothing (`already_cancelled`). Audit rows `ride_cancel`/`ride_restore` hold ids and seq only; the free-text reason stays on the ride.
  - This replaces fixing duplicates with a −1 progress correction (corrections remain for other cases). Migration `0003`.
- **D-44 Offline reopening.**
  - **Shell:** a service worker (`frontend/public/sw.js`, production builds only) caches the app shell: HTML plus the hashed JS/CSS, precached at install. It never caches `/api/*`.
  - **Identity:** the last confirmed `/api/auth/me` is kept in `localStorage` (`mda-last-me`). When the server is unreachable the app opens in offline mode with that identity. It grants nothing server-side. It expires after 30 days (the session idle limit) and is removed on logout or on any 401. Logout needs the server, because an offline logout could not revoke the session.
  - **Device copy:** the last journal view is kept per account in IndexedDB (`snapshots` store, DB version 2), bounded by the viewer's access:
    - Trainee's own journal: kept for 30 days.
    - Mentor: only the rides and summary of shifts in the current window, kept until the window or extension ends. The server returns `access.mentor_access_until`.
    - Managers and admins keep no copy.
    - Expired copies are deleted when read; drafts are never deleted with them.
  - **Offline screens:** journal and mentor pages work from the copy, with a banner saying it is a device copy and that the server re-checks permissions on sync. Every other page shows an offline home that lists the available copies and the pending-draft count. Every 30 s, and on the `online` event, the app checks the server again.
  - **Limits:** no closed-app background sync (Background Sync API not used). iPhone needs the home-screen install from milestone D for a durable service worker.
- **D-45 Safe conflict resolution.**
  - **Base:** every description/assessment/summary draft stores `base`, the server values it was edited from.
  - **Merge:** on 409 the server's `current` copy is merged with a three-way merge per field group (`frontend/src/merge.ts`): each marker, the case summary, the description, and strengths/improvements each together with its "no comments" flag. Edits to different fields combine automatically and are re-sent immediately on the server's version. Equal edits are not conflicts.
  - **Real conflicts:** the person sees "שלי" vs "שמור בשרת" for each conflicting field only and chooses; non-conflicting fields stay merged. If the server changes again meanwhile, the next 409 repeats the process.
  - **Unknown base:** old drafts, or a create retry where the server already holds a different description, make every differing field a conflict. Neither text is dropped.
  - **Tests:** `npm test` (Node's built-in runner).

## Morning registration and UI (2026-10-12)

- **D-46 Morning shifts hidden from registration on Sunday–Friday.** Adi's decision, 2026-10-12. It overrides the earlier special-day default for Friday, holiday and holiday-eve mornings.
  - A morning shift on Sunday–Friday is created with `self_selectable = false`, whatever the day kind, so creating it never opens it.
  - The day's managers or an admin open or close it with `POST /api/manage/shifts/{id}/registration {open}` (audited `morning_registration_open/close`). The manager board shows a "פתיחה להרשמה" / "הסתרה מההרשמה" button.
  - Saturday morning is always open (409 `saturday_fixed`).
  - Closing hides the shift from volunteer screens and refuses new answers. Existing answers remain in the manager's pool; assignments and history are untouched. Managers can still schedule mornings manually.
  - Migration `0004` applied this to existing dates, except mornings that already had registration answers, which stay open.
  - **Open:** a holiday or holiday eve on Sunday–Friday follows the weekday rule (hidden until opened). Confirm whether holidays should behave like Saturday.
- **D-47 UI pass 1** (volunteer home + registration only; awaiting review before the rest of the app):
  - **Home sections:** "נדרשת פעולה" (invitations and unanswered open dates, one card per date), "השיבוצים שלי" (published assignments with an ambulance chip), "הרשמה למשמרות" (status pill per date), then messages and quick links.
  - **Status cues:** status always has a text label, not colour alone.
  - **Logo:** the official logo is read from `frontend/public/brand/mda-logo.svg` (or `.png`). When the file is missing, nothing is shown in its place.

- **D-48 Ambulance capacity setting limited to 0–3** (Adi's decision, 2026-10-12).
  - **Validation:** the backend (`_check_capacity`, 400 `capacity_out_of_range` with a Hebrew message) and the manager board's selector both allow 0–3.
  - **Setting only:** the limit applies to the capacity setting, not the crew. Assigning more people than the capacity still succeeds with the existing warning, and publication is allowed.
  - **Older values above 3** are never changed automatically.
    - A new draft copies them unchanged, and the board shows "מעל 3 — לבדיקה" (above 3, for review).
    - A manager can lower them, but not save a value above 3 again.
    - `python -m app.cli report-capacity` lists every such slot (all versions) for review; it is read-only.
  - **Database:** there is no DB check constraint, because it would break copying older published values into drafts.

- **D-49 Journal save indicators** (2026-10-12). Saving happens only when a save button is pressed ("שמירת תיאור", "שמירת הערכה", "שמירת סיכום"), or immediately when "+ נסיעה …" is tapped (that tap creates the ride itself). There is no autosave while typing.
  - **Order:** each save is written to IndexedDB first and then sent to the server at once. Every part shows one state:
    - "שומר…" while sending.
    - "טיוטה במכשיר — ממתינה לסנכרון" when it is kept locally (offline or server unreachable).
    - "✓ נשמר במערכת" only after the server confirmed that exact draft (the key is returned by `syncDrafts`).
    - A red "השמירה במערכת נכשלה — הטיוטה נשמרה במכשיר" with the server's reason when it is refused.
  - **Limit:** text typed but not saved used to be lost. D-50 fixed this the next day.

- **D-50 Local typing drafts** (2026-10-13).
  - **Local only:** what is typed or selected (descriptions, markers and case summaries, shift summaries) is written to a separate IndexedDB store, `edits` (DB version 3), 400 ms after typing stops. It is never sent automatically.
  - **Explicit Save:** pressing Save is still the only way to queue a change for the server. Save cancels any pending local write first.
  - **States:** "שינויים שלא נשמרו — שמורים במכשיר בלבד" (typed, not saved; with "ביטול השינויים") → "טיוטה במכשיר — ממתינה לסנכרון" (saved, queued) → "שומר…" → "✓ נשמר במערכת" (server confirmed).
  - **"+ נסיעה"** creates only a local ride (state `local`): "נסיעה חדשה במכשיר — עוד לא נשמרה ולא נספרת", with "מחיקת הטיוטה". The ride is queued only when content is saved; Save is disabled while the local ride has no content.
  - **Persistence:** local edits survive refresh, closing the tab and reopening offline.
- **D-51 What counts as a ride** (Adi's decision, 2026-10-13).
  - **Counts:** a ride counts once it has content: a case description, or at least one selected marker, or a per-case summary. Full documentation is not required.
  - **Empty records:** these never count toward progress, completeness or reminders, and the journal labels them "רשומה ריקה — לא נספרת".
  - **Clearing content** makes a ride stop counting again.
  - **Retroactive:** applied to existing data. The local test data had one empty mentor-created record, which no longer counts.

- **D-52 Bounded password hashing** (2026-10-13). argon2id keeps its library defaults (64 MiB, t=3, p=4), but at most `MDA_PASSWORD_HASH_CONCURRENCY` (default 2) hash or verify operations run at once; the rest queue.
  - **Before:** unbounded, 10 simultaneous logins took the API from about 160 MiB to 733 MiB, and 40 took it to 808 MiB.
  - **After:** the peak is 237 MiB, which makes the $5 (512 MiB) App Platform plan safe. Details in docs/DEPLOYMENT.md.
  - Throughput is unchanged on a 1-vCPU container, because hashing there is CPU-bound.
  - **Coverage:** the limit covers signup (`hash_password`) and login (`verify_password`); the CLI runs in its own process.
  - **One process:** it is per-process, so the API runs `uvicorn --workers 1` explicitly.
  - **Linux check (512 MiB, 1 CPU):** peak 208 MiB with 0 OOM kills over bursts of up to 80 logins. With the limit raised to 40, the kernel OOM-killed the container.

## Admin authorization (2026-10-16)

- **D-53 Admin is a full-access override, not a role that needs companions.** An admin needs only the admin role (`authority_roles`, role `admin`). No youth-manager role, day-manager scope, home day, invitation or shift is needed. The admin override lives in the shared access layer: `app/access/policies.py` (single-object rules), `app/access/queries.py` (list filters) and `app/access/journal.py` (journal access). Routers and services reuse those helpers.
  - **Restrictions that Admin overrides (authorization):**
    - Day scope: `manages_day`, `require_manage_day`, the manager board, publishing, timing and day kind.
    - Registration eligibility (home day, Saturday, invitation): `can_register_for_day` and `queries.registerable_days`. Added 2026-10-16.
    - Published schedule visibility and phone numbers.
    - Journal: home-manager, mentor window and extension checks; trainee records; progress corrections; reopening access; personal notes (read, audited).
    - Approvals, levels, day-manager appointments, templates, the admin interface, audit and outbox.
  - **Restrictions Admin does not override (integrity and business rules):**
    - Volunteer level required for availability and assignment (pools contain volunteers).
    - Same person at most once per shift; trainee not in reinforcement and evening together.
    - Capacity 0–3 (a setting; crew above capacity only warns).
    - Saturday morning cannot be closed.
    - Day managers must be active mentors.
    - Published schedules are immutable; publishing needs a change (`nothing_to_publish`); stale drafts conflict.
    - Cancelled rides cannot be edited.
    - Only trainees have rides and personal notes.
    - Day kind changes only before activity.
    - Registration timing (opens, closes, day ended) is a business rule for volunteer answers, not authority. Admin changes the timing instead.
  - **Last admin (new integrity rule, replaces the old self-demotion block):** at least one active admin must always remain. Any admin, including oneself, may remove another admin's role or deactivate another account, and may remove their own role while another active admin exists. Enforced in `accounts.service.ensure_admin_remains`, which the role change and the deactivation both call. Error code `last_admin`.
- **Other roles unchanged.** Youth managers, day managers, mentors, trainees and volunteers keep exactly the scopes in D-06 and the access tests; no new grants were added.
- **Frontend:** navigation and guards already included Admin. The Mentor screen (`/mentor`) now shows an admin link "כל היומנים" to the full trainee list, since Admin's own mentor list is empty by design.
- **Verified:** `tests/test_admin_authorization.py` (17 tests) runs Admin across days, screens and admin actions with a solo admin account. Against the original code, the registration-eligibility and last-admin tests fail, and the rest pass, so existing behaviour is preserved.

## Closed registration: written requests to the day manager (2026-10-16)

- **D-54 Request after closing.**
  - **Label:** after the planning cutoff the registration screen reads "ההרשמה נסגרה" (it used to add "— שינוי יישלח לאחראי").
  - **Button:** "שליחת בקשה לאחראי" appears only in the closed window (after the cutoff, before the date ends). It opens a form. Nothing is sent until the submit button is pressed.
  - **Opening the screen** never creates a request, a notification, or an audit row, and never changes the registration (tested).
  - **Storage:** a new table `registration_requests` (migration 0005) holds the text, so notification payloads stay id-only (D-26). Status is `pending` or `resolved`, the same pattern as availability attentions.
  - **Notification:** reuses the outbox and the day-manager lookup (`day_manager_ids`), with the event `registration_request`. Dedup is per request id.
  - **Idempotency:** the client generates the request id. A retry with the same id returns the stored request (200) and sends nothing new. A reused id from another person is refused (409 `request_id_conflict`).
  - **Window rules:** a request is refused before opening (409 `registration_not_open`), while the registration is open (409 `registration_open`, answer directly instead), and after the date (409 `day_ended`). Only people who can register for the day may submit (404 otherwise).
  - **Manager view:** the day's board shows pending requests with the text and a "טופל" (handled) button (`POST /api/manage/requests/{id}/resolve`). Only managers of that day, or Admin, see the text.
  - **Screen state:** the registration response includes the volunteer's own requests, so the screen shows "הבקשה נשלחה לאחראי" with the time after a reload and does not suggest a duplicate. A later request stays possible on purpose.
  - **Errors:** a failed send shows the error, keeps the text, and offers "ניסיון נוסף" (retry) with the same id.
  - **Several requests are allowed** for the same volunteer and day (intentional follow-ups, decided 2026-10-16).
  - **Accidental duplicates:** an identical text (whitespace-insensitive) that is still pending for the same volunteer and day is refused with 409 `duplicate_request`. The screen asks "לשלוח שוב?" and sends again only with `confirm_duplicate`. Once the first is handled, the same text is allowed as a new issue.
  - **Review:** handled requests stay listed for the managers, under "בקשות שטופלו" (status `resolved`), and are never deleted.
  - **Delivery wording:** the screen states that the message is shown to the manager in the app only. No SMS or WhatsApp message is implied; the phone-channel status remains "simulated" until a provider is connected.
  - **Admin:** unchanged. Admin still manages registrations directly.

- **D-55 Volunteer home: no duplicate registration content** (2026-10-16). "נדרשת פעולה" shows only distinct tasks (confirming a manager-added shift), and is hidden when there are none. Invitations to register and dates still to answer appear only in "הרשמה למשמרות", on the date row, with the call to action "להרשמה למשמרת". The registration screen's group label now reads "הרשמה למשמרת …". No change to registration behaviour or permissions.

- **D-56 Registration list and closed state** (2026-10-16).
  - **Not-open days** are hidden from the volunteer's registration list. Their screen shows "ההרשמה טרם נפתחה" and no shift controls.
  - **Open days** show a clear button "להרשמה למשמרת". **Closed days** stay accessible via "פתיחה" (read-only), with the status "נסגרה" only; the "נסגרה — עדיין אפשר לסמן" wording is gone.
  - **Closed screen:** the shift buttons are locked for volunteers. The request button "בקשה להרשמה באיחור" appears only after the volunteer opens the entry, and it opens the explicit request form (D-54). Submitting never registers or assigns.
  - **Admin** keeps direct editing of the registration after closing (D-53).
  - **Label change:** the request button is now "בקשה להרשמה באיחור" (replacing "שליחת בקשה לאחראי" on the button only). The form's submit ("שליחה לאחראי") and the success text ("הבקשה נשלחה לאחראי") are unchanged.
  - **Open decision:** the API still accepts direct late changes by volunteers and day managers (approved in the original spec: "first late registration and all late edits allowed, notify manager"). The screen now locks them, so the two disagree. Choose: (a) the API also refuses direct changes after closing (except Admin), or (b) keep the API rule and make the screen consistent with it again.

- **D-57 Per-shift cutoff at the shift start** (2026-10-16).
  - **Rule:** each shift closes for volunteers at its own start instant (`starts_at`, Asia/Jerusalem wall clock stored as UTC). From then on, neither a registration change nor a late request is accepted for that shift. A shift ends at `ends_at`.
  - **Enforcement:** the backend refuses at the boundary (409 `shift_started` "המשמרת כבר התחילה" or `shift_ended` "המשמרת הסתיימה"). The frontend renders the server's per-shift state and never judges time itself. A request form left open past the start is refused at submit; the screen then refreshes and closes the form.
  - **Requests now name a shift** (migration 0006, nullable column; older day-level requests keep null). A request is for one shift, and the form offers only shifts that have not started. Duplicate detection is per shift.
  - **Screen:** a started shift shows "המשמרת כבר התחילה" and no answer buttons; an ended shift shows "המשמרת הסתיימה". A day row offers "להרשמה למשמרת" only while registration is open and some shift has not started; otherwise "פתיחה".
  - **Admin** keeps direct management of registrations after a shift starts (D-53).
  - **Tests:** boundaries at 14:59:59, 15:00:00 and 15:00:01 (answers and requests), the end at 22:59:59 and 23:00:00, per-shift independence on a Saturday, a form open across the start, Admin's override, and the stored instants across the 25 Oct DST change (12:00 UTC before, 13:00 UTC after).
  - **Open:** the API still accepts volunteers' direct changes between registration closing and the shift start (D-56). Only the start itself is a hard cutoff so far.

- **D-58 Registration closing enforced by the server** (2026-10-16). Server time decides, per shift and per day:
  - **Open** (registration window): volunteers register and update their choices directly.
  - **After closing and before the shift starts:** direct changes are refused for volunteers (409 `registration_closed`, "ההרשמה נסגרה. לשינוי מאוחר יש לשלוח בקשה לאחראי"). Requests are accepted.
  - **At or after the shift starts:** direct changes and new requests are refused for that shift (409 `shift_started` / `shift_ended`). The shift's own message is checked first, so the most specific reason is shown.
  - **Management is preserved:** Admin and the day's Day Manager may still change registrations after closing (their late changes are recorded, flagged late, and notify the managers, as before).
  - **A request never changes** a registration or an assignment (tested by comparing both).
  - **A form open when closing happens** is refused on submit, the stored answer stands, and the screen refreshes to the server's state.
  - **Replaces** the earlier approval that allowed volunteers' late edits with a manager notification (the original spec, §10 and the `late_registration` path for volunteers). The manager notification now comes only from management late changes.
  - **Tests:** `tests/test_registration_closing.py` (closing at 17:59:59 / 18:00:00 / 18:00:01; the window between closing and the start; the start at 14:59:59 / 15:00:00 / 15:00:01; a form open across closing; management after closing) plus updated boundary and late-edit tests.

- **D-59 Publication moves a date from registration to the schedule** (2026-10-16). The registration list ('הרשמה למשמרות') excludes any date whose schedule is published (`latest_published_version_id` set), for every user, and the schedule ('סידור') lists it instead, labelled DD/MM with the weekday. Only publication status decides this. Closing and shift start do not. Unpublished closed dates stay in registration. Schedule visibility rules are unchanged (home day, Saturday, assignees and guests within their window). A volunteer with no visibility of a published date sees it in neither section. The bottom navigation label is now "סידור".

- **D-60 Late-registration requests and publication** (2026-10-16). A request is accepted only after registration closes, before the date is published, and before the shift starts (server time, per shift). After publication no request can join, including for a volunteer who registered but was not assigned. A request never changes a registration or an assignment. Publication is refused with 409 `pending_requests` while any request is pending, with the Hebrew message that names the count and says a decision is needed. Only a Day Manager (or Admin) decides, by approve or reject; viewing a request does not resolve it. Publication and decisions take the same day lock, so a request racing a publication cannot both succeed. Migration 0007 widened the status set (pending/approved/rejected/resolved).

- **D-61 Volunteer cancellation** (2026-10-16). A volunteer may cancel their own registration choice or their published assignment for one shift, with no approval, only before the shift starts (`POST /api/shifts/{id}/cancel`, 409 `shift_started` / `shift_ended` otherwise, checked by the server at the start instant). Before publication the choice is marked cancelled (see D-65) and the person is removed from the unpublished draft. After publication, the published version stays immutable: the cancellation is recorded in `assignment_cancellations` (migration 0008), every live read of a published version excludes it (`app/scheduling/liveness.py`), the working copy for the next publication drops it, and the Day Manager gets one `volunteer_cancelled` warning (dedup per cancellation). The volunteer's home card and the schedule update at once.

- **D-62 Republication notifications** (2026-10-16). Supersedes the 2026-10-12 "affected shift only" rule for who is notified. A republication with a net change to the date's schedule notifies every volunteer assigned to any shift of that date (`schedule_changed`, or `assigned` for a new assignment), every volunteer waiting for that date (`schedule_changed_waiting`, or `new_ambulance` where the ambulance changed), and every volunteer removed (`unassigned`). The removal message carries schedule references only when the person still has a role on the date. A republication with no net change notifies nobody. Dedup stays per version and person.

- **D-63 Home card and schedule list** (2026-10-16). "השיבוץ הבא שלי" shows only the nearest live published assignment that has not ended (`GET /api/me/next-assignment`): date, hours, shift, ambulance, and "לצפייה בסידור". An active shift counts until it ends; after the last shift ends, the card shows the next one or, if none, exactly "מתי המשמרת הבאה שלך? מתגעגעים אליך בתחנה ❤️". Unassigned volunteers see no card; they still see the date under "סידורים". The schedule list shows active dates first (nearest first), then "היסטוריית סידורים" (most recent first), each titled "סידור לתאריך DD/MM". A date is historical automatically once every shift of that date has ended (server time).

- **D-64 Schedule retention** (2026-10-16). Two months (60 days) after a date's last shift ends, its schedule rows are deleted: slots, assignments, cancellations and availability-attention rows of that date's versions. The version header stays and is marked `purged_at` (migration 0009), so the date keeps its publication link. The immutability trigger is bypassed only inside the purge transaction (`set_config('mda.purge', 'on', true)`). Not deleted: the date and its shifts, rides and ride assessments, mentoring summaries and corrections, trainee progress, notifications, and the audit log. The worker runs the purge on each pass; the purge is idempotent. Known limitation: after purge, anything derived from the published crew for an old shift (for example, the crew shown with an old journal entry) can no longer be recomputed from the schedule. The stored journal records are kept as they are.

- **D-65 Cancellation is an explicit state, not an answer** (2026-10-16). A cancelled registration choice is stored as cancelled, shown as "בוטל", and is never confused with "לא מגיע/ה" (`available = false`) or "טרם סימנת" (no choice). Migration 0010 adds `cancelled_at` and `cancelled_by_id` to `registration_choices`. The original answer (`available`) and its timestamps stay on the record; the cancellation is added beside them. Cancelled choices are excluded from eligible candidates (pool, waiting list, evening reinforcement pool). The Day Manager sees them in a "בוטלו" list per shift on the board, with the time of cancellation. A volunteer who answers again after cancelling reopens the choice (the cancellation stays in the audit log). Cancellation still takes effect immediately before shift start; after publication it also sends the Day Manager a warning (D-61).

- **D-66 Assignees keep their non-home-day schedule and history** (2026-10-16). A recorded published assignment to a date grants access to that date's published schedule, with no time window. It applies to the date only, not to other dates on the same weekday, and it does not depend on any invitation or temporary access. Supersedes the earlier rule that such access ended at 23:59 of the date. The date appears in the volunteer's "היסטוריית סידורים" after its shifts end (D-63). The same two-month retention (D-64) applies: when the assignment rows are purged, access ends with them. The screen says "שובצת לתאריך זה (לא יום הבית שלך)" instead of showing an expiry time. Backend: `app/access/queries.py` (SQL predicate) and `app/access/policies.py` (single-schedule policy) use the same rule. Regression test: `tests/test_assignee_history_access.py`.

- **D-67 Shift types per date and adding a type later** (2026-10-16). Evening is mandatory and selected by default for a new date; morning and reinforcement are optional and must be selected explicitly. A date never has morning or reinforcement without evening, and reinforcement is refused on Friday, Saturday, holiday and holiday eve (spec §3). Only the selected types are created; the spec ambulance defaults are unchanged (ordinary: morning 3, reinforcement 1, evening 2; special days: morning 2, evening 2). Editing an existing date keeps its saved types (limited to what a changed day kind allows). A Day Manager (or Admin) can add an allowed type later, including after publication (`POST /api/manage/days/{id}/shifts`). Adding never reopens registration or joining: after publication the new type is not self-selectable, and joining requests stay refused. The working copy gets the type's baseline ambulances; published rows are untouched. Volunteers whose home day is that date are notified (`shift_type_added`). Test world fixtures create full days explicitly, so the new default does not change older scenarios. Tests: `tests/test_shift_setup.py`.

- **D-68 Guest labels, profiles, WhatsApp and navigation** (2026-10-16). A guest shows the actual home weekday ("אורח/ת · יום שני"), kept apart from the role labels. A volunteer's name opens their profile (`/people/:id`, `GET /api/people/{id}`): visible to the volunteer themselves, Admin, Youth Manager, and a Day Manager only for people registered or assigned on a date they manage; anyone else gets not-found. Contact details appear only in that profile and in the existing manager view. WhatsApp is a green logo link with its own accessible label, separate from the name link; it is the one green in the app. Back is a visible "חזרה" button; it returns to the previous in-app page, and opens the fallback route when the page was opened directly. Time ranges render left to right inside Hebrew text. Colour: accents are red and white; roles and statuses are told apart by text, not by blue, purple, yellow or green.

- **D-69 Published schedules show only populated ambulances** (2026-10-16). The published schedule (current, history and future publications alike) lists an ambulance only if it has at least one assigned volunteer, and a shift only if at least one of its ambulances is populated. No "אין שיבוץ" placeholder and no empty ambulance card. Management still sees every shift and ambulance on the board, and no record is deleted or defaults changed. Visibility permissions are unchanged. Tests: `tests/test_published_empty_hidden.py`.

- **D-70 Crew order, boarding order and operating volunteers** (2026-10-16). Within an ambulance: mentor, then youth volunteer, then trainee positions. Publication may leave trainee positions empty (labelled "חניך/ה · פנוי" on populated ambulances); an ambulance with crew stays visible, and completely unassigned ambulances and shifts stay hidden (D-69). The boarding order (סדר עלייה) is a date-specific ordered list of trainees per version (`boarding_entries`, migration 0011). Being on it is scheduled participation: it appears in the published schedule, the personal next-shift card, history, visibility and publication notifications, with no ambulance until placed. It does not assign anyone to an ambulance, and it is not "waiting" on the board. Boarding priority (regular evening ambulances, then ambulances operated by a volunteer from their start time, then reinforcement last) orders the choices shown to the manager; no automatic allocation is introduced. An additional ambulance can name an operating volunteer with a start time (until the shift ends) or an explicit range (`ambulance_slots.operator_*`, migration 0011), shown as "מפעיל/ה" next to the ambulance, kept apart from the youth role and guest labels. Accompanying personnel ("בת שירות", "חובש מלווה") have no model in the system yet, so nothing was added for them. Tests: `tests/test_boarding_and_operators.py`.

- **D-71 Web Push: opt-in, self-test, and account-safe devices** (2026-10-17). Standard Web Push with VAPID (`pywebpush` 2.4.0). Only the server holds the private key (`MDA_VAPID_PRIVATE_KEY_PATH`, outside Git); the browser receives the public key. Subscriptions belong to one account (`push_subscriptions`, migration 0012): one row per device, endpoint unique, so a device belongs to one account at a time. Signing in on a device re-assigns it; signing out or turning notifications off detaches it; after a sign-in, a device subscription that belongs to another account is stopped in that browser. The self-test sends one generic message ("מד״א" / "ההתראות שלך פועלות ❤️") only to the signed-in account's own device, rate-limited (30 s). The result is what the push service answered and never "delivered". Permanent answers (404/410) delete the subscription; transient ones keep it. Endpoints must be https on a known browser push service host (SSRF guard). Permission is requested only after a click. The worker is registered in every mode (`public/sw.js`), with push and click handlers added to the existing worker; the manifest and icons are new. Scheduling events are not connected yet. Tests: `tests/test_push.py`, `frontend/tests/push.test.ts`.

- **D-72 One permanent weekday per person; one permanent Day Manager per weekday** (2026-10-17). A person holds at most one active permanent Day Manager appointment across the week. Enforced in the service (`set_day_managers`: one manager per weekday, and no second weekday) and by database partial unique indexes on `manager_day_scopes` (migration 0013): one active scope per user, and one active permanent manager per weekday. Existing data already satisfied both rules; the migration would fail loudly otherwise.

- **D-73 Temporary Day Manager appointments** (2026-10-17). Admin and Youth Manager only may create, edit and revoke them (`/api/day-appointments/temporary`, 403 for everyone else). The appointee must be an active mentor (same eligibility as a permanent Day Manager); nobody is promoted silently. Interval: starts <= now < ends (Asia/Jerusalem wall clock, stored with zone); adjacent intervals are allowed. Overlaps for the same weekday are refused under a per-weekday transaction lock, so concurrent creation cannot both succeed (no uniqueness constraint is used). A temporary appointment is separate from the permanent scope and from the base role, home day and permanent appointment: it adds the weekday to the actor's managed days only while valid, and every request re-reads it. A permanent manager of one weekday may cover another weekday temporarily (the explicit exception to D-72); a permanent and a temporary manager may act on the same day concurrently. Revocation and expiry remove access immediately. Edits, revocations and creations are audited (who and when); expired and revoked appointments remain as history. Notification recipients for a weekday are the permanent manager and any temporary manager valid at that moment, deduplicated. Pending requests are reviewed by whoever currently manages the day. Migration 0013. Tests: `tests/test_temporary_day_managers.py`.

- **D-74 Registration can be opened for reinforcement (תגבור)** (2026-10-17). The Morning switch is reused for reinforcement: the Day Manager (or Admin) of the weekday opens or closes self-registration for that shift, with the same permission check, day lock, day-ended rule, audit entry and idempotence. Closing keeps existing answers and never assigns anyone. Saturday has no reinforcement. This supersedes the earlier design note that reinforcement is "not an independent signup option"; the product requirement that reinforcement trainees come from the evening registration is not yet reflected and needs a decision (for example, trainees only). Tests: `tests/test_reinforcement_registration.py`.

- **D-75 Reinforcement registration by timing** (2026-10-17). Supersedes the blanket statement that reinforcement is never an independent signup option (DESIGN_REVIEW, PRODUCT_REQUIREMENTS, and D-74's open point). (1) Opened during setup: the manager may explicitly open reinforcement registration in advance (`create_day(..., open_registration=("reinforcement",))`); volunteers may then select it with the other open options, with no trainee-only rule. (2) Added while preparing the schedule: no registration window opens; the manager assigns directly from evening registrants (existing pool rule). (3) Added after publication: no registration is reopened and no joining request is enabled; the switch refuses to open reinforcement with 409 `schedule_published` (closing still works). Adding a shift never enables registration by itself. Tests: `tests/test_reinforcement_scenarios.py`.

- **D-76 One set of self-registration rules, Admin included** (2026-10-17). Volunteer self-service is decided by `self_service_rights` (`backend/app/registration/service.py`) for every shift type. Checked in this order: schedule published, then the shift's own start and end, then the registration window. Direct availability: only while the window is open, the schedule is unpublished and the shift has not started. Late requests: only after closing, before publication and before the shift starts. Refused with 409 and a reason code (`schedule_published`, `shift_started`, `shift_ended`, `registration_closed`, `registration_not_open`, `day_ended`). The rules are re-checked on every submit, so a form opened earlier cannot bypass them. Removed: the Admin and Day Manager exception for late or post-start changes to their own registration; Admin keeps management of other people's assignments through the board. A withdrawal after publication is refused (use volunteer cancellation before the start instead). Each shift in `GET /api/registrations/{day}` carries `direct`, `request`, `reason` and the day carries `published`; the page only shows what the server allows. Cause of the reported case: the page and API let Admin answer after closing and after a shift started, and direct saves ignored publication. Tests: `tests/test_self_registration_rules.py`; old tests that encoded the exceptions were updated.

- **D-77 Published dates and the lifecycle label** (2026-10-17). One shared lifecycle module (`frontend/src/lifecycle.ts`) gives the label for each shift and each date. "עדיין לא נרשמת" appears only while registration is open, the schedule is unpublished and the shift has not started. After publication: "הסידור פורסם" with "לצפייה בסידור", but the link appears only where the schedule itself is viewable (`schedule_visible`, the same rule as `GET /api/schedule`). Closed before publication: "ההרשמה נסגרה". Started or ended shifts show their lifecycle status. An explicit cancellation stays "בוטל". The home list keeps published dates for viewers who may open the schedule, with no registration action (this supersedes the earlier rule that publication removes the date from the list). Tests: `frontend/tests/lifecycle.test.ts`, `tests/test_publication_lifecycle.py`, `tests/test_self_registration_rules.py`.

- **D-78 One entry per user in the day's volunteer list** (2026-10-17). `GET /api/youth/days/{weekday}/volunteers` emits each user ID once across `day_managers`, `temporary_managers` and `volunteers`. A permanent Day Manager is pinned and carries `temporary_until` if a temporary appointment also covers the day. A temporary manager is listed in their own section and is not repeated under volunteers. Every entry carries `home_member`. The page also de-duplicates by user ID as a safeguard. Repeated names are not merged: two accounts with the same name are two people. Demo volunteer names were made unique (`demo_name`, `rename_demo_volunteers`, display only). Tests: `tests/test_youth_day_volunteers_unique.py`.

- **D-79 Home countdown and published precedence** (2026-10-17). While a volunteer may still register, the home list shows "ההרשמה נסגרת בעוד X ימים" (24 hours or more, days rounded up) or "ההרשמה נסגרת בעוד HH:MM שעות" (LTR clock). It counts down on the server's clock and asks the server again at the deadline, which then shows "ההרשמה נסגרה" and no direct controls. A published date never shows the countdown. Late requests after publication are refused by the server (`schedule_published`), including from a stale page. Publication audit: `app.cli seed-dataset` reports any published date whose registration window is still open. The Tuesday 20.10 schedule was published manually at 14:04 on Saturday 17.10 while its window was open (until Sunday 18.10 18:00). It was returned to draft on 17.10, its working copy deleted, and the simulated publish message removed; the registration and its answer were kept, and the correction is in the audit log. The seed never creates schedule versions. Tests: `tests/test_dataset_audit.py`, `tests/test_self_registration_rules.py`, `frontend/tests/lifecycle.test.ts`.

- **D-80 Integrated trainee page** (2026-10-17). One trainee page (`/journal/{id}`) for every entry point. The origin list (day, search, role filter) travels in `?from=`, and "חזרה" goes there directly; only `/manage/trainees…` and `/manage/day/{d}/volunteers` are accepted, anything else falls back to the default list. The header shows the trainee's overall totals (`progress`, not the selection). One ride is shown at a time, chosen from a dropdown grouped by shift, newest first; the initial ride is the latest by occurrence date, then shift, then ride number. The shift summary is the final section and follows the selected ride's shift. Assessments are dropdowns with the same stored values; an unanswered field is distinct from "חסר (לא בוצע)". Adding a ride reuses the existing local-draft flow, so nothing is counted until saved; repeated clicks are ignored. Unsaved edits stay in the local edit store (autosave), so switching rides or going back does not lose them. Trainee search: `GET /api/journal/trainees?search=`, trimmed, case-insensitive, within the caller's existing scope. Tests: `tests/test_trainee_search.py`. No migration: the summary table already has one row per trainee and shift, and the audit found no duplicates.

- **D-81 Answers to the open-questions register** (2026-10-24, confirmed by Adi). (1) Saturday: every active volunteer may register and see Saturday. (2) Mentor window opens one hour before the shift's arrival time, per shift (morning, evening and reinforcement each have their own arrival); the end (10:00 the next day) is unchanged from D-34. Implementation of the start change is still to do. (3) Mentor cancellation ends that mentor's journal access; authorship of shared records is kept. (4) The same trainee may be in reinforcement and then evening on one date. (5) Assessment labels as written; the partial mark ויקס is drawn as ✓ and ✗ together (Adi's sketch). Trainees edit only their own description. (6) A mentor may correct what they wrote for 24 hours; managers may correct any time, audited. (7) Youth oversight sees progress only, not case content. (8) Photos later; account deletion deactivates the account and keeps history. (9) An invitation is not an assignment; answering availability confirms it (D-24). (10) Password recovery: a temporary credential is sent by email to the user's own address. Not built: email delivery does not exist yet, so this stays open until it does. (11) Holidays: manual classification, as D-05. (12) Operations (hosting, budget, backups, recovery targets, peak load) are still open; see the list in OPEN_QUESTIONS.md.

- **D-82 Database backup policy** (2026-10-24, confirmed by Adi). A full database backup every day at midnight (Asia/Jerusalem, assumed for the platform's local time), kept for 30 days. Scope: the PostgreSQL database. Not yet built: the backup job itself, its storage location, restore testing, and the hosting it runs on (no hosting is chosen yet). Backup frequency and retention answer the backup part of register item 12.

- **D-83 Hosting choice: lowest cost** (2026-10-24, confirmed by Adi; **superseded by D-87**). Application, PostgreSQL and configuration on one Hetzner Cloud server (2 vCPU / 4 GB class; exact plan to confirm in the Hetzner console; official page shows from € 5.99 per month excl. VAT). Daily midnight database backups (D-82) to Backblaze B2 (official: $6.95/TB/month, first 10 GB free). Open: the server location (Hetzner has no Israel site on its published list; check data-residency needs for volunteer personal data), and the backup job is not built yet. No paid resource is created until Adi approves the account and plan.

- **D-84 Password reset and Google sign-in** (2026-10-29). Password reset: "שכחתי סיסמה" on the login screen. The request answers the same neutral message whatever the address is. Links carry a random token; only its hash is stored; one hour; single use with an atomic update; a new request replaces older links; success revokes all sessions and does not sign in. A reset changes neither status, roles nor approval. Links are built only from MDA_PUBLIC_BASE_URL. Email: Brevo transactional API (BREVO_API_KEY, MDA_EMAIL_FROM_ADDRESS, MDA_EMAIL_FROM_NAME); MDA_EMAIL_MODE capture for local development, off by default, never silently used live; "accepted" is reported as accepted, not delivered. Google sign-in: OpenID Connect authorization code flow with openid, email and profile only; state and nonce are single-use and stored hashed; the id token is verified (signature, issuer, audience, expiry, verified email, nonce); identities are keyed by Google's sub. An existing account is linked only from its own profile after the password is entered again, never by email alone; an unknown identity gets no account. Apple is deferred. Setup: docs/AUTH_SETUP.md. Tests: tests/test_password_reset_google.py; e2e: frontend/e2e/password-reset.spec.ts.
- **D-90 Email provider: Resend only** (2026-12-04). Supersedes the email-provider parts of D-84. Password reset mail goes only through Resend's HTTPS API from youthrishon.com. Mailjet, Brevo and Gmail sending are removed from the code and the environment. MDA_EMAIL_MODE is resend (live), capture (local and e2e) or off. Resend refuses to send without its key and sender address. "Accepted" is reported as accepted, never as delivered. Google sign-in is unchanged and does not send mail.

## Not built yet

- **D:** PWA manifest and service worker, a real Web Push provider and an iPhone/Android trial, password recovery, a holiday data source, photos, backup/restore, deployment.
- A learning-tools entry button. (Duplicate rides: see D-43.)
- Generic admin editing of every table. Admin currently edits users, roles, levels, days, templates, any schedule (through the board) and any journal (through the journal API).

- **D-85 Automatic opening of registration dates** (2026-11-28). Cause: dates were created only by the Admin "generate dates" action or the CLI, and the worker only announced dates that already existed. Without a manual run, nothing opened. The local start script also never started the worker.
  - **Rule:** the background worker creates, on every pass, each missing activity date whose registration window computed from the *current* weekday template contains the current time (`opens_at <= now < closes_at`, Asia/Jerusalem wall clock, DST-safe). The configured templates are the only schedule; there is no fixed "next N days" rule.
  - **Bounds:** candidates are today + min(close offset) through today + max(open offset), at most 15 dates; a brute-force test shows no due date is missed.
  - **What gets created:** the normal `create_day` service with the approved default shift types (D-67: evening only). Morning and reinforcement are never added or opened automatically.
  - **What is never touched:** existing dates (saved timing including manual overrides, kind, shifts, registrations, schedules). A date created in advance therefore keeps its own timing.
  - **Catch-up after downtime:** dates whose window is still open are created. Dates whose window already closed, and past dates (including those removed by retention), are never backfilled. The existing "registration opened" announcement still covers only openings in the last 2 days, so a long outage creates the date without a late announcement.
  - **Order and safety:** creation runs first in each pass, before reminders, so new dates are announced by the existing deduplicated logic. A transaction-scoped advisory lock serialises concurrent passes, and each date is created in a savepoint (unique station/date).
  - **Failures and timing:** a failure is logged and the rest of the pass continues. The pass runs on worker start and then every `MDA_WORKER_POLL_SECONDS` (default 30, allowed 5–60).
  - **Audit and logs:** each creation is audited (`day_auto_create`) and logged (date, weekday, kind, window; no personal data).
  - **Publication** stays manual.
  - **Running it:** `scripts/local-dev.sh` now starts and stops the worker. On the production Droplet, `deploy/droplet/install-worker.sh` installs `mda-worker.service` (Restart=always), derived from `mda-api` (D-87).
  - Tests: `tests/test_auto_open.py`.

- **D-86 Saturday morning is created automatically** (2026-11-28, Adi's decision). Supersedes the "evening only" default of D-67 for automatically created Saturdays (D-85).
  - When the worker creates a Saturday, it creates both morning and evening. Saturday morning is open for registration by the existing rule (D-46).
  - Sunday–Friday automatic dates stay evening only; holiday mornings remain a manager action.
  - Unchanged:
    - A Saturday that already exists, even one with no morning shift, is never modified.
    - Manually created dates (Admin "generate dates", the manager date setup) keep their own selection.
  - Tests: `tests/test_auto_open.py`.

- **D-87 Production runs on the existing DigitalOcean Droplet** (2026-11-28, Adi). Supersedes D-83 (Hetzner) and the App Platform plan in `.do/app.yaml`, which is kept for reference only.
  - Target: https://188-166-161-195.sslip.io (Droplet 188.166.161.195). Caddy provides HTTPS and the static frontend; the API runs as the systemd service `mda-api`; settings live in `/etc/mda/env`. No new server and no provider move.
  - The worker runs as a systemd service `mda-worker`, installed by `deploy/droplet/install-worker.sh` from the `mda-api` unit.
  - `scripts/droplet-audit.sh` is a read-only server check.
  - Open items are listed in `docs/DEPLOYMENT.md` ("Missing or unverified").
  - Backups (D-82): the destination is now to be chosen within DigitalOcean (Droplet backups and/or a `pg_dump` to Spaces); Backblaze B2 was part of the Hetzner choice.


- **D-103 Database moves to Layerbase; the application stays on the Droplet** (2026-12-06, decided by Adi). **Superseded by D-104:** Layerbase was not used; see D-104. Narrows D-87's "no provider move": only the PostgreSQL database moves to a Layerbase managed database (PostgreSQL 16, Frankfurt-area region to be confirmed). Caddy, the static frontend, `mda-api` and `mda-worker` stay on the DigitalOcean Droplet `mda-prod`. Layerbase is a database service, so it does not replace the application host.
  - The cutover is a planned window: stop the API and worker, `pg_dump -Fc`, `pg_restore` into Layerbase, compare the alembic revision and per-table row counts, then switch `MDA_DATABASE_URL` in `/etc/mda/env` and restart. Rollback is defined in `docs/DEPLOYMENT.md` section 9.6.
  - The database connection needs SSL (`sslmode=require`) and an IP allowlist entry for the Droplet.
  - Development is unchanged: local Postgres stays the default. The test suite still wipes only `*_test` databases.
  - Backups and restore testing are still open (`docs/DEPLOYMENT.md` section 9.8).
  - Tests: none added. The change is a runbook; `backend/app/core/config.py` already accepts the URL form.
- **D-104 Production runs on a new $6 Droplet with Aiven PostgreSQL (free plan)** (2026-12-28, decided by Adi). Supersedes D-103 and the production host in D-87.
  - Application host: new DigitalOcean Droplet `mda-app-6usd` (`s-1vcpu-1gb`, 165.22.16.233, Ubuntu 24.04, Python 3.12, Caddy, Node 22). Code in `/opt/mda` from `main`; `mda-api` and `mda-worker` run as systemd units; Caddy serves `youthrishon.com` and `www`. The old `mda-prod` Droplet (188.166.161.195) is stopped and kept only as a fallback until it is destroyed with the owner's approval.
  - Database: Aiven for PostgreSQL, free plan, 18.7. Free services can be powered off when idle; check Aiven notifications and the service status when the site is unreachable.
  - Cutover (2026-12-28): API and worker stopped on the old host, final `pg_dump -Fc`, `pg_restore` into Aiven, row counts matched for all 38 tables (410 rows), alembic 0004, DNS A record moved to 165.22.16.233 (TTL lowered to 300 first).
  - Email: Resend, sending only password-reset mail; the worker's outbox is still `simulated` (`MDA_PUSH_CHANNEL` is `none`).
  - Test settings on the new host were replaced with production settings the same day; no secrets are stored in the repository.
