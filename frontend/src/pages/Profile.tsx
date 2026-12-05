import { useParams } from "react-router-dom";
import { api, type ShiftKind } from "../api";
import { LEVEL, SHIFT, fmtDate } from "../he";
import { LevelBadge, Loading, Shell, WhatsAppLink, useLoad } from "../ui";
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
  // Managers only: published participation the volunteer cancelled, and boarding places without an ambulance.
  late_cancellations?: DatedShift[];
  boarding_only?: DatedShift[];
  last_shift_date?: string | null;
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
        {d.last_shift_date !== undefined && (
          <span className="muted">
            {d.last_shift_date ? `משמרת אחרונה: ${fmtDate(d.last_shift_date)}` : "עדיין לא שובץ/ה במשמרת"}
          </span>
        )}
        {d.progress && (
          <span className="muted">
            נסיעות: {d.progress.ride_count}
            {d.progress.last_ride_date && ` · נסיעה אחרונה: ${fmtDate(d.progress.last_ride_date)}`}
          </span>
        )}
        <DatedList title="ביטל/ה לאחר פרסום" items={d.late_cancellations ?? []} />
        <DatedList title="בסדר עלייה ללא שיבוץ" items={d.boarding_only ?? []} />
      </section>
      <CardNotes userId={d.id} />
    </Shell>
  );
}
