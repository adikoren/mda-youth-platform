import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { Shell, errorText } from "../ui";

// Shown after a Google sign-in whose verified address belongs to an existing password account. Nothing changes
// unless the person confirms; confirming makes Google the only way to sign in to that account.
export function SwitchGoogle() {
  const { refresh } = useAuth();
  const nav = useNavigate();
  const [details, setDetails] = useState<{ email: string; full_name: string } | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.get<{ email: string; full_name: string }>("/api/auth/google/switch")
      .then(setDetails, (e) => setLoadError(errorText(e)));
  }, []);

  async function confirm() {
    setBusy(true);
    try {
      await api.post("/api/auth/google/switch/confirm");
      await refresh();
      nav("/", { replace: true });
    } catch (e) {
      setLoadError(errorText(e));
      setBusy(false);
    }
  }

  async function decline() {
    setBusy(true);
    try { await api.post("/api/auth/google/switch/decline"); } finally { nav("/login", { replace: true }); }
  }

  return (
    <Shell title="מעבר להתחברות עם Google">
      {loadError && (
        <div className="card">
          <div className="error" role="alert">{loadError}</div>
          <p><Link to="/login">חזרה להתחברות</Link></p>
        </div>
      )}
      {details && (
        <div className="card stack">
          <p>כבר יש חשבון עם הכתובת <span dir="ltr">{details.email}</span> ({details.full_name}).</p>
          <p><strong>להעביר את החשבון להתחברות עם Google בלבד?</strong></p>
          <p className="muted">הסיסמה תוסר מהחשבון, ותתחברו מכאן והלאה רק עם Google. החיבור הפעיל בכל שאר המכשירים ייסגר.
            אם תאבדו גישה לחשבון Google, יוכל מנהל לשלוח לכם קישור לאיפוס סיסמה.</p>
          <button className="btn primary" disabled={busy} onClick={confirm}>כן, מעבר להתחברות עם Google</button>
          <button className="btn" disabled={busy} onClick={decline}>לא, אמשיך עם מייל וסיסמה</button>
        </div>
      )}
    </Shell>
  );
}
