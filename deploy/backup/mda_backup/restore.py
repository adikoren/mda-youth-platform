"""Restore into a NEW, separately named database. Never restores over the production database.

Steps: download -> ciphertext SHA-256 -> age decryption (identity from a recovery location, never the
production host) -> plaintext SHA-256 -> table-of-contents check -> create database -> pg_restore ->
neutralise outbound channels -> replay erasure ledger -> verify -> remove plaintext.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import erasure, policy
from .config import PROD_CONFIG_DIR, Config
from .proc import CommandError, run
from .storage import RcloneStorage, sha256_file

TARGET = re.compile(r"^mda_restore_[a-z0-9_]{1,40}$")

# Run on the restored database before any application process starts. Nothing is sent to real people:
# queued messages are marked failed (never delivered), push subscriptions are dropped, sessions revoked.
NEUTRALISE_SQL = """
begin;
update notification_outbox
   set status = 'failed', last_error = 'restore: outbound suppressed', processed_at = now()
 where status = 'queued';
delete from push_subscriptions;
update sessions set revoked_at = coalesce(revoked_at, now());
commit;
"""

# Environment for any application process started on a restored database. Email and push are off,
# and the public base URL points at a reserved name so no link can lead to the real site.
RESTORE_ENV = {
    "MDA_EMAIL_MODE": "off",
    "MDA_EMAIL_CAPTURE_ALLOWED": "false",
    "MDA_PUSH_CHANNEL": "none",
    "MDA_PUBLIC_BASE_URL": "https://restore.invalid",
    "MDA_RESEND_API_KEY": "",
    "MDA_VAPID_PRIVATE_KEY_PATH": "",
    "MDA_VAPID_PUBLIC_KEY": "",
    "MDA_GOOGLE_CLIENT_ID": "",
    "MDA_GOOGLE_CLIENT_SECRET": "",
}


class RestoreError(Exception):
    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason = reason


@dataclass
class RestoreReport:
    manifest: str
    target_db: str
    alembic_version: str
    public_tables: int
    replayed_statements: int = 0
    notes: list[str] = field(default_factory=list)


def check_target(cfg: Config, target_db: str) -> None:
    if target_db == cfg.pg_database or not TARGET.match(target_db):
        raise RestoreError("target_name", "restore target must be a new database named mda_restore_<suffix>")


def check_identity_location(identity: Path, cfg: Config) -> None:
    """The decryption identity must not be on the production host."""
    resolved = identity.resolve()
    for forbidden in (PROD_CONFIG_DIR, cfg.recipients_file.parent, cfg.local_dir):
        try:
            resolved.relative_to(Path(forbidden).resolve())
        except ValueError:
            continue
        raise RestoreError("identity_location", "identity must not be stored on the production host")


def latest_manifest_key(storage: RcloneStorage, kind: str = "nightly") -> str:
    names = [o.name for o in storage.list_prefix(f"{policy.PREFIX['manifests']}{kind}")]
    if not names:
        raise RestoreError("no_manifest", f"no {kind} manifest found")
    return f"{policy.PREFIX['manifests']}{kind}/{max(names)}"


def _load_manifest(storage: RcloneStorage, key: str, work: Path) -> dict:
    local = work / "manifest.json"
    storage.download(key, local)
    manifest = json.loads(local.read_text(encoding="utf-8"))
    if manifest.get("schema") != 1:
        raise RestoreError("manifest_schema")
    return manifest


def restore_backup(
    cfg: Config,
    storage: RcloneStorage,
    manifest_key: str,
    identity: Path,
    target_db: str,
    *,
    ledger: list[dict] | None = None,
) -> RestoreReport:
    check_target(cfg, target_db)
    check_identity_location(identity, cfg)
    if not identity.is_file():
        raise RestoreError("identity_missing")
    work = cfg.work_dir / f"restore-{target_db}.work"
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        manifest = _load_manifest(storage, manifest_key, work)
        created = datetime.fromisoformat(manifest["created_at"])

        ct = work / "dump.age"
        if storage.download(manifest["dump"]["object"], ct) != manifest["dump"]["ciphertext_sha256"]:
            raise RestoreError("ciphertext_sha256", "downloaded backup does not match its manifest")

        plain = work / "dump.pgdump"
        run([cfg.age, "-d", "-i", str(identity), "-o", str(plain), str(ct)], env=cfg.env,
            timeout=cfg.command_timeout_seconds)
        plain_sha, plain_size = sha256_file(plain)
        if plain_sha != manifest["dump"]["plaintext_sha256"] or plain_size != manifest["dump"]["plaintext_bytes"]:
            raise RestoreError("plaintext_sha256", "decrypted dump does not match the manifest")

        toc = run([cfg.pg_restore, "--list", str(plain)], env=cfg.env, timeout=cfg.command_timeout_seconds)
        if sum(1 for ln in toc.stdout.decode(errors="replace").splitlines() if " TABLE DATA " in ln) != manifest[
            "toc_table_data"
        ]:
            raise RestoreError("toc_mismatch")

        run([cfg.psql, "-X", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", f'create database "{target_db}"'],
            env=cfg.env, timeout=300)
        try:
            run([cfg.pg_restore, "--no-owner", "--exit-on-error", "-d", target_db, str(plain)], env=cfg.env,
                timeout=cfg.command_timeout_seconds)
        except CommandError as exc:
            raise RestoreError("pg_restore", exc.detail) from exc

        run([cfg.psql, "-X", "-v", "ON_ERROR_STOP=1", "-d", target_db, "-c", NEUTRALISE_SQL], env=cfg.env,
            timeout=300)

        replay_sql = erasure.replay_sql(ledger or [], since=created)
        replayed = erasure.apply_to_database(cfg, target_db, replay_sql, work)

        version = run([cfg.psql, "-X", "-At", "-d", target_db, "-c",
                       "select coalesce((select version_num from alembic_version limit 1), '')"],
                      env=cfg.env, timeout=120).stdout.decode().strip()
        tables = int(run([cfg.psql, "-X", "-At", "-d", target_db, "-c",
                          "select count(*) from pg_tables where schemaname = 'public'"],
                         env=cfg.env, timeout=120).stdout.decode().strip() or 0)
        if version != manifest["alembic_version"] or tables != manifest["public_tables"]:
            raise RestoreError("verify_failed", "restored schema does not match the manifest")
        return RestoreReport(manifest_key, target_db, version, tables, replayed)
    except CommandError as exc:
        raise RestoreError("command_failed", f"{exc.tool}: {exc.detail}") from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)


def restore_environment(database_url: str) -> dict[str, str]:
    """Environment overrides for an application started on a restored database."""
    env = dict(RESTORE_ENV)
    env["MDA_DATABASE_URL"] = database_url
    return env


def report_json(report: RestoreReport) -> str:
    return json.dumps(report.__dict__, sort_keys=True)
