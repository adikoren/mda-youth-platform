"""Command line entry point: python -m mda_backup <command>.

Exit codes: 0 ok, 1 operation failed, 2 configuration unsafe or missing, 3 credentials or remote
unavailable, 75 another run holds the lock, and for `monitor`: 0 ok, 1 warning, 2 critical.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import erasure, monitor, policy
from .backup import KINDS, BackupError, LockBusy, run_backup
from .config import Config, ConfigError
from .proc import CommandError
from .restore import RestoreError, latest_manifest_key, restore_backup
from .secrets import DEFAULT_PATHS, build_secrets_bundle
from .storage import CredentialsError, RcloneStorage, StorageError

EX_OK, EX_FAIL, EX_CONFIG, EX_CREDENTIALS, EX_BUSY = 0, 1, 2, 3, 75


def _out(data: dict) -> None:
    print(json.dumps(data, sort_keys=True, default=str))


def cmd_backup(args, cfg: Config, storage: RcloneStorage) -> int:
    result = run_backup(cfg, storage, args.kind, args.label)
    _out({"ok": True, "name": result.name, "manifest": result.manifest_key, "dump": result.dump_key})
    return EX_OK


def cmd_restore(args, cfg: Config, storage: RcloneStorage) -> int:
    key = latest_manifest_key(storage, args.kind) if args.latest else args.manifest
    if not key:
        raise RestoreError("no_manifest", "give --manifest or --latest")
    ledger = [] if args.no_ledger else erasure.read_entries(storage, cfg.work_dir / "ledger")
    report = restore_backup(cfg, storage, key, Path(args.identity), args.target_db, ledger=ledger)
    _out({"ok": True, "manifest": report.manifest, "target_db": report.target_db,
          "alembic_version": report.alembic_version, "public_tables": report.public_tables,
          "replayed_statements": report.replayed_statements})
    return EX_OK


def cmd_monitor(args, cfg: Config, storage: RcloneStorage) -> int:
    names = [o.name for o in storage.list_prefix(f"{policy.PREFIX['manifests']}nightly")]
    size = storage.bucket_bytes() if args.with_usage else None
    findings = monitor.evaluate(datetime.now(timezone.utc), names, size)
    _out({"findings": monitor.as_dicts(findings)})
    return monitor.exit_code(findings)


def cmd_secrets(args, cfg: Config, storage: RcloneStorage) -> int:
    paths = args.path or list(DEFAULT_PATHS)
    key = build_secrets_bundle(cfg, storage, paths)
    _out({"ok": True, "manifest": key})
    return EX_OK


def cmd_ledger_add(args, cfg: Config, storage: RcloneStorage) -> int:
    entry = erasure.make_entry(args.op, args.subject, args.reason)
    key = erasure.write_entry(storage, entry, cfg.work_dir / "ledger")
    _out({"ok": True, "object": key})
    return EX_OK


def cmd_policy(args, cfg: Config | None, storage=None) -> int:
    document = policy.r2_policy()
    problems = policy.validate_policy(document)
    if problems:
        _out({"ok": False, "problems": problems})
        return EX_FAIL
    if args.write:
        Path(args.write).write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _out({"ok": True, "lifecycle_rules": len(document["lifecycle"]), "lock_rules": len(document["lock"])})
    return EX_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mda_backup")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("backup", help="create, encrypt, upload and verify one database backup")
    p.add_argument("--kind", choices=KINDS, default="nightly")
    p.add_argument("--label", default="", help="for on-demand runs, e.g. pre-migration-0003")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("restore", help="restore into a NEW mda_restore_* database")
    p.add_argument("--manifest", help="manifest object key")
    p.add_argument("--latest", action="store_true", help="use the newest nightly manifest")
    p.add_argument("--kind", default="nightly", choices=KINDS)
    p.add_argument("--identity", required=True, help="age identity file from the recovery location")
    p.add_argument("--target-db", required=True)
    p.add_argument("--no-ledger", action="store_true", help="skip erasure replay (testing only)")
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("monitor", help="missed-backup and usage check (reads R2 names only)")
    p.add_argument("--with-usage", action="store_true", help="also measure bucket size (rclone size)")
    p.set_defaults(func=cmd_monitor)

    p = sub.add_parser("secrets", help="encrypted recovery bundle of server configuration")
    p.add_argument("--path", action="append", help="file to include (repeatable); default list if omitted")
    p.set_defaults(func=cmd_secrets)

    p = sub.add_parser("ledger-add", help="record one personal-data removal in the erasure ledger")
    p.add_argument("--op", required=True, choices=sorted(erasure.ALLOWED))
    p.add_argument("--subject", required=True, help="user UUID")
    p.add_argument("--reason", required=True, help="short code, e.g. account_deactivated")
    p.set_defaults(func=cmd_ledger_add)

    p = sub.add_parser("policy", help="validate the lock and lifecycle policy; optionally write it")
    p.add_argument("--write", help="write the JSON policy to this path")
    p.set_defaults(func=cmd_policy)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "policy":
        return cmd_policy(args, None)
    try:
        cfg = Config.from_env()
        storage = RcloneStorage(cfg)
        return args.func(args, cfg, storage)
    except ConfigError as exc:
        _out({"ok": False, "error": "config", "detail": str(exc)})
        return EX_CONFIG
    except CredentialsError as exc:
        _out({"ok": False, "error": "credentials", "detail": str(exc)})
        return EX_CREDENTIALS
    except LockBusy:
        _out({"ok": False, "error": "busy", "detail": "another run holds the lock"})
        return EX_BUSY
    except (BackupError, RestoreError, CommandError, StorageError, erasure.LedgerError) as exc:
        _out({"ok": False, "error": getattr(exc, "reason", "failed"), "detail": str(exc)[:500]})
        return EX_FAIL


if __name__ == "__main__":
    sys.exit(main())
