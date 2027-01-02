// Calendar-first home section: the personal calendar (default), the upcoming list (alternative), and the date sheet.
// Everything shown is the server's answer; this file only chooses tones, icons, labels and links.
import { useMemo, useState, type KeyboardEvent } from "react";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { addMonths, monthGrid, monthLabelHe, ymOf, type YearMonth } from "../../calendarDates";
import {
  LIFECYCLE_LABEL, cellHasInfo, cellTone, personalIcon, upcomingChip, type CalendarDay, type CalendarShift,
  type PersonalIcon, type UpcomingItem,
} from "../../calendarState";
import { SHIFT, WEEKDAYS, dayTitle, localToday } from "../../he";
import { Loading, TimeRange, errorText } from "../../ui";
import { useHomeData } from "./useHomeData";

const VIEW_KEY = "mda.home.view";
type View = "calendar" | "list";

function readView(): View {
  try {
    return localStorage.getItem(VIEW_KEY) === "list" ? "list" : "calendar";
  } catch {
    return "calendar";
  }
}

function saveView(v: View) {
  try {
    localStorage.setItem(VIEW_KEY, v);
  } catch {
    /* private mode: the choice lasts for this visit only */
  }
}

export const GENERAL_NOTICE = "ייתכנו שינויים בשיבוצים. במקרה של שינוי יישלח אליך עדכון.";

function Icon({ name }: { name: PersonalIcon }) {
  const d = { check: "M5 12.5l4.2 4.2L19 7", clipboard: "M9 4h6v3H9zM7 6h10v15H7zM9.5 11h5M9.5 14.5h5", x: "M6.5 6.5l11 11M17.5 6.5l-11 11" }[name];
  return (
    <svg className={`hc-icon hc-icon-${name}`} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d={d} />
    </svg>
  );
}

function ViewSwitch({ view, onChange }: { view: View; onChange: (v: View) => void }) {
  return (
    <div className="hc-switch" role="group" aria-label="תצוגה">
      <button type="button" aria-pressed={view === "calendar"} onClick={() => onChange("calendar")}>לוח שנה</button>
      <button type="button" aria-pressed={view === "list"} onClick={() => onChange("list")}>רשימה</button>
    </div>
  );
}

export function HomeCalendar() {
  const [view, setView] = useState<View>(readView);
  const [month, setMonth] = useState<YearMonth>(() => ymOf(localToday()));
  const [selected, setSelected] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const home = useHomeData(month);

  function choose(v: View) {
    setView(v);
    saveView(v);
  }

  async function cancelShift(shiftId: string) {
    if (!window.confirm("לבטל את השיבוץ למשמרת?")) return;
    setActionError(null);
    try {
      await api.post(`/api/shifts/${shiftId}/cancel`, {});
    } catch (e) {
      setActionError(errorText(e));
    }
    home.refresh();
  }

  const selectedDay = home.calendar?.days.find((d) => d.date === selected) ?? null;

  return (
    <section className="hc-root" aria-label="הלוח האישי">
      <ViewSwitch view={view} onChange={choose} />
      {home.stopped && <div className="error" role="alert">פג תוקף ההתחברות. היכנסו שוב כדי לראות את העדכונים.</div>}
      {home.stale && <div className="hc-stale" role="status">הנתונים עשויים להיות לא מעודכנים</div>}
      {!home.calendar && !home.upcoming && <Loading error={home.error} />}
      {actionError && <div className="error" role="alert">{actionError}</div>}

      {view === "list" && home.upcoming && (
        <MyShiftsList items={home.upcoming.items} onCancel={cancelShift} />
      )}

      {view === "calendar" && home.calendar && (
        <>
          <CalendarPanel
            days={home.calendar.days}
            month={month}
            onMonth={(m) => { setMonth(m); setSelected(null); }}
            selected={selected}
            onSelect={setSelected}
            today={localToday()}
          />
          {selectedDay && (
            <DateSheet
              day={selectedDay}
              stale={home.stale}
              onClose={() => setSelected(null)}
              onCancel={cancelShift}
            />
          )}
        </>
      )}
    </section>
  );
}

