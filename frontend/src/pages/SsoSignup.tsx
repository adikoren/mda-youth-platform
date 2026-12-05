import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, ApiError } from "../api";
import { useAuth } from "../auth";
import { WEEKDAYS } from "../he";
import { Shell, errorText } from "../ui";

// Second step of a Google registration: the identity is verified, the person chooses a weekday.
// The account is created pending, and a manager approves it, as for every other registration.
export function SsoSignup() {
  const { refresh } = useAuth();
  const nav = useNavigate();
  const [details, setDetails] = useState<{ email: string; full_name: string } | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [weekday, setWeekday] = useState("");
  const [phone, setPhone] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [accountExists, setAccountExists] = useState(false);

  useEffect(() => {
    api.get<{ email: string; full_name: string }>("/api/auth/sso/signup")
      .then(setDetails, (e) => setLoadError(errorText(e)));
  }, []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (weekday === "") { setError("בחרו יום"); return; }
    if (phone.trim().length < 7) { setError("נא להזין מספר טלפון"); return; }
    try {
      await api.post("/api/auth/sso/signup", { requested_weekday: Number(weekday), phone: phone.trim() });
      await refresh();
      nav("/pending", { replace: true });
    } catch (err) {
      setError(errorText(err));
      // The account exists already: the way forward is the password sign-in, then linking Google from the profile.
      setAccountExists(err instanceof ApiError && err.code === "account_exists");
    }
  }

  return (
    <Shell title="הרשמה עם Google">
      {loadError && (
        <div className="card">
          <div className="error" role="alert">{loadError}</div>
          <p><Link to="/login">חזרה להתחברות</Link></p>
        </div>
      )}
      {details && (
        <form className="card" onSubmit={submit}>
          <p>{details.full_name} · <span dir="ltr">{details.email}</span></p>
          <label className="field">
            יום מועדף
            <select value={weekday} onChange={(e) => setWeekday(e.target.value)} required>
              <option value="">בחרו יום</option>
              {WEEKDAYS.slice(0, 6).map((w, i) => <option key={i} value={i}>{w}</option>)}
            </select>
          </label>
          <label className="field">
            טלפון
            <input type="tel" dir="ltr" value={phone} required minLength={7} maxLength={32} onChange={(e) => setPhone(e.target.value)} />
          </label>
          <div className="muted">החשבון ייפתח לאחר אישור מנהל. היום והתפקיד ייקבעו בעת האישור.</div>
          {error && <div className="error" role="alert">{error}</div>}
          {accountExists && <p><Link to="/login">להתחברות עם מייל וסיסמה</Link></p>}
          <button className="btn primary">שליחה</button>
        </form>
      )}
    </Shell>
  );
}
