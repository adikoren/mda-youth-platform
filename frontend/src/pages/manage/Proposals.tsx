import { useCallback, useEffect, useState } from "react";
import { api, type ShiftKind } from "../../api";
import { SHIFT, fmtDateTime } from "../../he";
import { errorText } from "../../ui";

// Scheduling proposals on the board (D-92, D-93, D-95, D-96). "הצעה לסידור" fills free places only; "תיקון" may
// change existing seats within the date's shifts. Nothing is written until "החלה על הטיוטה", and nothing reaches
// volunteers until the board's own "פרסום". Every decision carries its explanation: "כלל" for an outcome of code,
// "הסוכן" for the agent's reasoned preference (checked against the run's facts). Guidance the viewer may not read is
// removed by the server before it gets here.

interface Fact { ref: string; label: string; value: unknown; about?: string | null; guidance?: boolean }
interface Explanation {
  subject: string | null; shift: ShiftKind; decision: string; source: "rule" | "agent"; codes: string[];
  facts: Fact[]; text: string | null; uncertain?: boolean; slot_key: string | null; limitation: string | null;
}
interface Change { op: string; user_id: string; shift: ShiftKind; slot_key?: string; from_slot_key?: string;
  to_slot_key?: string; position?: number; scope?: string; source?: string; reason?: string }
interface Crew { slot_key: string; ordinal: number; capacity: number; status: string; before: string[]; after: string[] }
interface ShiftOut {
  kind: ShiftKind; crews: Crew[]; placements: { slot_key: string; user_id: string; source: string }[];
  excluded: { user_id: string; code: string; pair?: string; message: string }[];
  unfilled: { slot_key: string; places: number }[]; unfilled_message: string | null; eligible: string[];
}
interface Payload {
  kind: "fill" | "repair"; shifts: ShiftOut[]; changes: Change[]; explanations: Explanation[];
  warnings: { slot_key: string; message: string }[]; flags: { message: string; user_id?: string }[];
  conflicts: { user_id: string; message: string }[]; boarding_after: string[];
  boarding: { user_id: string }[]; boarding_additions: { user_id: string }[];
  people: Record<string, { name: string; level: string | null }>;
  agent: { status: string; message?: string; notes_for_manager?: string[] };
  repair?: { local: number; broader: number; nothing_to_do: boolean };
}
interface Proposal {
  id: string; kind: "fill" | "repair"; status: string; revision: number; parent_id: string | null;
  created_at: string; circumstances: string | null; feedback: string | null; locks: Lock[];
  stale?: boolean; changed?: { part: string; message: string }[]; errors: { message: string }[];
  proposal?: Payload | null; reason_labels?: Record<string, string>;
  diff_from_parent?: { added: Change[]; removed: Change[] };
  // D-103: versions built by the agent's review run (LangGraph, paused for the manager's decision).
  review?: { in_loop: boolean; waiting: boolean; round: number; max_rounds: number;
    decision: { decision: string; final?: boolean } | null };
}
type Mark = "keep" | "reject";
const markKey = (shift: string, user: string, slot?: string | null, boarding?: boolean) =>
  `${shift}|${user}|${boarding ? "boarding" : slot ?? ""}`;

// The manager's mark on one proposed seat or boarding entry, in the agent's review loop: "keep" becomes a lock for
// the next round, "reject" is excluded (that person in that ambulance, or on the boarding order). Both are data for
// the next round, never card notes.
function MarkPick({ value, onChange, label }: { value?: Mark; onChange: (m?: Mark) => void; label: string }) {
  return (
    <span className="row" role="group" aria-label={`סימון ${label}`}>
      <button type="button" className={value === "keep" ? "btn small" : "btn small ghost"} aria-pressed={value === "keep"}
              onClick={() => onChange(value === "keep" ? undefined : "keep")}>להשאיר</button>
      <button type="button" className={value === "reject" ? "btn small" : "btn small ghost"} aria-pressed={value === "reject"}
              onClick={() => onChange(value === "reject" ? undefined : "reject")}>לדחות</button>
    </span>
  );
}
interface Lock { user_id: string; shift: ShiftKind; slot_key?: string; boarding?: boolean }

const STATUS: Record<string, string> = {
  queued: "בתור לבנייה", running: "בבנייה", ready: "מוכנה לבדיקה", failed: "נכשלה", applied: "הוחלה על הטיוטה",
  discarded: "בוטלה", superseded: "הוחלפה בגרסה חדשה",
};
const OP: Record<string, string> = {
  add: "שיבוץ", remove: "הסרה", move: "העברה", boarding_add: "הוספה לסדר העלייה", boarding_remove: "הוצאה מסדר העלייה",
};

