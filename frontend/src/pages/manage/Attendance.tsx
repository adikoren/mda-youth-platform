import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, type Level, type ShiftKind } from "../../api";
import { LEVEL, SHIFT, fmtDate, fmtDateTime } from "../../he";
import { LevelBadge, Loading, Shell, errorText, useLoad } from "../../ui";
import { PersonPicker } from "./Manage";

// Attendance confirmation (D-97). After a shift ends, the date's manager reviews the published schedule, marks the
// exceptions (לא הגיע/ה, מחליף/ה) and confirms everyone in one action. The published schedule is only the starting
// point: until confirmation, attendance is "ממתין לאישור" — not present and not absent. Only confirmed attendance
// updates "השתתפות מאושרת אחרונה". After 60 days the schedule is deleted and attendance can no longer be confirmed.

interface Pending { shift_id: string; day_id: string; date: string; weekday: number; kind: ShiftKind; scheduled: number;
  purge_at: string | null; days_left: number | null }
interface Listed { user_id: string; full_name: string; level: Level | null; role: "seat" | "operator" | "boarding" | null;
  status: "attended" | "absent" | null; removed_since_confirmation: boolean; added_since_confirmation: boolean }
interface Replacement { user_id: string; full_name: string; level: Level | null; replaces_user_id: string | null }
interface Review {
  shift: { id: string; kind: ShiftKind; date: string; day_id: string; ends_at: string };
  state: "not_ended" | "not_published" | "purged" | "pending" | "confirmed";
  revision: number; confirmed_at: string | null; confirmed_by: string | null; purge_at: string | null;
  scheduled: Listed[]; replacements: Replacement[];
}

const ROLE: Record<string, string> = { seat: "באמבולנס", operator: "מפעיל/ה", boarding: "בסדר עלייה" };

export function PendingAttendance() {
  const list = useLoad(() => api.get<Pending[]>("/api/manage/attendance/pending"));
  return (
    <Shell title="אישור נוכחות" back="/manage">
      <div className="notice">
        הסידור המפורסם הוא נקודת ההתחלה בלבד. עד לאישור, הנוכחות "ממתינה לאישור" ואינה נחשבת כהשתתפות.
        אחרי 60 יום הסידור נמחק ולא ניתן לאשר נוכחות בדיעבד.
      </div>
      {list.loading && <Loading />}
      {list.error && <Loading error={list.error} />}
      {list.data && list.data.length === 0 && <div className="card muted">אין משמרות שממתינות לאישור נוכחות.</div>}
      {list.data?.map((p) => (
        <Link key={p.shift_id} className="card row spread" to={`/manage/attendance/${p.shift_id}`}>
          <span><strong>{fmtDate(p.date)} · {SHIFT[p.kind]}</strong><br />
            <span className="muted">{p.scheduled} בסידור</span></span>
          {p.days_left !== null && (
            <span className={p.days_left <= 7 ? "badge late" : "badge"}>עוד {p.days_left} ימים לאישור</span>
          )}
        </Link>
      ))}
    </Shell>
  );
}

type Mark = "attended" | "absent";

