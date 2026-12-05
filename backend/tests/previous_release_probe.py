"""Run by test_previous_release_compat.py in a separate process: the PREVIOUS release's app, against the current schema.

Usage: python previous_release_probe.py <path-to-previous-backend>. Prints one "CHECK name=value" line per result."""
import sys

sys.path.insert(0, sys.argv[1])
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402  (the previous release's app, because of sys.path)

PASSWORD_USER = "thu.youth@x.test"
PASSWORD = "test-password-123"
GOOGLE_ONLY = "compat.google.only@x.test"


def csrf(client):
    return {"X-CSRF-Token": client.get("/api/auth/csrf").json()["csrf"]}


c = TestClient(app, raise_server_exceptions=False)
r = c.post("/api/auth/login", json={"email": PASSWORD_USER, "password": PASSWORD}, headers=csrf(c))
print(f"CHECK password_login={r.status_code}")
print(f"CHECK session_me={c.get('/api/auth/me').status_code}")
g = TestClient(app, raise_server_exceptions=False)
r = g.post("/api/auth/login", json={"email": GOOGLE_ONLY, "password": "not-a-password-1"}, headers=csrf(g))
print(f"CHECK google_only_login={r.status_code}")
r = g.post("/api/auth/password/forgot", json={"email": GOOGLE_ONLY}, headers=csrf(g))
print(f"CHECK google_only_forgot={r.status_code}")
