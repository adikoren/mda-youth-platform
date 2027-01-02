"""Erasure ledger: a minimal, append-only record of personal-data removals, kept OUTSIDE the database.

Why it exists: restoring an older backup brings back accounts and records that were deleted or
deactivated after that backup was taken. Replaying the ledger entries made since the backup's
creation puts those removals back before anyone uses the restored data.

Rules:
- Entries carry only an operation, a subject UUID, a time and a reason code. No names, no text.
- Each entry is its own object (`ledger/<time>-<op>-<id>.json`), so writes never overwrite.
- Only the operations in ALLOWED are replayed. Replay never sets anything back to active.
- The application must write the ledger entry BEFORE it changes the database (see the design doc).
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import policy
from .proc import run
from .storage import RcloneStorage

# Each operation maps to a fixed statement. The subject is validated as a UUID before it is written.
ALLOWED: dict[str, str] = {
    "deactivate_user": "update users set status = 'inactive' where id = '{subject}'::uuid;",
    "revoke_sessions_for_user": (
        "update sessions set revoked_at = coalesce(revoked_at, now()) where user_id = '{subject}'::uuid;"
    ),
    "delete_push_subscriptions_for_user": "delete from push_subscriptions where user_id = '{subject}'::uuid;",
}
REASON = re.compile(r"^[a-z0-9_]{3,40}$")


class LedgerError(Exception):
    pass


def make_entry(op: str, subject: str, reason: str, at: datetime | None = None) -> dict:
    if op not in ALLOWED:
        raise LedgerError(f"operation not allowed: {op}")
    try:
        subject_uuid = str(uuid.UUID(subject))
    except ValueError as exc:
        raise LedgerError("subject must be a UUID") from exc
    if not REASON.match(reason):
        raise LedgerError("reason must be a short code")
    when = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return {"schema": 1, "at": when.isoformat(), "op": op, "subject": subject_uuid, "reason": reason}


def object_key(entry: dict) -> str:
    stamp = datetime.fromisoformat(entry["at"]).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{policy.PREFIX['ledger']}{stamp}-{entry['op']}-{uuid.uuid4().hex[:12]}.json"


def write_entry(storage: RcloneStorage, entry: dict, work_dir: Path) -> str:
    """Store one ledger entry. Raises if the write cannot be confirmed; the caller must then not
    change the database."""
    work_dir.mkdir(parents=True, exist_ok=True)
    key = object_key(entry)
    local = work_dir / "ledger-entry.json"
    local.write_text(json.dumps(entry, sort_keys=True), encoding="utf-8")
    try:
        storage.put_file(local, key)
        if storage.size_of(key) != local.stat().st_size:
            raise LedgerError("ledger entry not confirmed by read-back")
    finally:
        local.unlink(missing_ok=True)
    return key


def read_entries(storage: RcloneStorage, work_dir: Path) -> list[dict]:
    work_dir.mkdir(parents=True, exist_ok=True)
    entries: list[dict] = []
    for obj in storage.list_prefix(policy.PREFIX["ledger"].rstrip("/")):
        local = work_dir / "ledger-read.json"
        storage.download(f"{policy.PREFIX['ledger']}{obj.name}", local)
        entries.append(json.loads(local.read_text(encoding="utf-8")))
        local.unlink(missing_ok=True)
    entries.sort(key=lambda e: (e["at"], e["op"], e["subject"]))
    return entries


def replay_sql(entries: list[dict], since: datetime) -> str:
    """SQL that re-applies removals made at or after `since` (the backup's creation time)."""
    statements: list[str] = []
    for entry in entries:
        if entry.get("schema") != 1 or entry.get("op") not in ALLOWED:
            raise LedgerError(f"unsupported ledger entry {entry.get('op')!r}")
        when = datetime.fromisoformat(entry["at"])
        if when < since:
            continue
        subject = str(uuid.UUID(entry["subject"]))  # re-validated: only canonical UUID text reaches SQL
        statements.append(ALLOWED[entry["op"]].format(subject=subject))
    if not statements:
        return ""
    return "begin;\n" + "\n".join(statements) + "\ncommit;\n"


def apply_to_database(cfg, target_db: str, sql: str, work_dir: Path) -> int:
    if not sql:
        return 0
    work_dir.mkdir(parents=True, exist_ok=True)
    script = work_dir / "erasure-replay.sql"
    script.write_text(sql, encoding="utf-8")
    try:
        run([cfg.psql, "-X", "-v", "ON_ERROR_STOP=1", "-d", target_db, "-f", str(script)], env=cfg.env,
            timeout=cfg.command_timeout_seconds)
    finally:
        script.unlink(missing_ok=True)
    return sql.count(";") - 2  # statements between begin and commit