export function AttendancePage() {
  const { shiftId } = useParams();
  const r = useLoad(() => api.get<Review>(`/api/manage/shifts/${shiftId}/attendance`), [shiftId]);
  const [marks, setMarks] = useState<Record<string, Mark>>({});
  const [extra, setExtra] = useState<Replacement[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Start from the stored confirmation, else from the published schedule (everyone present until marked otherwise).
  useEffect(() => {
    if (!r.data) return;
    setMarks(Object.fromEntries(r.data.scheduled.map((p) => [p.user_id, p.status ?? "attended"])));
    setExtra(r.data.replacements);
  }, [r.data]);

  if (!r.data) return <Shell title="אישור נוכחות" back="/manage/attendance">{r.error ? <Loading error={r.error} /> : <Loading />}</Shell>;
  const d = r.data;
  const title = `${fmtDate(d.shift.date)} · ${SHIFT[d.shift.kind]}`;
  const editable = d.state === "pending" || d.state === "confirmed";
  const absentees = d.scheduled.filter((p) => marks[p.user_id] === "absent");
  const listedIds = new Set([...d.scheduled.map((p) => p.user_id), ...extra.map((x) => x.user_id)]);

  async function submit() {
    setError(null);
    setSaved(null);
    setBusy(true);
    try {
      const entries = [
        ...d.scheduled.map((p) => ({ user_id: p.user_id, status: marks[p.user_id] ?? "attended" })),
        ...extra.map((x) => ({ user_id: x.user_id, status: "attended", replaces_user_id: x.replaces_user_id })),
      ];
      const res = await api.post<Review & { changed: boolean }>(`/api/manage/shifts/${shiftId}/attendance`,
        { expected_revision: d.revision, entries });
      r.setData(res);
      setSaved(res.changed ? "הנוכחות אושרה" : "לא היה שינוי. הנוכחות כבר אושרה כך");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Shell title="אישור נוכחות" back="/manage/attendance">
      <h2>{title}</h2>
      {d.state === "not_ended" && <div className="notice">אפשר לאשר נוכחות רק אחרי סיום המשמרת.</div>}
      {d.state === "not_published" && <div className="notice">אין סידור מפורסם למשמרת זו.</div>}
      {d.state === "purged" && (
        <div className="notice">הסידור של התאריך נמחק אחרי 60 יום. הנוכחות {d.confirmed_at ? "אושרה ונשמרה כהשתתפות מאושרת" : "לא אושרה, ולא נרשמה השתתפות"}.</div>
      )}
      {d.state === "pending" && (
        <div className="notice" role="status">
          ממתין לאישור. כולם מסומנים כנוכחים לפי הסידור — יש לסמן מי לא הגיע/ה ולהוסיף מחליפים, ואז לאשר.
          {d.purge_at && ` אפשר לאשר עד ${fmtDateTime(d.purge_at)}.`}
        </div>
      )}
      {d.state === "confirmed" && (
        <div className="notice" role="status">
          אושר {d.confirmed_at ? fmtDateTime(d.confirmed_at) : ""}{d.confirmed_by ? ` · ${d.confirmed_by}` : ""}. אפשר לתקן ולאשר שוב.
        </div>
      )}
      {error && <div className="error" role="alert">{error}</div>}
      {saved && <div className="notice" role="status">{saved}</div>}

      {editable && (
        <section className="card stack">
          <strong>בסידור ({d.scheduled.length})</strong>
          {d.scheduled.map((p) => (
            <div key={p.user_id} className="row spread">
              <span>
                {p.full_name} <LevelBadge level={p.level} />
                <br /><span className="muted">
                  {p.role ? ROLE[p.role] : "הוסר/ה מהסידור אחרי האישור"}
                  {p.added_since_confirmation && " · נוסף/ה לסידור אחרי האישור"}
                </span>
              </span>
              <span className="row" role="group" aria-label={`נוכחות ${p.full_name}`}>
                <button type="button" className={marks[p.user_id] === "attended" ? "btn small" : "btn small ghost"}
                        aria-pressed={marks[p.user_id] === "attended"}
                        onClick={() => {
                          setMarks({ ...marks, [p.user_id]: "attended" });
                          // A replacement can only stand in for someone absent.
                          setExtra(extra.map((y) => y.replaces_user_id === p.user_id ? { ...y, replaces_user_id: null } : y));
                        }}>הגיע/ה</button>
                <button type="button" className={marks[p.user_id] === "absent" ? "btn small" : "btn small ghost"}
                        aria-pressed={marks[p.user_id] === "absent"}
                        onClick={() => setMarks({ ...marks, [p.user_id]: "absent" })}>לא הגיע/ה</button>
              </span>
            </div>
          ))}
        </section>
      )}

      {editable && (
        <section className="card stack">
          <strong>מחליפים שהגיעו ולא היו בסידור ({extra.length})</strong>
          {extra.map((x) => (
            <div key={x.user_id} className="row spread">
              <span>{x.full_name} {x.level && <span className="muted">· {LEVEL[x.level]}</span>}</span>
              <select aria-label={`במקום מי ${x.full_name}`} value={x.replaces_user_id ?? ""}
                      onChange={(e) => setExtra(extra.map((y) => y.user_id === x.user_id
                        ? { ...y, replaces_user_id: e.target.value || null } : y))}>
                <option value="">בנוסף לסידור</option>
                {absentees.map((a) => <option key={a.user_id} value={a.user_id}>במקום {a.full_name}</option>)}
              </select>
              <button type="button" className="btn small ghost"
                      onClick={() => setExtra(extra.filter((y) => y.user_id !== x.user_id))}>הסרה</button>
            </div>
          ))}
          <PersonPicker label="הוספת מחליף/ה (חיפוש לפי שם)" onPick={(u) => {
            if (listedIds.has(u.id)) return;
            setExtra([...extra, { user_id: u.id, full_name: u.full_name, level: u.level, replaces_user_id: null }]);
          }} />
        </section>
      )}

      {editable && (
        <button type="button" className="btn primary block" disabled={busy} onClick={submit}>
          {d.state === "confirmed" ? "שמירת התיקון" : `אישור נוכחות (${d.scheduled.length - absentees.length + extra.length} הגיעו)`}
        </button>
      )}
    </Shell>
  );
}
