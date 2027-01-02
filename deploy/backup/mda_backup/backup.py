"""Backup pipeline: dump -> structure check -> SHA-256 -> age -> verified upload -> manifest (last).

Guarantees and where they come from:
- Plaintext exists only under cfg.work_dir (tmpfs in production) and is removed in `finally`; a
  startup sweep removes leftovers from a run that was killed.
- Only one run at a time (exclusive flock on cfg.lock_file).
- A backup is complete only when its manifest exists. Restore and monitoring read manifests only.
- Every upload is read back and compared by size and SHA-256 before the manifest is written.
- Object names are unique per attempt, so a locked object is never overwritten.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from . import policy
from .config import Config, ConfigError, check_no_identity_on_server, check_recipients
from .proc import CommandError, run
from .storage import CredentialsError, RcloneStorage, StorageError, sha256_file

SCHEMA = 1
KINDS = ("nightly", "ondemand")


class BackupError(Exception):
    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason = reason


class LockBusy(Exception):
    pass


@dataclass(frozen=True)
class BackupResult:
    name: str
    kind: str
    manifest_key: str
    dump_key: str
    roles_key: str
    ciphertext_sha256: str
    ciphertext_bytes: int


def slug(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return cleaned[:40]


@contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    """Non-blocking exclusive lock. A second run fails fast with LockBusy instead of queueing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = path.open("a+")
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockBusy(str(path)) from exc
        yield
    finally:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def sweep_work_dir(work_dir: Path) -> list[str]:
    """Remove plaintext left behind by a killed run. Returns the names removed (for the log)."""
    removed: list[str] = []
    if not work_dir.exists():
        return removed
    for entry in work_dir.iterdir():
        removed.append(entry.name)
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)
    return removed


def _check_space(cfg: Config) -> None:
    free = shutil.disk_usage(cfg.work_dir).free
    if free < cfg.min_free_bytes:
        raise BackupError("low_disk", f"free space {free} below {cfg.min_free_bytes}")


def _dump(cfg: Config, dump_path: Path) -> dict:
    run(
        [cfg.pg_dump, "-Fc", "-Z", "6", "--file", str(dump_path), cfg.pg_database],
        env=cfg.env,
        timeout=cfg.command_timeout_seconds,
    )
    toc = run([cfg.pg_restore, "--list", str(dump_path)], env=cfg.env, timeout=cfg.command_timeout_seconds)
    table_data = sum(1 for line in toc.stdout.decode(errors="replace").splitlines() if " TABLE DATA " in line)
    counted = run(
        [cfg.psql, "-X", "-At", "-d", cfg.pg_database, "-c",
         "select count(*) from pg_tables where schemaname = 'public'"],
        env=cfg.env,
        timeout=120,
    )
    public_tables = int(counted.stdout.decode().strip() or 0)
    if table_data != public_tables:
        raise BackupError("toc_mismatch", f"dump has {table_data} table entries, database has {public_tables}")
    version = run(
        [cfg.psql, "-X", "-At", "-d", cfg.pg_database, "-c",
         "select coalesce((select version_num from alembic_version limit 1), '')"],
        env=cfg.env,
        timeout=120,
    ).stdout.decode().strip()
    return {"public_tables": public_tables, "toc_table_data": table_data, "alembic_version": version}


def _encrypt(cfg: Config, plain: Path, out: Path) -> tuple[str, int]:
    run([cfg.age, "-R", str(cfg.recipients_file), "-o", str(out), str(plain)], env=cfg.env,
        timeout=cfg.command_timeout_seconds)
    return sha256_file(out)


def _upload_verified(
    cfg: Config,
    storage: RcloneStorage,
    local: Path,
    base_key: str,
    expected_sha: str,
    expected_size: int,
    sleep: Callable[[float], None],
) -> str:
    """Upload and read back. Each attempt uses a new object name, so no locked object is overwritten."""
    last = "no attempt"
    for attempt in range(1, cfg.upload_attempts + 1):
        key = base_key if attempt == 1 else f"{base_key}.r{attempt}"
        try:
            storage.put_file(local, key)
            size = storage.size_of(key)
            if size != expected_size:
                last = f"size {size} != {expected_size}"
            else:
                remote_sha, _ = storage.remote_sha256(key)
                if remote_sha == expected_sha:
                    return key
                last = "sha256 mismatch on read-back"
        except StorageError as exc:
            last = str(exc)
        if attempt < cfg.upload_attempts:
            sleep(cfg.backoff_seconds * attempt)
    raise BackupError("upload_failed", f"{base_key}: {last}")


