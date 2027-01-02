"""Encrypted recovery bundle for server configuration and secrets (separate from the database backup).

Contents are listed explicitly. The bundle refuses to include backup credentials or any private age
identity, so a leaked bundle cannot be used to read the backups, and a leaked backup token cannot
be used to read the bundle.
"""

from __future__ import annotations

import json
import shutil
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from . import policy
from .backup import SCHEMA, _upload_verified, exclusive_lock, sweep_work_dir
from .config import Config, ConfigError, check_recipients
from .proc import run
from .storage import RcloneStorage, sha256_file

DEFAULT_PATHS = (
    "/etc/mda/env",
    "/etc/mda/vapid_private.pem",
    "/etc/caddy/Caddyfile",
    "/etc/systemd/system/mda-api.service",
    "/etc/systemd/system/mda-worker.service",
    "/etc/systemd/system/mda-backup.service",
    "/etc/systemd/system/mda-backup.timer",
)
FORBIDDEN_NAMES = {"rclone.conf", "pgpass", ".pgpass", "backup.env"}


def _check_inputs(paths: Iterable[Path]) -> list[Path]:
    selected: list[Path] = []
    for path in paths:
        if path.name in FORBIDDEN_NAMES:
            raise ConfigError(f"refusing to bundle backup credentials: {path.name}")
        if not path.is_file():
            raise ConfigError(f"secret file missing: {path}")
        if "AGE-SECRET-KEY-" in path.read_text(encoding="utf-8", errors="ignore"):
            raise ConfigError(f"refusing to bundle a private age identity: {path.name}")
        selected.append(path)
    return selected


def build_secrets_bundle(
    cfg: Config,
    storage: RcloneStorage,
    paths: Iterable[Path] = (),
    *,
    now: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Create, encrypt, upload and verify the bundle. Returns the manifest key."""
    now = now or datetime.now(timezone.utc)
    recipients = check_recipients(cfg.recipients_file)
    files = _check_inputs([Path(p) for p in paths])
    if not files:
        raise ConfigError("no files selected for the secrets bundle")
    cfg.work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    cfg.local_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    with exclusive_lock(cfg.lock_file):
        sweep_work_dir(cfg.work_dir)
        work = cfg.work_dir / f"secrets-{stamp}.work"
        work.mkdir(mode=0o700)
        bundle_plain = work / "secrets.tar.gz"
        bundle_ct = cfg.local_dir / f"secrets-{stamp}.tar.gz.age"
        manifest_path = cfg.local_dir / f"secrets-{stamp}.manifest.json"
        try:
            inventory = []
            with tarfile.open(bundle_plain, "w:gz") as tar:
                for path in files:
                    tar.add(path, arcname=str(path).lstrip("/"))
                    inventory.append({"path": str(path),
                                      "sha256": sha256_file(path)[0],
                                      "bytes": path.stat().st_size})
            # Plaintext archive is removed in `finally`; only ciphertext ever leaves this host.
            run([cfg.age, "-R", str(cfg.recipients_file), "-o", str(bundle_ct), str(bundle_plain)],
                env=cfg.env, timeout=cfg.command_timeout_seconds)
            ct_sha, ct_size = sha256_file(bundle_ct)
            key = _upload_verified(cfg, storage, bundle_ct, f"{policy.PREFIX['secrets']}secrets-{stamp}.tar.gz.age",
                                   ct_sha, ct_size, sleep)
            manifest = {
                "schema": SCHEMA,
                "kind": "secrets",
                "name": f"secrets-{stamp}",
                "created_at": now.astimezone(timezone.utc).isoformat(),
                "object": key,
                "ciphertext_sha256": ct_sha,
                "ciphertext_bytes": ct_size,
                "recipients": len(recipients),
                "inventory": inventory,  # paths and hashes only, never contents
            }
            manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
            m_sha, m_size = sha256_file(manifest_path)
            return _upload_verified(cfg, storage, manifest_path,
                                    f"{policy.PREFIX['manifests']}secrets/secrets-{stamp}.json",
                                    m_sha, m_size, sleep)
        except Exception:
            bundle_ct.unlink(missing_ok=True)
            manifest_path.unlink(missing_ok=True)
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)