function value(v: unknown): string {
  if (Array.isArray(v)) return String(v.length);
  if (v && typeof v === "object") return Object.values(v as Record<string, unknown>).join(", ");
  return v === "unknown" ? "לא ידוע" : String(v);
}

function Why({ e, labels }: { e: Explanation; labels: Record<string, string> }) {
  return (
    <div className="muted why">
      <span className="badge">{e.source === "agent" ? "הסוכן" : "כלל"}</span>{" "}
      {e.codes.map((c) => labels[c] ?? c).join(" · ")}
      {e.uncertain && <span className="badge late"> לא חד־משמעי</span>}
      {e.facts.length > 0 && (
        <span> ({e.facts.map((f) => `${f.label}: ${value(f.value)}`).join("; ")})</span>
      )}
      {e.text && <div>{e.text}</div>}
      {e.limitation && <div>{e.limitation}</div>}
    </div>
  );
}

// The manager's own selection for one shift (POST /proposals/{id}/choices): a new version, every hard rule checked by the
// server. Locked seats and locked boarding entries stay and are not part of the choice; evening trainees go to the
// boarding order and take places by D-88. A stale proposal is refused by the server (build a new one instead).
function ManualChoice({ s, lockedIds, name, busy, onSave }: {
  s: ShiftOut; lockedIds: Set<string>; name: (u: string) => string; busy: boolean;
  onSave: (userIds: string[]) => void;
}) {
  const current = s.placements.filter((x) => !lockedIds.has(x.user_id)).map((x) => x.user_id);
  const [picked, setPicked] = useState<string[]>(current);
  const free = s.crews.filter((c) => c.status === "active").reduce((n, c) => n + Math.max(0, c.capacity - c.before.length), 0)
    - s.placements.filter((x) => lockedIds.has(x.user_id) && x.source === "locked").length;
  const options = s.eligible.filter((u) => !lockedIds.has(u));
  const changed = JSON.stringify([...picked].sort()) !== JSON.stringify([...current].sort());
  if (options.length === 0) return null;
  return (
    <details>
      <summary>בחירה ידנית ({SHIFT[s.kind]})</summary>
      <span className="muted">
        בחירה מתוך המועמדים למקומות הפנויים ({free}). נשמרת כגרסה חדשה של ההצעה; שיבוצים נעולים נשארים.
        חניכים בערב נכנסים לסדר העלייה ומקבלים מקום לפי הסדר.
      </span>
      {options.map((u) => (
        <label key={u} className="person">
          <input type="checkbox" checked={picked.includes(u)}
                 onChange={(e) => setPicked(e.target.checked ? [...picked, u] : picked.filter((x) => x !== u))} />
          <span>{name(u)}</span>
        </label>
      ))}
      <button className="btn small" disabled={busy || !changed} onClick={() => onSave(picked)}>
        שמירת הבחירה כגרסה חדשה ({picked.length})
      </button>
    </details>
  );
}

