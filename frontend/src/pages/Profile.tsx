import { useState } from "react";
import { useParams } from "react-router-dom";
import { api, type ShiftKind } from "../api";
import { LEVEL, SHIFT, fmtDate } from "../he";
import { LevelBadge, Loading, Shell, WhatsAppLink, errorText, useLoad } from "../ui";
import { CardNotes } from "./CardNotes";

// Personal profile. The server decides who may see it (self, Admin, Youth Manager, or a Day Manager for people
// on a date they manage); anyone else gets "לא נמצא". Back returns to the page the user came from.
interface Profile {
  id: string;
  full_name: string;
  level: "trainee" | "youth" | "mentor" | null;
  home_weekday: number | null;
  home_weekday_name: string | null;
  phone: string | null;
  // Managers only (D-97). Last confirmed participation comes from attendance the date's manager confirmed (or a
  // manual correction); a published seat is never participation. The lists below cover the last 60 days only.
  late_cancellations?: DatedShift[];
  boarding_only?: DatedShift[];
  last_confirmed_participation?: string | null;
  attendance_pending?: number;
  participation_correction?: { at: string; by: string | null; reason: string | null };
  can_correct_participation?: boolean;
  progress?: { ride_count: number; last_ride_date: string | null };
}

interface DatedShift {
  date: string;
  shift: ShiftKind;
}

function DatedList({ title, items }: { title: string; items: DatedShift[] }) {
  if (items.length === 0) return null;
  return (
    <div className="stack">
      <strong>{title}</strong>
      {items.map((i) => (
        <span key={`${i.date}-${i.shift}`} className="muted">{fmtDate(i.date)} · {SHIFT[i.shift]}</span>
      ))}
    </div>
  );
}

// Manual correction of the last confirmed participation (D-97): the volunteer's home-day manager or an admin,
// with a reason. It replaces the value; it does not bring back an earlier date whose records were deleted.
function ParticipationCorrection({ userId, onSaved }: { userId: string; onSaved: () => void }) {
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");
  const [none, setNone] = useState(false);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (!open) {
    return <button type="button" className="btn small ghost" onClick={() => setOpen(true)}>תיקון השתתפות אחרונה</button>;
  }
  async function save() {
    setError(null);
    setBusy(true);
    try {
      await api.post(`/api/people/${userId}/participation-correction`,
        { last_participation: none ? null : value || null, reason });
      setOpen(false);
      onSaved();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="stack">
      <span className="muted">התיקון מחליף את התאריך הנוכחי. תאריך קודם שהרשומות שלו נמחקו (60 יום) לא משוחזר.</span>
      <label className="field">תאריך השתתפות אחרונה
        <input type="date" value={value} disabled={none} onChange={(e) => setValue(e.target.value)} />
      </label>
      <label className="field"><input type="checkbox" checked={none} onChange={(e) => setNone(e.target.checked)} /> אין השתתפות מאושרת</label>
      <label className="field">סיבה (חובה)
        <input value={reason} maxLength={300} onChange={(e) => setReason(e.target.value)} />
      </label>
      {error && <div className="error" role="alert">{error}</div>}
      <div className="row">
        <button type="button" className="btn small" disabled={busy || !reason.trim() || (!none && !value)} onClick={save}>שמירה</button>
        <button type="button" className="btn small ghost" onClick={() => setOpen(false)}>ביטול</button>
      </div>
    </div>
  );
}

export function ProfilePage() {
  const { userId } = useParams();
  const p = useLoad(() => api.get<Profile>(`/api/people/${userId}`), [userId]);
  if (!p.data) {
    // A Saturday manager may see a note shared with them without seeing the profile itself (D-94).
    return (
      <Shell title="פרופיל" back="/">
        {p.loading ? <Loading /> : <CardNotes userId={userId!} />}
        {!p.loading && p.error && <Loading error={p.error} />}
      </Shell>
    );
  }
  const d = p.data;
  return (
    <Shell title={d.full_name} back="/">
      <section className="card stack">
        <div className="row spread">
          <strong className="name">{d.full_name}</strong>
          <LevelBadge level={d.level} />
        </div>
        <span className="muted">רמה: {d.level ? LEVEL[d.level] : "ללא רמה"}</span>
        <span className="muted">{d.home_weekday_name ? `יום קבוע: ${d.home_weekday_name}` : "ללא יום קבוע"}</span>
        {d.phone && (
          <div className="row">
            <span dir="ltr">{d.phone}</span>
            <WhatsAppLink phone={d.phone} name={d.full_name} />
          </div>
        )}
        {d.last_confirmed_participation !== undefined && (
          <span className="muted">
            {d.last_confirmed_participation
              ? `השתתפות מאושרת אחרונה: ${fmtDate(d.last_confirmed_participation)}`
              : "אין השתתפות מאושרת"}
            {!!d.attendance_pending && ` · ${d.attendance_pending} משמרות ממתינות לאישור נוכחות`}
          </span>
        )}
        {d.participation_correction && (
          <span className="muted">
            תוקן ידנית {fmtDate(d.participation_correction.at.slice(0, 10))}
            {d.participation_correction.by && ` · ${d.participation_correction.by}`}
            {d.participation_correction.reason && ` · ${d.participation_correction.reason}`}
          </span>
        )}
        {d.progress && (
          <span className="muted">
            מספר מקרים: {d.progress.ride_count}
            {d.progress.last_ride_date && ` · מקרה אחרון: ${fmtDate(d.progress.last_ride_date)}`}
          </span>
        )}
        {d.can_correct_participation && <ParticipationCorrection userId={d.id} onSaved={p.reload} />}
        <DatedList title="ביטל/ה לאחר פרסום (60 הימים האחרונים)" items={d.late_cancellations ?? []} />
        <DatedList title="בסדר עלייה ללא שיבוץ (60 הימים האחרונים)" items={d.boarding_only ?? []} />
      </section>
      <CardNotes userId={d.id} />
    </Shell>
  );
}
