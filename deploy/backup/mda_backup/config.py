"""Configuration from environment variables (MDA_BACKUP_*). No secret values are stored in code."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping


class ConfigError(Exception):
    """Configuration is missing or unsafe. Raised before anything is dumped or uploaded."""


PROD_CONFIG_DIR = Path("/etc/mda-backup")


@dataclass(frozen=True)
class Config:
    pg_database: str
    bucket: str
    rclone_remote: str
    rclone_config: Path | None
    recipients_file: Path
    work_dir: Path  # tmpfs on production (/run/mda-backup): plaintext lives only here
    local_dir: Path  # ciphertext copies, owner-only, kept a few days
    lock_file: Path
    local_keep_days: int = 3
    upload_attempts: int = 3
    backoff_seconds: float = 30.0
    min_free_bytes: int = 1024 * 1024 * 1024
    command_timeout_seconds: int = 1800
    rclone_retries: int = 5
    rclone_low_level_retries: int = 10
    pg_dump: str = "pg_dump"
    pg_restore: str = "pg_restore"
    pg_dumpall: str = "pg_dumpall"
    psql: str = "psql"
    age: str = "age"
    rclone: str = "rclone"
    code_commit: str = "unknown"
    env: Mapping[str, str] = field(default_factory=dict, repr=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        e = dict(os.environ if env is None else env)

        def get(name: str, default: str | None = None) -> str:
            value = e.get(name, default)
            if value is None or value == "":
                raise ConfigError(f"missing {name}")
            return value

        def num(name: str, default: str) -> float:
            try:
                return float(get(name, default))
            except ValueError as exc:
                raise ConfigError(f"{name} must be a number") from exc

        rclone_config = e.get("MDA_BACKUP_RCLONE_CONFIG")
        cfg = cls(
            pg_database=get("MDA_BACKUP_PG_DATABASE", "mda"),
            bucket=get("MDA_BACKUP_BUCKET"),
            rclone_remote=get("MDA_BACKUP_RCLONE_REMOTE", "r2"),
            rclone_config=Path(rclone_config) if rclone_config else None,
            recipients_file=Path(get("MDA_BACKUP_RECIPIENTS", str(PROD_CONFIG_DIR / "recipients.txt"))),
            work_dir=Path(get("MDA_BACKUP_WORK_DIR", "/run/mda-backup")),
            local_dir=Path(get("MDA_BACKUP_LOCAL_DIR", "/var/backups/mda-pg")),
            lock_file=Path(get("MDA_BACKUP_LOCK_FILE", "/var/backups/mda-pg/.backup.lock")),
            local_keep_days=int(num("MDA_BACKUP_LOCAL_KEEP_DAYS", "3")),
            upload_attempts=int(num("MDA_BACKUP_UPLOAD_ATTEMPTS", "3")),
            backoff_seconds=num("MDA_BACKUP_BACKOFF_SECONDS", "30"),
            min_free_bytes=int(num("MDA_BACKUP_MIN_FREE_MB", "1024") * 1024 * 1024),
            command_timeout_seconds=int(num("MDA_BACKUP_COMMAND_TIMEOUT", "1800")),
            rclone_retries=int(num("MDA_BACKUP_RCLONE_RETRIES", "5")),
            rclone_low_level_retries=int(num("MDA_BACKUP_RCLONE_LOW_LEVEL_RETRIES", "10")),
            pg_dump=e.get("MDA_BACKUP_PG_DUMP", "pg_dump"),
            pg_restore=e.get("MDA_BACKUP_PG_RESTORE", "pg_restore"),
            pg_dumpall=e.get("MDA_BACKUP_PG_DUMPALL", "pg_dumpall"),
            psql=e.get("MDA_BACKUP_PSQL", "psql"),
            age=e.get("MDA_BACKUP_AGE", "age"),
            rclone=e.get("MDA_BACKUP_RCLONE", "rclone"),
            code_commit=e.get("MDA_BACKUP_CODE_COMMIT", "unknown"),
            env=e,
        )
        if cfg.upload_attempts < 1 or cfg.local_keep_days < 0:
            raise ConfigError("upload attempts must be >= 1 and keep days >= 0")
        return cfg


def check_recipients(path: Path) -> list[str]:
    """Return the public recipient keys. Refuses any file that contains a private identity.

    The decryption key must never be stored on the production host, so a private key line is a
    hard configuration error, not a warning.
    """
    if not path.is_file():
        raise ConfigError(f"recipients file not found: {path}")
    text = path.read_text(encoding="utf-8")
    if "AGE-SECRET-KEY-" in text:
        raise ConfigError("recipients file contains a private age identity; remove it from the server")
    keys = [line.strip() for line in text.splitlines() if line.strip().startswith("age1")]
    if not keys:
        raise ConfigError("recipients file has no age1 public key")
    return keys


def check_no_identity_on_server(paths: list[Path]) -> None:
    """Refuse to run if a private age identity sits in any of the given server config paths."""
    for base in paths:
        if not base.exists():
            continue
        for candidate in [base] if base.is_file() else base.rglob("*"):
            if candidate.is_file() and candidate.stat().st_size < 65536:
                try:
                    if "AGE-SECRET-KEY-" in candidate.read_text(encoding="utf-8", errors="ignore"):
                        raise ConfigError(f"private age identity found on server at {candidate}")
                except OSError:
                    continue
