// Run with: npm test  (Node's built-in test runner)
import assert from "node:assert/strict";
import { test } from "node:test";
import { addDays, addMonths, daysInMonth, isoOf, monthGrid, monthRange, weekdayOf, ymOf } from "../src/calendarDates.ts";

test("month grid is Sunday first, six rows, and starts on the right weekday", () => {
  // 1 Oct 2026 is a Thursday (index 4).
  const grid = monthGrid({ year: 2026, month: 10 });
  assert.equal(grid.length, 6);
  assert.ok(grid.every((row) => row.length === 7));
  assert.equal(grid[0][4], "2026-10-01");
  assert.equal(grid[0][3], null);
  assert.equal(grid[4][6], "2026-10-31"); // 31 Oct 2026 is a Saturday
});

test("leap February and year boundaries", () => {
  assert.equal(daysInMonth({ year: 2028, month: 2 }), 29);
  assert.equal(daysInMonth({ year: 2026, month: 2 }), 28);
  assert.deepEqual(addMonths({ year: 2026, month: 12 }, 1), { year: 2027, month: 1 });
  assert.deepEqual(addMonths({ year: 2027, month: 1 }, -1), { year: 2026, month: 12 });
  assert.deepEqual(ymOf("2026-12-31"), { year: 2026, month: 12 });
});

test("date arithmetic does not depend on the time zone", () => {
  assert.equal(addDays("2026-10-31", 1), "2026-11-01");
  assert.equal(addDays("2026-03-01", -1), "2026-02-28");
  assert.equal(weekdayOf("2026-10-17"), 6); // Saturday
  assert.equal(isoOf(2026, 3, 5), "2026-03-05");
});

test("month range covers the whole month", () => {
  assert.deepEqual(monthRange({ year: 2026, month: 2 }), { from: "2026-02-01", to: "2026-02-28" });
});