export function ProposalsPanel({ dayId, onApplied }: { dayId: string; onApplied: () => Promise<void> | void }) {
  const [items, setItems] = useState<Proposal[]>([]);
  const [current, setCurrent] = useState<Proposal | null>(null);
  const [circumstances, setCircumstances] = useState("");
  const [feedback, setFeedback] = useState("");
  const [locks, setLocks] = useState<Lock[]>([]);
  const [marks, setMarks] = useState<Record<string, Mark>>({});
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async (selectId?: string) => {
    try {
      const list = (await api.get<{ items: Proposal[] }>(`/api/manage/days/${dayId}/proposals`, true)).items;
      setItems(list);
      const pick = selectId ?? list.find((p) => p.status !== "superseded" && p.status !== "discarded")?.id;
      setCurrent(pick ? await api.get<Proposal>(`/api/manage/proposals/${pick}`, true) : null);
    } catch (e) {
      setError(errorText(e));
    }
  }, [dayId]);
  useEffect(() => { load(); }, [load]);

  // Building happens in the worker: poll while queued or running.
  const pending = current && (current.status === "queued" || current.status === "running");
  useEffect(() => {
    if (!pending) return;
    const t = window.setTimeout(() => load(current!.id), 2000);
    return () => window.clearTimeout(t);
  }, [pending, current, load]);
  useEffect(() => { setLocks(current?.locks ?? []); setFeedback(""); setMarks({}); }, [current?.id]); // eslint-disable-line
  useEffect(() => { if (current && !pending) setNote((n) => (n && n.includes("בבנייה") ? null : n)); }, [current, pending]);

  // `returnsProposal`: the action answers with a proposal (a new one or a new version), which is then shown. Other
  // actions (an exception approval, for example) answer with their own object and keep the current proposal.
  async function run(fn: () => Promise<{ id?: string } | unknown>, ok?: string, returnsProposal = true) {
    setError(null); setNote(null); setBusy(true);
    try {
      const r = (await fn()) as { id?: string };
      if (ok) setNote(ok);
      await load(returnsProposal && r && typeof r === "object" && "id" in r ? r.id : current?.id);
    } catch (e) {
      setError(errorText(e));
      await load(current?.id);
    } finally {
      setBusy(false);
    }
  }

  const p = current?.proposal;
  const labels = current?.reason_labels ?? {};
  const name = (u: string) => p?.people[u]?.name ?? "מתנדב/ת";
  const why = (u: string | null, shift: ShiftKind, decisions: string[]) =>
    (p?.explanations ?? []).filter((e) => e.subject === u && e.shift === shift && decisions.includes(e.decision));
  const isLocked = (l: Lock) => locks.some((x) => x.user_id === l.user_id && x.shift === l.shift &&
    (x.slot_key ?? null) === (l.slot_key ?? null) && !!x.boarding === !!l.boarding);
  const toggle = (l: Lock) => setLocks(isLocked(l) ? locks.filter((x) => !(x.user_id === l.user_id &&
    x.shift === l.shift && !!x.boarding === !!l.boarding)) : [...locks, l]);
  const editable = current?.status === "ready";
  // In the agent's review loop (D-103) the manager approves or rejects with marks; revise/lock is for other versions.
  const inLoop = !!current?.review?.waiting && editable && !current?.stale;
  const lastRound = !!current?.review && current.review.round >= current.review.max_rounds;
  const setMark = (k: string, m?: Mark) => setMarks((prev) => {
    const next = { ...prev };
    if (m) next[k] = m; else delete next[k];
    return next;
  });

  return (
    <section className="card stack proposal">
      <strong>הצעה לסידור</strong>
      <span className="muted">
        "הצעה לסידור" ממלאת רק מקומות פנויים ושומרת כל שיבוץ קיים וכל סדר עלייה. "תיקון" יכול להציע שינוי בשיבוצים
        קיימים (למשל אחרי ביטול). שום דבר לא נכתב עד ההחלה על הטיוטה, ושום דבר לא מגיע למתנדבים עד הפרסום.
      </span>
      <label className="field">
        נסיבות לסבב הזה (לא חובה)
        <textarea rows={2} maxLength={2000} value={circumstances} onChange={(e) => setCircumstances(e.target.value)}
          placeholder="למשל: אמבולנס 2 יוצא מוקדם. מידע בלבד, לא גובר על כללים" />
      </label>
      <div className="row">
        <button className="btn primary small" disabled={busy} onClick={() => run(
          () => api.post(`/api/manage/days/${dayId}/proposals`, { circumstances: circumstances.trim() || null }),
          "ההצעה בבנייה")}>הצעה לסידור</button>
        <button className="btn small" disabled={busy} onClick={() => run(
          () => api.post(`/api/manage/days/${dayId}/repairs`, { circumstances: circumstances.trim() || null, locks: [] }),
          "התיקון בבנייה")}>תיקון הסידור</button>
      </div>
      {error && <div className="error">{error}</div>}
      {note && !error && <div className="ok">{note}</div>}

      {items.length > 1 && (
        <label className="field">
          גרסאות
          <select value={current?.id ?? ""} onChange={(e) => load(e.target.value)}>
            {items.map((x) => (
              <option key={x.id} value={x.id}>
                {x.kind === "repair" ? "תיקון" : "הצעה"} · גרסה {x.revision} · {STATUS[x.status] ?? x.status} · {fmtDateTime(x.created_at)}
              </option>
            ))}
          </select>
        </label>
      )}

      {current && (
        <div className="stack">
          <div className="row spread">
            <strong>{current.kind === "repair" ? "תיקון" : "הצעה"} · גרסה {current.revision}</strong>
            <span className="badge">{STATUS[current.status] ?? current.status}</span>
          </div>
          {pending && <span className="muted" role="status">בונה את ההצעה…</span>}
          {current.status === "failed" && current.errors.map((e, i) => <div key={i} className="error">{e.message}</div>)}
          {current.circumstances && <span className="muted">נסיבות: {current.circumstances}</span>}
          {current.feedback && <span className="muted">משוב לגרסה זו: {current.feedback}</span>}
          {current.review?.in_loop && current.review.waiting && (
            <div className="notice" role="status">
              סבב {current.review.round} מתוך {current.review.max_rounds} · ממתין לאישורך: לאשר, או לדחות עם סימונים והערה לסבב הבא
            </div>
          )}
          {current.review?.decision?.final && (
            <div className="notice" role="status">
              הסוכן סיים {current.review.max_rounds} סבבים בלי אישור. אפשר להשלים בבחירה ידנית, להחיל את הגרסה כפי שהיא או לערוך בלוח.
            </div>
          )}
          {current.stale && (
            <div className="notice">
              הנתונים השתנו מאז שההצעה נבנתה: {current.changed?.map((c) => c.message).join(", ")}. אי אפשר להחיל אותה;
              יש לבנות הצעה חדשה.
            </div>
          )}
          {p && p.agent.status === "failed" && (
            <div className="notice">
              {p.agent.message}.{" "}
              {p.shifts.some((s) => s.unfilled_message && s.unfilled.length > 0 && s.eligible.length > 0 &&
                (p.explanations ?? []).some((e) => e.shift === s.kind && e.codes.includes("vacancy_agent_unavailable")))
                ? "מקומות שהיו עליהם כמה מועמדים נשארו פנויים לבחירתך."
                : (p.explanations ?? []).some((e) => e.codes.includes("manager_choice"))
                  ? "המקומות מולאו לפי הבחירה שלך; הנחיות ההתאמה מהכרטיס לא הופעלו על ידי הסוכן."
                  : "המקומות מולאו בלי הסוכן; הנחיות ההתאמה מהכרטיס לא הופעלו."}
            </div>
          )}
          {p?.agent.notes_for_manager?.map((n, i) => <span key={i} className="muted">הערת הסוכן: {n}</span>)}
          {p?.repair?.nothing_to_do && <div className="ok">לא נמצא מה לתקן.</div>}
          {p?.conflicts.map((c, i) => <div key={i} className="error">{name(c.user_id)}: {c.message}</div>)}
          {p?.flags.map((f, i) => <div key={i} className="notice">{f.user_id ? `${name(f.user_id)}: ` : ""}{f.message}</div>)}

          {current.diff_from_parent && (current.diff_from_parent.added.length + current.diff_from_parent.removed.length > 0) && (
            <details>
              <summary>שינויים מהגרסה הקודמת</summary>
              {current.diff_from_parent.added.map((c, i) => <div key={`a${i}`} className="muted">+ {OP[c.op]} · {name(c.user_id)} · {SHIFT[c.shift]}</div>)}
              {current.diff_from_parent.removed.map((c, i) => <div key={`r${i}`} className="muted">− {OP[c.op]} · {name(c.user_id)} · {SHIFT[c.shift]}</div>)}
            </details>
          )}

          {p?.shifts.map((s) => (
            <div key={s.kind} className="stack">
              <h3>{SHIFT[s.kind]}</h3>
              {s.crews.filter((c) => c.status === "active" && (c.before.length || c.after.length || c.capacity)).map((c) => {
                const added = c.after.filter((u) => !c.before.includes(u));
                const removed = c.before.filter((u) => !c.after.includes(u));
                const kept = c.after.filter((u) => c.before.includes(u));
                const warn = p.warnings.find((w) => w.slot_key === c.slot_key);
                return (
                  <div key={c.slot_key} className="slot">
                    <div className="row spread">
                      <strong>אמבולנס {c.ordinal}</strong>
                      <span className="muted">{c.after.length}/{c.capacity}</span>
                    </div>
                    {warn && <div className="notice">{warn.message}</div>}
                    {kept.map((u) => (
                      <div key={u} className="person">
                        <span>{name(u)}</span>
                        {p.kind === "repair" && editable && (
                          <label className="muted"><input type="checkbox" checked={isLocked({ user_id: u, shift: s.kind, slot_key: c.slot_key })}
                            onChange={() => toggle({ user_id: u, shift: s.kind, slot_key: c.slot_key })} /> נעילה</label>
                        )}
                      </div>
                    ))}
                    {added.map((u) => (
                      <div key={u} className="stack">
                        <div className="person">
                          <span className="badge youth">+</span> <strong>{name(u)}</strong>
                          {inLoop ? (
                            <MarkPick label={name(u)} value={marks[markKey(s.kind, u, c.slot_key)]}
                              onChange={(m) => setMark(markKey(s.kind, u, c.slot_key), m)} />
                          ) : editable && (
                            <label className="muted"><input type="checkbox" checked={isLocked({ user_id: u, shift: s.kind, slot_key: c.slot_key })}
                              onChange={() => toggle({ user_id: u, shift: s.kind, slot_key: c.slot_key })} /> נעילה</label>
                          )}
                        </div>
                        {why(u, s.kind, ["assigned", "moved", "boarding"]).map((e, i) => <Why key={i} e={e} labels={labels} />)}
                      </div>
                    ))}
                    {removed.map((u) => (
                      <div key={u} className="stack">
                        <div className="person"><span className="badge late">−</span> <s>{name(u)}</s></div>
                        {why(u, s.kind, ["removed", "moved"]).map((e, i) => <Why key={i} e={e} labels={labels} />)}
                      </div>
                    ))}
                  </div>
                );
              })}
              {s.unfilled.length > 0 && (
                <div className="notice">
                  {s.unfilled.reduce((n, u) => n + u.places, 0)} מקומות פנויים. {s.unfilled_message}
                </div>
              )}
              {(() => {
                const left = (p.explanations ?? []).filter((e) => e.shift === s.kind && e.decision === "not_assigned" && e.subject);
                if (left.length === 0) return null;
                return (
                  <details>
                    <summary>לא שובצו ({left.length})</summary>
                    {left.map((e, i) => (
                      <div key={i} className="stack"><span>{name(e.subject!)}</span><Why e={e} labels={labels} /></div>
                    ))}
                  </details>
                );
              })()}
              {editable && !current.stale && p.kind === "fill" && (
                <ManualChoice key={`${current.id}-${s.kind}`} s={s} name={name} busy={busy}
                  lockedIds={new Set([...s.placements.filter((x) => x.source === "locked").map((x) => x.user_id),
                    ...(current.locks ?? []).filter((l) => l.boarding && l.shift === s.kind).map((l) => l.user_id)])}
                  onSave={(userIds) => run(() => api.post(`/api/manage/proposals/${current.id}/choices`,
                    { shift: s.kind, user_ids: userIds }), "נשמרה גרסה חדשה עם הבחירה שלך")} />
              )}
              {s.excluded.length > 0 && (
                <details>
                  <summary>לא יכולים להשתבץ ({s.excluded.length})</summary>
                  {s.excluded.map((x) => (
                    <div key={x.user_id} className="person">
                      <span>{name(x.user_id)} · {x.message}</span>
                      {x.code === "double_shift_needs_approval" && x.pair && (
                        <button className="btn small ghost" onClick={() => window.confirm(
                          `לאשר חריגה ל${name(x.user_id)} ביום זה? האישור נרשם ונבדק שוב בפרסום.`) && run(
                          () => api.post(`/api/manage/days/${dayId}/exceptions`, { user_id: x.user_id, pair: x.pair }),
                          "החריגה אושרה. יש לבנות הצעה חדשה כדי לכלול אותה", false)}>אישור חריגה</button>
                      )}
                    </div>
                  ))}
                </details>
              )}
            </div>
          ))}

          {p && (p.boarding_additions.length > 0 || p.changes.some((c) => c.op === "boarding_remove")) && (
            <div className="stack">
              <strong>סדר עלייה אחרי ההחלה</strong>
              {p.boarding_after.map((u, i) => {
                const isNew = p.boarding_additions.some((b) => b.user_id === u);
                return (
                  <div key={u} className="stack">
                    <div className="person">
                      <span className="muted">{i + 1}.</span>
                      {isNew ? <><span className="badge youth">+</span> <strong>{name(u)}</strong></> : <span>{name(u)}</span>}
                      {isNew && inLoop && (
                        <MarkPick label={name(u)} value={marks[markKey("evening", u, null, true)]}
                          onChange={(m) => setMark(markKey("evening", u, null, true), m)} />
                      )}
                      {isNew && editable && !inLoop && p.kind === "fill" && (
                        <label className="muted"><input type="checkbox" checked={isLocked({ user_id: u, shift: "evening", boarding: true })}
                          onChange={() => toggle({ user_id: u, shift: "evening", boarding: true })} /> נעילה</label>
                      )}
                    </div>
                    {isNew && why(u, "evening", ["boarding"]).map((e, j) => <Why key={j} e={e} labels={labels} />)}
                  </div>
                );
              })}
              {p.changes.filter((c) => c.op === "boarding_remove").map((c) => (
                <div key={c.user_id} className="person"><span className="badge late">−</span> <s>{name(c.user_id)}</s></div>
              ))}
            </div>
          )}

          {inLoop && (
            <div className="stack">
              <label className="field">
                הערה לסבב הבא (לסוכן, לסבב הזה בלבד, לא נשמרת בכרטיס)
                <textarea rows={2} maxLength={2000} value={feedback} onChange={(e) => setFeedback(e.target.value)} />
              </label>
              <span className="muted">
                {Object.keys(marks).length > 0
                  ? `${Object.values(marks).filter((m) => m === "keep").length} להשאיר, ${Object.values(marks).filter((m) => m === "reject").length} לדחות`
                  : "אפשר לסמן שיבוצים להשאיר או לדחות. הסימונים וההערה ישמשו את הסוכן בסבב הבא"}
              </span>
              <div className="row">
                <button className="btn primary small" disabled={busy} onClick={() => window.confirm(
                  "לאשר את ההצעה? היא תוחל על הטיוטה; הסידור המפורסם לא ישתנה עד לחיצה על פרסום.") && run(async () => {
                  await api.post(`/api/manage/proposals/${current.id}/review`, { decision: "approve" });
                  await onApplied();
                  return { id: current.id };
                }, "ההצעה אושרה והוחלה על הטיוטה. הפרסום נפרד")}>אישור והחלה על הטיוטה</button>
                <button className="btn small" disabled={busy} onClick={() => run(
                  () => api.post(`/api/manage/proposals/${current.id}/review`, {
                    decision: "reject", comment: feedback.trim() || null,
                    marks: Object.entries(marks).map(([k, mark]) => {
                      const [shift, user_id, where] = k.split("|");
                      return where === "boarding" ? { user_id, shift, boarding: true, mark } : { user_id, shift, slot_key: where, mark };
                    }),
                  }),
                  lastRound ? "ההצעה נדחתה. סבבי הסוכן הסתיימו" : "ההצעה נדחתה. הסבב הבא בבנייה")}>
                  {lastRound ? "דחייה סופית (ללא סבב נוסף)" : "דחייה ובקשת סבב נוסף"}
                </button>
                <button className="btn small ghost" disabled={busy} onClick={() => run(
                  () => api.post(`/api/manage/proposals/${current.id}/discard`), "ההצעה בוטלה")}>ביטול ההצעה</button>
              </div>
            </div>
          )}
          {editable && !current.stale && !inLoop && (
            <div className="stack">
              <label className="field">
                משוב לגרסה מתוקנת (לסבב הזה בלבד, לא נשמר בכרטיס)
                <textarea rows={2} maxLength={2000} value={feedback} onChange={(e) => setFeedback(e.target.value)} />
              </label>
              <span className="muted">{locks.length > 0 ? `${locks.length} שיבוצים נעולים לא ישתנו בגרסה הבאה` : "אפשר לנעול שיבוצים שאסור לשנות"}</span>
              <div className="row">
                <button className="btn small" disabled={busy} onClick={() => run(
                  () => api.post(`/api/manage/proposals/${current.id}/revise`, { feedback: feedback.trim() || null, locks }),
                  "גרסה מתוקנת בבנייה")}>בקשת גרסה מתוקנת</button>
                <button className="btn primary small" disabled={busy} onClick={() => window.confirm(
                  "להחיל את ההצעה על הטיוטה? הסידור המפורסם לא ישתנה עד לחיצה על פרסום.") && run(async () => {
                  await api.post(`/api/manage/proposals/${current.id}/apply`);
                  await onApplied();
                  return { id: current.id };
                }, "הוחל על הטיוטה. הפרסום נפרד")}>החלה על הטיוטה</button>
                <button className="btn small ghost" disabled={busy} onClick={() => run(
                  () => api.post(`/api/manage/proposals/${current.id}/discard`), "ההצעה בוטלה")}>ביטול ההצעה</button>
              </div>
            </div>
          )}
          {editable && current.stale && (
            <button className="btn small" disabled={busy} onClick={() => run(
              () => api.post(`/api/manage/days/${dayId}/${current.kind === "repair" ? "repairs" : "proposals"}`,
                current.kind === "repair" ? { circumstances: current.circumstances, locks: [] } : { circumstances: current.circumstances }),
              "הצעה חדשה בבנייה")}>בנייה מחדש</button>
          )}
        </div>
      )}
    </section>
  );
}