function CalendarPanel({ days, month, onMonth, selected, onSelect, today }: {
  days: CalendarDay[];
  month: YearMonth;
  onMonth: (m: YearMonth) => void;
  selected: string | null;
  onSelect: (iso: string) => void;
  today: string;
}) {
  const byDate = useMemo(() => new Map(days.map((d) => [d.date, d])), [days]);
  const rows = useMemo(() => monthGrid(month), [month]);

  // Arrow keys move between dates; Home/End go to the start and end of the week; PageUp/PageDown change month.
  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const cells = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>("button.hc-cell"));
    const idx = cells.indexOf(document.activeElement as HTMLButtonElement);
    const step: Record<string, number> = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: 7, ArrowUp: -7 };
    if (e.key in step && idx >= 0) {
      const next = cells[Math.max(0, Math.min(cells.length - 1, idx + step[e.key]))];
      next?.focus();
      e.preventDefault();
    } else if (e.key === "PageDown" || e.key === "PageUp") {
      onMonth(addMonths(month, e.key === "PageDown" ? 1 : -1));
      e.preventDefault();
    }
  }

  return (
    <div className="hc-cal">
      <div className="hc-head">
        <button type="button" className="btn small ghost" aria-label="חודש קודם" onClick={() => onMonth(addMonths(month, -1))}>‹</button>
        <strong aria-live="polite">{monthLabelHe(month)}</strong>
        <button type="button" className="btn small ghost" aria-label="חודש הבא" onClick={() => onMonth(addMonths(month, 1))}>›</button>
        <button type="button" className="btn small" onClick={() => { onMonth(ymOf(today)); onSelect(today); }}>היום</button>
      </div>
      <div className="hc-weekdays" aria-hidden="true">
        {WEEKDAYS.map((w) => <span key={w}>{w.slice(0, 1)}</span>)}
      </div>
      <div className="hc-grid" role="group" aria-label={monthLabelHe(month)} onKeyDown={onKeyDown}>
        {rows.flat().map((iso, i) => {
          if (!iso) return <span key={`e${i}`} className="hc-cell hc-outside" aria-hidden="true" />;
          const day = byDate.get(iso);
          const num = Number(iso.slice(8));
          const isToday = iso === today;
          if (!cellHasInfo(day)) {
            return <span key={iso} className="hc-cell hc-plain" aria-label={`${num}`}>{num}</span>;
          }
          const tone = cellTone(day!.lifecycle);
          const icon = personalIcon(day!.personal);
          const label = [`${num}`, LIFECYCLE_LABEL[day!.lifecycle], icon?.label, isToday ? "היום" : null]
            .filter(Boolean).join(", ");
          return (
            <button
              key={iso}
              type="button"
              className={`hc-cell tone-${tone}${isToday ? " is-today" : ""}`}
              aria-pressed={selected === iso}
              aria-label={label}
              onClick={() => onSelect(iso)}
            >
              <span className="hc-num">{num}</span>
              {icon && <Icon name={icon.icon} />}
            </button>
          );
        })}
      </div>
      <ul className="hc-legend" aria-label="מקרא">
        <li><span className="hc-swatch tone-published" aria-hidden="true" />פורסם (לא מציין שיבוץ אישי)</li>
        <li><span className="hc-swatch tone-open" aria-hidden="true" />{LIFECYCLE_LABEL.open}</li>
        <li><span className="hc-swatch tone-awaiting" aria-hidden="true" />{LIFECYCLE_LABEL.closed_awaiting}</li>
        <li><span className="hc-swatch tone-not-open" aria-hidden="true" />{LIFECYCLE_LABEL.not_open}</li>
        <li><Icon name="check" /> שובצת</li>
        <li><Icon name="clipboard" /> נרשמת</li>
        <li><Icon name="x" /> לא שובצת</li>
      </ul>
    </div>
  );
}

function shiftLine(s: CalendarShift, day: CalendarDay): string {
  if (day.personal === "outcome_unavailable") return "פרטי השיבוץ לא זמינים עוד";
  if (s.assignment) return s.state === "started" ? "המשמרת מתבצעת" : `שובצת · אמבולנס ${s.assignment.ambulance}`;
  if (s.boarding) return "שובצת · סדר עלייה";
  if (s.registration?.cancelled_at) return "בוטל";
  if (s.registration?.available) {
    if (day.publication.published) return "לא שובצת";
    return day.window === "open" ? "נרשמת · ההרשמה פתוחה" : "נרשמת · ממתין לשיבוץ";
  }
  if (day.publication.published) return "לא נרשמת";
  return day.window === "not_open" ? "ההרשמה טרם נפתחה" : "לא נרשמת";
}