def _write_status(cfg: Config, result: str, reason: str, now: datetime) -> None:
    cfg.local_dir.mkdir(parents=True, exist_ok=True)
    tmp = cfg.local_dir / "status.json.tmp"
    tmp.write_text(json.dumps({"result": result, "reason": reason, "at": now.isoformat()}), encoding="utf-8")
    os.replace(tmp, cfg.local_dir / "status.json")


def _prune_local(cfg: Config, now: datetime) -> list[str]:
    removed: list[str] = []
    cutoff = now.timestamp() - cfg.local_keep_days * 86400
    for path in cfg.local_dir.glob("*.age"):
        if path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)
            removed.append(path.name)
    return removed


def run_backup(
    cfg: Config,
    storage: RcloneStorage,
    kind: str,
    label: str = "",
    *,
    now: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> BackupResult:
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind}")
    now = now or datetime.now(timezone.utc)
    recipients = check_recipients(cfg.recipients_file)  # raises ConfigError on a private key or none
    check_no_identity_on_server([cfg.recipients_file.parent])
    _ensure_private_dir(cfg.work_dir)
    _ensure_private_dir(cfg.local_dir)
    with exclusive_lock(cfg.lock_file):
        sweep_work_dir(cfg.work_dir)
        try:
            storage.check()
        except CredentialsError:
            _write_status(cfg, "failed", "credentials", now)
            raise
        name = f"{kind}-{now.strftime('%Y%m%dT%H%M%SZ')}" + (f"-{slug(label)}" if label else "")
        work = cfg.work_dir / f"{name}.work"
        work.mkdir(mode=0o700)
        created: list[Path] = []
        try:
            _check_space(cfg)
            dump_plain = work / "db.dump"
            roles_plain = work / "roles.sql"
            info = _dump(cfg, dump_plain)
            run([cfg.pg_dumpall, "--roles-only", "--file", str(roles_plain)], env=cfg.env,
                timeout=cfg.command_timeout_seconds)
            plain_sha, plain_size = sha256_file(dump_plain)

            dump_ct = cfg.local_dir / f"{name}.dump.age"
            created.append(dump_ct)
            ct_sha, ct_size = _encrypt(cfg, dump_plain, dump_ct)
            roles_ct = cfg.local_dir / f"{name}.roles.sql.age"
            created.append(roles_ct)
            roles_sha, roles_size = _encrypt(cfg, roles_plain, roles_ct)
            # Plaintext is no longer needed once both ciphertexts exist.
            shutil.rmtree(work, ignore_errors=True)

            dump_key = _upload_verified(cfg, storage, dump_ct, f"{policy.PREFIX[kind]}{name}.dump.age",
                                        ct_sha, ct_size, sleep)
            roles_key = _upload_verified(cfg, storage, roles_ct, f"{policy.PREFIX['roles']}{name}.roles.sql.age",
                                         roles_sha, roles_size, sleep)
            scheduled = now.astimezone(policy.TZ).date().isoformat() if kind == "nightly" else None
            manifest = {
                "schema": SCHEMA,
                "kind": kind,
                "label": label,
                "name": name,
                "created_at": now.astimezone(timezone.utc).isoformat(),
                "scheduled_for": scheduled,
                "database": cfg.pg_database,
                "alembic_version": info["alembic_version"],
                "public_tables": info["public_tables"],
                "toc_table_data": info["toc_table_data"],
                "dump": {"object": dump_key, "ciphertext_sha256": ct_sha, "ciphertext_bytes": ct_size,
                         "plaintext_sha256": plain_sha, "plaintext_bytes": plain_size},
                "roles": {"object": roles_key, "ciphertext_sha256": roles_sha, "ciphertext_bytes": roles_size},
                "recipients": len(recipients),
                "code_commit": cfg.code_commit,
            }
            manifest_path = cfg.local_dir / f"{name}.manifest.json"
            created.append(manifest_path)
            manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
            m_sha, m_size = sha256_file(manifest_path)
            manifest_key = _upload_verified(cfg, storage, manifest_path,
                                            f"{policy.PREFIX['manifests']}{kind}/{name}.json", m_sha, m_size, sleep)
            _write_status(cfg, "ok", "", now)
            _prune_local(cfg, now)
            return BackupResult(name, kind, manifest_key, dump_key, roles_key, ct_sha, ct_size)
        except (BackupError, CommandError, StorageError, ConfigError) as exc:
            reason = getattr(exc, "reason", type(exc).__name__)
            _write_status(cfg, "failed", reason, now)
            for path in created:  # no partial ciphertext or manifest is left behind
                path.unlink(missing_ok=True)
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)


def describe(result: BackupResult) -> str:
    return json.dumps(asdict(result), sort_keys=True)
