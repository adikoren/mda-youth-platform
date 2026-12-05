// Date-string arithmetic for the personal calendar. Dates are local calendar dates ("YYYY-MM-DD").
// All arithmetic uses UTC date values with no time part, so no timezone or DST shift can move a day.

export interface YearMonth {
  year: number;
  month: number; // 1–12
}

export const MONTHS_HE = [
  "ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני",
  "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר",
];

const pad = (n: number) => String(n).padStart(2, "0");

export function isoOf(year: number, month: number, day: number): string {
  return `${year}-${pad(month)}-${pad(day)}`;
}

export function ymOf(iso: string): YearMonth {
  const [y, m] = iso.split("-").map(Number);
  return { year: y, month: m };
}

export function addMonths(ym: YearMonth, delta: number): YearMonth {
  const index = ym.year * 12 + (ym.month - 1) + delta;
  return { year: Math.floor(index / 12), month: (index % 12) + 1 };
}

export function daysInMonth(ym: YearMonth): number {
  return new Date(Date.UTC(ym.year, ym.month, 0)).getUTCDate();
}

/** 0 = Sunday … 6 = Saturday, matching the server's weekday numbering. */
export function weekdayOf(iso: string): number {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).getUTCDay();
}

export function addDays(iso: string, n: number): string {
  const [y, m, d] = iso.split("-").map(Number);
  const v = new Date(Date.UTC(y, m - 1, d + n));
  return isoOf(v.getUTCFullYear(), v.getUTCMonth() + 1, v.getUTCDate());
}

/** Six rows of seven cells, Sunday first. Cells outside the month are null. */
export function monthGrid(ym: YearMonth): (string | null)[][] {
  const first = weekdayOf(isoOf(ym.year, ym.month, 1));
  const total = daysInMonth(ym);
  const cells: (string | null)[] = [];
  for (let i = 0; i < first; i++) cells.push(null);
  for (let d = 1; d <= total; d++) cells.push(isoOf(ym.year, ym.month, d));
  while (cells.length < 42) cells.push(null);
  const rows: (string | null)[][] = [];
  for (let r = 0; r < 6; r++) rows.push(cells.slice(r * 7, r * 7 + 7));
  return rows;
}

export function monthRange(ym: YearMonth): { from: string; to: string } {
  return { from: isoOf(ym.year, ym.month, 1), to: isoOf(ym.year, ym.month, daysInMonth(ym)) };
}

export function monthLabelHe(ym: YearMonth): string {
  return `${MONTHS_HE[ym.month - 1]} ${ym.year}`;
}