function DateSheet({ day, stale, onClose, onCancel }: {
  day: CalendarDay;
  stale: boolean;
  onClose: () => void;
  onCancel: (shiftId: string) => void;
}) {
  const registerLabel = day.window === "open" ? "עדכון הרשמה" : "לפרטים";
  return (
    <section
      className="hc-sheet"
      role="dialog"
      aria-modal="true"
      aria-labelledby="hc-sheet-title"
      onKeyDown={(e) => { if (e.key === "Escape") onClose(); }}
    >
      <div className="hc-sheet-head">
        <h3 id="hc-sheet-title" tabIndex={-1}>{`יום ${WEEKDAYS[day.weekday]} ${day.date.split("-").reverse().join(".")}`}</h3>
        <button type="button" className="btn small ghost" onClick={onClose} aria-label="סגירה">✕</button>
      </div>
      <p className="muted">{LIFECYCLE_LABEL[day.lifecycle]}</p>
      {day.shifts.map((s) => (
        <div key={s.shift_id} className="hc-sheet-shift">
          <strong>משמרת {SHIFT[s.kind as keyof typeof SHIFT]}</strong>
          <span className="muted"><TimeRange from={s.starts_at} to={s.ends_at} /> · {shiftLine(s, day)}</span>
          {s.can_cancel && (
            <button type="button" className="btn small ghost" onClick={() => onCancel(s.shift_id)}>ביטול שיבוץ</button>
          )}
        </div>
      ))}
      <div className="hc-actions">
        {day.links.register && (day.window === "open" || day.window === "closed_late_allowed" || day.window === "not_open") && (
          <Link className="btn primary small" to={`/register/${day.activity_day_id}`} aria-label={`${registerLabel} ${dayTitle(day)}`}>
            {registerLabel}
          </Link>
        )}
        {day.links.schedule && (
          <Link className="btn small" to={`/schedule/${day.activity_day_id}`} aria-label={`לצפייה בסידור ${dayTitle(day)}`}>
            לצפייה בסידור
          </Link>
        )}
      </div>
      {stale && <p className="muted" role="status">הנתונים עשויים להיות לא מעודכנים</p>}
    </section>
  );
}

export function MyShiftsList({ items, onCancel }: { items: UpcomingItem[]; onCancel: (shiftId: string) => void }) {
  return (
    <div className="hc-list">
      <h3 className="section-title">המשמרות שלי</h3>
      <p className="muted">{GENERAL_NOTICE}</p>
      {items.length === 0 && <div className="empty">מתי המשמרת הבאה שלך? מתגעגעים אליך בתחנה ❤️</div>}
      {items.map((it) => {
        const chip = upcomingChip(it.status);
        return (
          <article key={`${it.activity_day_id}-${it.shift_id}`} className="hc-card">
            <div className="hc-info">
              <strong>{dayTitle(it)}</strong>
              <span className="muted">משמרת {SHIFT[it.shift_kind]} · <TimeRange from={it.starts_at} to={it.ends_at} /></span>
              {it.arrival_time && <span className="muted">הגעה {it.arrival_time}</span>}
            </div>
            <div className="hc-status">
              <span className={`hc-chip hc-chip-${it.status}`}>
                {chip.icon && <Icon name={chip.icon} />}
                {chip.label}
              </span>
              <span className="muted">{chip.detail}</span>
              <span className="hc-actions">
                {it.links.schedule && it.status !== "registration_open" && it.status !== "awaiting_assignment" && (
                  <Link className="btn small" to={`/schedule/${it.activity_day_id}`} aria-label={`לצפייה בסידור ${dayTitle(it)}`}>לצפייה בסידור</Link>
                )}
                {it.links.register && (it.status === "registration_open" || it.status === "awaiting_assignment") && (
                  <Link className="btn small" to={`/register/${it.activity_day_id}`} aria-label={`עדכון הרשמה ${dayTitle(it)}`}>עדכון הרשמה</Link>
                )}
                {it.cancellable && (
                  <button type="button" className="btn small ghost" onClick={() => onCancel(it.shift_id)}>ביטול שיבוץ</button>
                )}
              </span>
            </div>
          </article>
        );
      })}
    </div>
  );
}
