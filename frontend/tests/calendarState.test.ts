// Run with: npm test  (Node's built-in test runner)
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  cellHasInfo, cellTone, nextBoundaryMs, personalIcon, upcomingChip, type CalendarDay,
} from "../src/calendarState.ts";

const day = (over: Partial<CalendarDay>): CalendarDay => ({
  activity_day_id: "d1", date: "2026-10-15", weekday: 4, weekday_name: "חמישי", kind: "regular",
  lifecycle: "none", personal: "none", publication: { published: false, purged: false, revision: null },
  window: "not_open", opens_at: "2026-10-10T17:00:00Z", closes_at: "2026-10-13T16:00:00Z",
  links: { register: false, schedule: false, manage: false }, shifts: [], ...over,
});

test("every lifecycle maps to a tone, and publication is never called 'assigned'", () => {
  assert.equal(cellTone("published"), "published");
  assert.equal(cellTone("open"), "open");
  assert.equal(cellTone("closed_awaiting"), "awaiting");
  assert.equal(cellTone("not_open"), "not-open");
  assert.equal(cellTone("ended_unpublished"), "none");
  assert.equal(cellTone("published_archived"), "none");
  assert.equal(cellTone("none"), "none");
});

test("personal icons: check, clipboard, neutral X; none for no status or purged dates", () => {
  assert.deepEqual(personalIcon("assigned"), { icon: "check", label: "שובצת" });
  assert.deepEqual(personalIcon("registered_pending"), { icon: "clipboard", label: "נרשמת, ממתין לשיבוץ" });
  assert.deepEqual(personalIcon("registered_not_assigned"), { icon: "x", label: "לא שובצת" });
  assert.equal(personalIcon("none"), null);
  assert.equal(personalIcon("outcome_unavailable"), null);
});

test("cells without any information are not interactive", () => {
  assert.equal(cellHasInfo(undefined), false);
  assert.equal(cellHasInfo(day({})), false);
  assert.equal(cellHasInfo(day({ lifecycle: "open" })), true);
  assert.equal(cellHasInfo(day({ personal: "assigned" })), true);
});

test("upcoming chips use the approved terms", () => {
  assert.equal(upcomingChip("assigned").label, "שובצת");
  assert.equal(upcomingChip("in_progress").label, "המשמרת מתבצעת");
  assert.equal(upcomingChip("registration_open").detail, "ההרשמה פתוחה");
  assert.equal(upcomingChip("awaiting_assignment").detail, "ממתין לשיבוץ");
});

test("next registration boundary is measured on the server clock, not the device clock", () => {
  const now = "2026-10-12T10:00:00Z";
  const days = [day({ opens_at: "2026-10-10T17:00:00Z", closes_at: "2026-10-13T16:00:00Z" }),
                day({ date: "2026-10-16", opens_at: "2026-10-12T12:00:00Z", closes_at: "2026-10-14T16:00:00Z" })];
  assert.equal(nextBoundaryMs(days, now), 2 * 60 * 60 * 1000);
  assert.equal(nextBoundaryMs([], now), null);
});
