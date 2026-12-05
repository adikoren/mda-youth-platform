import { useState } from "react";
import { ApiError, api, type ShiftKind } from "../api";
import { SHIFT, fmtDate, fmtDateTime } from "../he";
import { errorText, useLoad } from "../ui";

// Notes on a volunteer's card (D-94). The server returns only what this reader may see: scheduling guidance for
// the volunteer's day manager, admins and (for Saturday candidates) the Saturday manager; sensitive notes for the
// day manager and admins only; a shared excerpt for the Saturday manager while the share is active; and the
// journal's existing mentor feedback ("הערה של חונך") with the journal's own permissions.

interface Person { id: string; name: string }
interface Share {
  id: string; shared_with: Person; shared_by: Person; excerpt: string | null; saturday: string | null;
  starts_at: string; ends_at: string; status: "active" | "expired" | "revoked" | "scheduled";
}
interface Note {
  id: string; kind: "guidance" | "sensitive"; content: string; version: number;
  created_by: Person; created_at: string; updated_by: Person; updated_at: string;
  valid_from?: string | null; valid_until?: string | null; active?: boolean; shares?: Share[];
}
interface Feedback {
  shift_id: string; date: string; shift: ShiftKind; strengths: string | null; improvements: string | null;
  strengths_none: boolean; improvements_none: boolean; by: Person | null; updated_at: string;
}
interface Card {
  can_write: boolean; guidance: Note[]; sensitive: Note[];
  shared_with_me: { share_id: string; text: string; is_excerpt: boolean; shared_by: Person; ends_at: string }[];
  mentor_feedback: Feedback[];
}

const SHARE_STATUS: Record<Share["status"], string> = {
  active: "פעיל", expired: "פג תוקף", revoked: "בוטל", scheduled: "יתחיל בהמשך",
};

function Byline({ n }: { n: Note }) {
  const edited = n.updated_at !== n.created_at;
  return (
    <span className="muted">
      {n.created_by.name} · {fmtDateTime(n.created_at)}
      {edited && ` · עודכן ע״י ${n.updated_by.name} · ${fmtDateTime(n.updated_at)}`}
    </span>
  );
}

function Validity({ n }: { n: Note }) {
  if (!n.valid_from && !n.valid_until) return <span className="muted">ללא הגבלת זמן</span>;
  return (
    <span className="muted">
      {n.valid_from ? `מ־${fmtDate(n.valid_from)}` : ""}{n.valid_from && n.valid_until ? " " : ""}
      {n.valid_until ? `עד ${fmtDate(n.valid_until)}` : ""}
    </span>
  );
}

