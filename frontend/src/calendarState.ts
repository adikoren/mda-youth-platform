// Pure mapping from server fields to what the calendar shows. No business rule lives here: the server decides
// lifecycle, personal status and rights; this file only chooses a tone, an icon and a label for them.

export type Lifecycle =
  | "published" | "published_archived" | "not_open" | "open" | "closed_awaiting" | "ended_unpublished" | "none";
export type Personal = "assigned" | "registered_pending" | "registered_not_assigned" | "none" | "outcome_unavailable";
export type UpcomingStatus = "assigned" | "in_progress" | "registration_open" | "awaiting_assignment";
export type CellTone = "published" | "open" | "awaiting" | "not-open" | "none";
export type PersonalIcon = "check" | "clipboard" | "x";

export interface CalendarShift {
  shift_id: string;
  kind: "morning" | "reinforcement" | "evening";
  state: "before" | "started" | "ended";
  starts_at: string;
  ends_at: string;
  arrival_at: string;
  self_selectable: boolean;
  can_answer: boolean;
  can_request: boolean;
  registration: { available: boolean; cancelled_at: string | null; arrival_time: string | null; is_late: boolean } | null;
  assignment: { ambulance: number } | null;
  boarding: boolean;
  can_cancel: boolean;
}

export interface CalendarDay {
  activity_day_id: string;
  date: string;
  weekday: number;
  weekday_name: string;
  kind: string;
  lifecycle: Lifecycle;
  personal: Personal;
  publication: { published: boolean; purged: boolean; revision: number | null };
  window: string;
  opens_at: string;
  closes_at: string;
  links: { register: boolean; schedule: boolean; manage: boolean };
  shifts: CalendarShift[];
}

export interface CalendarResponse {
  scope: "personal" | "all_dates";
  server_now: string;
  from: string;
  to: string;
  days: CalendarDay[];
}

export interface UpcomingItem {
  shift_id: string;
  activity_day_id: string;
  date: string;
  weekday: number;
  weekday_name: string;
  shift_kind: "morning" | "reinforcement" | "evening";
  status: UpcomingStatus;
  starts_at: string;
  ends_at: string;
  arrival_at: string;
  ambulance: number | null;
  arrival_time: string | null;
  cancellable: boolean;
  links: { schedule: boolean; register: boolean };
}

export interface UpcomingResponse {
  server_now: string;
  items: UpcomingItem[];
}

export const LIFECYCLE_LABEL: Record<Lifecycle, string> = {
  published: "פורסם",
  published_archived: "פורסם (הפרטים לא זמינים)",
  not_open: "ההרשמה טרם נפתחה",
  open: "ההרשמה פתוחה",
  closed_awaiting: "ממתין לשיבוץ",
  ended_unpublished: "טרם פורסם סידור",
  none: "ללא פעילות",
};

export function cellTone(lifecycle: Lifecycle): CellTone {
  switch (lifecycle) {
    case "published": return "published";
    case "open": return "open";
    case "closed_awaiting": return "awaiting";
    case "not_open": return "not-open";
    default: return "none";
  }
}

/** Personal icon for the cell. Green means "published", never "assigned": the icon carries that meaning. */
export function personalIcon(personal: Personal): { icon: PersonalIcon; label: string } | null {
  switch (personal) {
    case "assigned": return { icon: "check", label: "שובצת" };
    case "registered_pending": return { icon: "clipboard", label: "נרשמת, ממתין לשיבוץ" };
    case "registered_not_assigned": return { icon: "x", label: "לא שובצת" };
    default: return null;
  }
}

/** A cell carries information when it has a lifecycle or a personal status. Others are not interactive. */
export function cellHasInfo(day: CalendarDay | undefined): boolean {
  return !!day && (day.lifecycle !== "none" || day.personal !== "none");
}

export function upcomingChip(status: UpcomingStatus): { label: string; detail: string; icon: PersonalIcon | null } {
  switch (status) {
    case "assigned": return { label: "שובצת", detail: "שובצת · פורסם", icon: "check" };
    case "in_progress": return { label: "המשמרת מתבצעת", detail: "המשמרת מתבצעת", icon: "check" };
    case "registration_open": return { label: "נרשמת", detail: "ההרשמה פתוחה", icon: "clipboard" };
    case "awaiting_assignment": return { label: "נרשמת", detail: "ממתין לשיבוץ", icon: "clipboard" };
  }
}

/** Shortest delay until the next registration boundary (open or close) after the server's clock, or null. */
export function nextBoundaryMs(days: CalendarDay[], serverNow: string): number | null {
  const now = Date.parse(serverNow);
  let best: number | null = null;
  for (const d of days) {
    for (const iso of [d.opens_at, d.closes_at]) {
      const delta = Date.parse(iso) - now;
      if (delta > 0 && (best === null || delta < best)) best = delta;
    }
  }
  return best;
}
