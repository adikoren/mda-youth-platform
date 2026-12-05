// Data for the calendar-first home: the visible month and the upcoming list, kept fresh while the page is open.
//
// Refresh rules (design review §14):
//  - visible page: poll every 15 s; hidden page: no polling; return to the page refreshes at once;
//  - window focus, network reconnect, the service worker's push message, and registration boundaries also refresh;
//  - at most one request in flight; a trigger during a request queues one follow-up;
//  - a response is applied only if it is newer than the last applied one (sequence guard);
//  - polling uses the background header, so it never extends the session;
//  - after repeated failures the data is kept but marked stale.
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "../../api";
import { nextBoundaryMs, type CalendarResponse, type UpcomingResponse } from "../../calendarState";
import { monthRange, type YearMonth } from "../../calendarDates";

export const POLL_MS = 15_000;
const BACKOFF_MS = [15_000, 30_000, 60_000, 120_000];
const FOCUS_MIN_GAP_MS = 5_000;

export interface HomeData {
  calendar: CalendarResponse | null;
  upcoming: UpcomingResponse | null;
  stale: boolean;
  lastOk: Date | null;
  error: string | null;
  refresh: () => void;
  stopped: boolean; // true after a 401/403 on a polling request: the user must sign in again
}

export function useHomeData(month: YearMonth): HomeData {
  const [calendar, setCalendar] = useState<CalendarResponse | null>(null);
  const [upcoming, setUpcoming] = useState<UpcomingResponse | null>(null);
  const [failures, setFailures] = useState(0);
  const [lastOk, setLastOk] = useState<Date | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [stopped, setStopped] = useState(false);

  const inFlight = useRef(false);
  const queued = useRef(false);
  const seq = useRef(0);
  const appliedSeq = useRef(0);
  const monthRef = useRef(month);
  monthRef.current = month;
  const lastStart = useRef(0);
  const timer = useRef<number | null>(null);
  const boundaryTimer = useRef<number | null>(null);

  const runOnce = useCallback(async (background: boolean) => {
    const mine = ++seq.current;
    const { from, to } = monthRange(monthRef.current);
    try {
      const [cal, up] = await Promise.all([
        api.get<CalendarResponse>(`/api/me/calendar?from=${from}&to=${to}`, background),
        api.get<UpcomingResponse>("/api/me/shifts", background),
      ]);
      if (mine > appliedSeq.current) {       // never let an older answer overwrite a newer one
        appliedSeq.current = mine;
        setCalendar(cal);
        setUpcoming(up);
        setFailures(0);
        setError(null);
        setLastOk(new Date());
      }
    } catch (e) {
      if (e instanceof ApiError && (e.status === 401 || e.status === 403) && background) setStopped(true);
      setFailures((n) => n + 1);
      setError(e instanceof ApiError ? e.message : "אירעה שגיאה");
    }
  }, []);

  const refresh = useCallback(async (background = false) => {
    if (inFlight.current) {
      queued.current = true;                  // one follow-up after the current request
      return;
    }
    inFlight.current = true;
    lastStart.current = Date.now();
    try {
      await runOnce(background);
    } finally {
      inFlight.current = false;
      if (queued.current) {
        queued.current = false;
        void refresh(background);
      }
    }
  }, [runOnce]);

  // Refresh when the visible month changes, and once on mount.
  useEffect(() => {
    void refresh(false);
  }, [month.year, month.month, refresh]);

  // Polling: chained timeouts with backoff, only while the page is visible and the session is still valid.
  useEffect(() => {
    let cancelled = false;
    const schedule = () => {
      if (cancelled || stopped) return;
      const delay = failures === 0 ? POLL_MS : BACKOFF_MS[Math.min(failures - 1, BACKOFF_MS.length - 1)];
      timer.current = window.setTimeout(async () => {
        if (document.visibilityState === "visible") await refresh(true);
        schedule();
      }, delay);
    };
    schedule();
    return () => {
      cancelled = true;
      if (timer.current !== null) window.clearTimeout(timer.current);
    };
  }, [failures, refresh, stopped]);

  // Return to the page, focus, reconnect, and the service worker's push message.
  useEffect(() => {
    const onVisible = () => { if (document.visibilityState === "visible") void refresh(false); };
    const onFocus = () => { if (Date.now() - lastStart.current > FOCUS_MIN_GAP_MS) void refresh(false); };
    const onOnline = () => void refresh(false);
    const onMessage = (ev: MessageEvent) => {
      if (ev.data && ev.data.type === "mda:refresh") void refresh(false);
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onFocus);
    window.addEventListener("online", onOnline);
    navigator.serviceWorker?.addEventListener("message", onMessage);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("online", onOnline);
      navigator.serviceWorker?.removeEventListener("message", onMessage);
    };
  }, [refresh]);

  // Registration boundaries: refresh at the next opening or closing instant the server reported.
  useEffect(() => {
    if (boundaryTimer.current !== null) window.clearTimeout(boundaryTimer.current);
    if (!calendar) return;
    const ms = nextBoundaryMs(calendar.days, calendar.server_now);
    if (ms === null) return;
    boundaryTimer.current = window.setTimeout(() => void refresh(false), Math.min(ms + 1000, 2_000_000_000));
    return () => { if (boundaryTimer.current !== null) window.clearTimeout(boundaryTimer.current); };
  }, [calendar, refresh]);

  return {
    calendar,
    upcoming,
    stale: failures >= 2,
    lastOk,
    error,
    refresh: () => void refresh(false),
    stopped,
  };
}