function ShareForm({ userId, note, onDone }: { userId: string; note: Note; onDone: () => void }) {
  const targets = useLoad(() => api.get<{ items: Person[]; saturdays: { id: string; date: string }[] }>(
    `/api/people/${userId}/card/share-targets`), [userId]);
  const [to, setTo] = useState("");
  const [excerpt, setExcerpt] = useState("");
  const [mode, setMode] = useState<"saturday" | "period">("saturday");
  const [saturdayId, setSaturdayId] = useState("");
  const [from, setFrom] = useState("");
  const [until, setUntil] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const saturdays = targets.data?.saturdays ?? [];
  async function submit() {
    setErr(null);
    if (!to) return setErr("יש לבחור מנהל/ת שבת");
    try {
      await api.post(`/api/card-notes/${note.id}/shares`, {
        shared_with_id: to, excerpt: excerpt.trim() || null,
        ...(mode === "saturday" ? { activity_day_id: saturdayId || null } : { starts_on: from || null, ends_on: until || null }),
      });
      onDone();
    } catch (e) {
      setErr(errorText(e));
    }
  }
  return (
    <div className="stack">
      <select value={to} onChange={(e) => setTo(e.target.value)}>
        <option value="">שיתוף עם מנהל/ת השבת…</option>
        {(targets.data?.items ?? []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
      </select>
      <textarea rows={2} maxLength={2000} placeholder="קטע לשיתוף (ריק = כל ההערה). יש להעתיק מתוך טקסט ההערה"
        value={excerpt} onChange={(e) => setExcerpt(e.target.value)} />
      <div className="row">
        <label><input type="radio" checked={mode === "saturday"} onChange={() => setMode("saturday")} /> שבת אחת</label>
        <label><input type="radio" checked={mode === "period"} onChange={() => setMode("period")} /> תקופה</label>
      </div>
      {mode === "saturday" ? (
        saturdays.length > 0 ? (
          <select value={saturdayId} onChange={(e) => setSaturdayId(e.target.value)}>
            <option value="">בחירת שבת…</option>
            {saturdays.map((d) => <option key={d.id} value={d.id}>{fmtDate(d.date)}</option>)}
          </select>
        ) : <span className="muted">אין שבתות פתוחות לבחירה. אפשר לשתף לתקופה</span>
      ) : (
        <div className="row">
          <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} aria-label="מתאריך" />
          <input type="date" value={until} onChange={(e) => setUntil(e.target.value)} aria-label="עד תאריך" />
        </div>
      )}
      <span className="muted">השיתוף הוא עם מנהל/ת השבת בלבד. הוא לא מעביר את ההערה לסוכן השיבוץ.</span>
      {err && <span className="error">{err}</span>}
      <button className="btn small" onClick={submit}>שיתוף</button>
    </div>
  );
}

function NoteItem({ userId, n, canWrite, reload }: { userId: string; n: Note; canWrite: boolean; reload: () => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(n.content);
  const [validFrom, setValidFrom] = useState(n.valid_from ?? "");
  const [validUntil, setValidUntil] = useState(n.valid_until ?? "");
  const [sharing, setSharing] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  async function act(fn: () => Promise<unknown>) {
    setErr(null);
    try {
      await fn();
      setEditing(false);
      setSharing(false);
      reload();
    } catch (e) {
      setErr(errorText(e));
    }
  }
  return (
    <div className="stack note">
      {editing ? (
        <>
          <textarea rows={3} maxLength={2000} value={text} onChange={(e) => setText(e.target.value)} />
          {n.kind === "guidance" && (
            <div className="row">
              <input type="date" value={validFrom} onChange={(e) => setValidFrom(e.target.value)} aria-label="בתוקף מ־" />
              <input type="date" value={validUntil} onChange={(e) => setValidUntil(e.target.value)} aria-label="בתוקף עד" />
            </div>
          )}
          <div className="row">
            <button className="btn small" onClick={() => act(() => api.put(`/api/card-notes/${n.id}`, {
              version: n.version, content: text,
              ...(n.kind === "guidance" ? { valid_from: validFrom || null, valid_until: validUntil || null,
                clear_dates: !validFrom && !validUntil } : {}),
            }))}>שמירה</button>
            <button className="btn small ghost" onClick={() => setEditing(false)}>ביטול</button>
          </div>
        </>
      ) : (
        <>
          <span>{n.content}</span>
          {n.kind === "guidance" && (
            <span className="row">
              <strong>{n.active ? "בתוקף" : "לא בתוקף"}</strong>
              <Validity n={n} />
            </span>
          )}
          <Byline n={n} />
        </>
      )}
      {n.shares && n.shares.length > 0 && (
        <div className="stack">
          {n.shares.map((s) => (
            <span key={s.id} className="muted row">
              שותף עם {s.shared_with.name}{s.excerpt ? " (קטע)" : ""} ·{" "}
              {s.saturday ? `לשבת ${fmtDate(s.saturday)}` : `עד ${fmtDateTime(s.ends_at)}`} · ע״י {s.shared_by.name}
              {" · "}{SHARE_STATUS[s.status]}
              {canWrite && (s.status === "active" || s.status === "scheduled") && (
                <button className="btn small ghost" onClick={() => act(() => api.post(`/api/card-note-shares/${s.id}/revoke`))}>
                  ביטול שיתוף
                </button>
              )}
            </span>
          ))}
        </div>
      )}
      {canWrite && !editing && (
        <div className="row">
          <button className="btn small ghost" onClick={() => setEditing(true)}>עריכה</button>
          {n.kind === "sensitive" && (
            <button className="btn small ghost" onClick={() => setSharing(!sharing)}>שיתוף עם מנהל/ת השבת</button>
          )}
          <button className="btn small ghost" onClick={() => act(() => api.post(`/api/card-notes/${n.id}/archive`))}>
            העברה לארכיון
          </button>
        </div>
      )}
      {sharing && <ShareForm userId={userId} note={n} onDone={() => { setSharing(false); reload(); }} />}
      {err && <span className="error">{err}</span>}
    </div>
  );
}

function AddNote({ userId, onDone }: { userId: string; onDone: () => void }) {
  const [kind, setKind] = useState<"guidance" | "sensitive">("guidance");
  const [content, setContent] = useState("");
  const [validFrom, setValidFrom] = useState("");
  const [validUntil, setValidUntil] = useState("");
  const [practical, setPractical] = useState("");
  const [err, setErr] = useState<string | null>(null);
  async function submit() {
    setErr(null);
    if (!content.trim()) return setErr("יש לכתוב טקסט");
    try {
      await api.post(`/api/people/${userId}/card/notes`, {
        kind, content,
        ...(kind === "guidance" ? { valid_from: validFrom || null, valid_until: validUntil || null } : {}),
        ...(kind === "sensitive" && practical.trim() ? { scheduling_guidance: { content: practical } } : {}),
      });
      setContent(""); setPractical(""); setValidFrom(""); setValidUntil("");
      onDone();
    } catch (e) {
      setErr(errorText(e));
    }
  }
  return (
    <div className="stack">
      <strong>הוספת הערה</strong>
      <select value={kind} onChange={(e) => setKind(e.target.value as "guidance" | "sensitive")}>
        <option value="guidance">הנחיית שיבוץ</option>
        <option value="sensitive">הערה אישית רגישה</option>
      </select>
      <textarea rows={3} maxLength={2000} value={content} onChange={(e) => setContent(e.target.value)}
        placeholder={kind === "guidance" ? "למשל: עדיף לשבץ עם חונך/ת מנוסה" : "רקע אישי. גלוי רק למנהל/ת היום ולמנהלי המערכת"} />
      {kind === "guidance" ? (
        <div className="row">
          <input type="date" value={validFrom} onChange={(e) => setValidFrom(e.target.value)} aria-label="בתוקף מ־" />
          <input type="date" value={validUntil} onChange={(e) => setValidUntil(e.target.value)} aria-label="בתוקף עד" />
        </div>
      ) : (
        <>
          <textarea rows={2} maxLength={2000} value={practical} onChange={(e) => setPractical(e.target.value)}
            placeholder="הנחיית שיבוץ מעשית, בלי לפרט את הרקע (לא חובה)" />
          <span className="muted">הערה אישית לא נשלחת לסוכן השיבוץ. רק ההנחיה המעשית, אם נכתבה.</span>
        </>
      )}
      {err && <span className="error">{err}</span>}
      <button className="btn small" onClick={submit}>שמירה</button>
    </div>
  );
}

export function CardNotes({ userId }: { userId: string }) {
  const card = useLoad(() => api.get<Card>(`/api/people/${userId}/card`), [userId]);
  if (!card.data) {
    // 404: this reader may not see anything on the card; nothing to show.
    if (card.failure instanceof ApiError && card.failure.status === 404) return null;
    return card.error ? <section className="card"><span className="error">{card.error}</span></section> : null;
  }
  const c = card.data;
  const nothing = !c.can_write && c.guidance.length === 0 && c.shared_with_me.length === 0 && c.mentor_feedback.length === 0;
  if (nothing) return null;
  return (
    <>
      {(c.can_write || c.guidance.length > 0) && (
        <section className="card stack">
          <strong>הנחיות שיבוץ</strong>
          {c.guidance.length === 0 && <span className="muted">אין הנחיות</span>}
          {c.guidance.map((n) => <NoteItem key={n.id} userId={userId} n={n} canWrite={c.can_write} reload={card.reload} />)}
        </section>
      )}
      {c.can_write && (
        <section className="card stack">
          <strong>הערות אישיות</strong>
          {c.sensitive.length === 0 && <span className="muted">אין הערות</span>}
          {c.sensitive.map((n) => <NoteItem key={n.id} userId={userId} n={n} canWrite reload={card.reload} />)}
        </section>
      )}
      {c.shared_with_me.length > 0 && (
        <section className="card stack">
          <strong>שותף איתך</strong>
          {c.shared_with_me.map((s) => (
            <div key={s.share_id} className="stack note">
              <span>{s.text}</span>
              <span className="muted">
                {s.is_excerpt ? "קטע מתוך הערה · " : ""}שותף ע״י {s.shared_by.name} · עד {fmtDateTime(s.ends_at)}
              </span>
            </div>
          ))}
        </section>
      )}
      {c.mentor_feedback.length > 0 && (
        <section className="card stack">
          <strong>הערה של חונך</strong>
          {c.mentor_feedback.map((f) => (
            <div key={f.shift_id} className="stack note">
              <span className="muted">{fmtDate(f.date)} · {SHIFT[f.shift]}{f.by ? ` · ${f.by.name}` : ""}</span>
              <span>נקודות לשימור: {f.strengths_none ? "אין הערות" : f.strengths ?? "לא מולא"}</span>
              <span>נקודות לשיפור: {f.improvements_none ? "אין הערות" : f.improvements ?? "לא מולא"}</span>
            </div>
          ))}
        </section>
      )}
      {c.can_write && <section className="card"><AddNote userId={userId} onDone={card.reload} /></section>}
    </>
  );
}
