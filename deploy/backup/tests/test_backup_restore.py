"""Local integration tests: synthetic PostgreSQL 16 + local S3 mock + age. No network, no real data."""

from __future__ import annotations

import itertools
import json
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory

from conftest import _psql, cli_command
from mda_backup import backup as backup_mod
from mda_backup import restore as restore_mod
from mda_backup.backup import BackupError, run_backup
from mda_backup.config import ConfigError
from mda_backup.storage import CredentialsError, RcloneStorage, StorageError
from mda_backup import policy

# The backend's current migration head, so a new migration does not break these tests.
HEAD = ScriptDirectory(str(Path(__file__).resolve().parents[3] / "backend" / "migrations")).get_current_head()

_clock = itertools.count()
BASE = datetime(2026, 12, 5, 1, 0, tzinfo=timezone.utc)


def unique_now() -> datetime:
    """Each run gets its own second, so object names never collide in the shared mock bucket."""
    return BASE + timedelta(seconds=next(_clock))


def _listing(storage: RcloneStorage, prefix: str) -> list[str]:
    return [o.name for o in storage.list_prefix(prefix)]


def _decrypt(identity: Path, ciphertext: Path, out: Path) -> None:
    subprocess.run(["age", "-d", "-i", str(identity), "-o", str(out), str(ciphertext)], check=True,
                   capture_output=True)


def _count(db: str, sql: str) -> str:
    return _psql(sql, db=db)


# --- backup -------------------------------------------------------------------------------------

def test_backup_uploads_verified_objects_and_manifest_last(env, src_db, keys):
    cfg = env.config()
    storage = RcloneStorage(cfg)
    result = run_backup(cfg, storage, "nightly", now=unique_now())

    manifest_path = f"manifests/nightly/{result.name}.json"
    assert result.manifest_key == manifest_path
    assert result.dump_key in [f"nightly/{n}" for n in _listing(storage, "nightly")]
    assert result.roles_key.startswith("roles/")

    # The remote object matches what the manifest says, byte for byte.
    remote_sha, remote_size = storage.remote_sha256(result.dump_key)
    assert remote_sha == result.ciphertext_sha256 and remote_size == result.ciphertext_bytes

    # Decrypting with the recovery identity gives the dump that the manifest describes.
    manifest = json.loads((cfg.local_dir / f"{result.name}.manifest.json").read_text())
    assert manifest["dump"]["object"] == result.dump_key
    assert manifest["toc_table_data"] == manifest["public_tables"] > 0
    assert manifest["alembic_version"] == HEAD
    assert manifest["code_commit"] == "testcommit"
    out = env.tmp / "check.dump"
    _decrypt(keys["identity"], cfg.local_dir / f"{result.name}.dump.age", out)
    assert backup_mod.sha256_file(out)[0] == manifest["dump"]["plaintext_sha256"]


def test_no_plaintext_remains_after_success(env, src_db):
    cfg = env.config()
    run_backup(cfg, RcloneStorage(cfg), "nightly", now=unique_now())
    assert list(cfg.work_dir.iterdir()) == [], "plaintext must not survive a successful run"
    assert not list(cfg.local_dir.glob("*.dump")), "only ciphertext may stay on the server"
    status = json.loads((cfg.local_dir / "status.json").read_text())
    assert status["result"] == "ok"


def test_ondemand_pre_migration_backup_is_kept_under_its_own_prefix(env, src_db):
    cfg = env.config()
    storage = RcloneStorage(cfg)
    result = run_backup(cfg, storage, "ondemand", label="pre-migration-0003", now=unique_now())
    assert result.dump_key.startswith("ondemand/")
    assert "pre-migration-0003" in result.name
    assert result.manifest_key.startswith("manifests/ondemand/")


def test_manifest_records_scheduled_local_date_for_nightly_runs(env, src_db):
    cfg = env.config()
    now = unique_now()  # 01:00 UTC is 03:00 Asia/Jerusalem on this date
    result = run_backup(cfg, RcloneStorage(cfg), "nightly", now=now)
    manifest = json.loads((cfg.local_dir / f"{result.name}.manifest.json").read_text())
    assert manifest["scheduled_for"] == "2026-12-05"


# --- restore ------------------------------------------------------------------------------------

def test_restore_roundtrip_restores_schema_data_and_neutralises_outbound(env, src_db, keys, drop_later):
    cfg = env.config()
    storage = RcloneStorage(cfg)
    result = run_backup(cfg, storage, "nightly", now=unique_now())
    target = f"mda_restore_{uuid.uuid4().hex[:8]}"
    drop_later.append(target)

    report = restore_mod.restore_backup(cfg, storage, result.manifest_key, keys["identity"], target)

    assert report.alembic_version == HEAD
    assert _count(target, "select count(*) from users") == _count(src_db, "select count(*) from users")
    # Queued messages are never sent from a restored copy; they become failed with a clear reason.
    assert _count(target, "select count(*) from notification_outbox where status = 'queued'") == "0"
    assert _count(target, "select count(*) from notification_outbox where last_error = 'restore: outbound suppressed'") == "1"
    assert _count(target, "select count(*) from push_subscriptions") == "0"
    assert _count(target, "select count(*) from sessions where revoked_at is null") == "0"
    # The source database was not touched by the restore.
    assert _count(src_db, "select count(*) from notification_outbox where status = 'queued'") == "1"
    assert _count(src_db, "select count(*) from push_subscriptions") == "3"
    assert not list(cfg.work_dir.iterdir()), "restore must also leave no plaintext behind"


def test_restore_refuses_production_name_and_bad_names(env, src_db, keys):
    cfg = env.config()
    for bad in (cfg.pg_database, "mda", "postgres", "mda_restore_Bad-Name", "mda_restore_"):
        with pytest.raises(restore_mod.RestoreError) as exc:
            restore_mod.check_target(cfg, bad)
        assert exc.value.reason == "target_name"


def test_restore_refuses_identity_stored_on_the_server(env, src_db, keys, tmp_path):
    cfg = env.config()
    storage = RcloneStorage(cfg)
    result = run_backup(cfg, storage, "nightly", now=unique_now())
    copied = cfg.recipients_file.parent / "identity-copy.txt"
    copied.write_text(keys["identity"].read_text(), encoding="utf-8")
    try:
        with pytest.raises(restore_mod.RestoreError) as exc:
            restore_mod.restore_backup(cfg, storage, result.manifest_key, copied, f"mda_restore_{uuid.uuid4().hex[:6]}")
        assert exc.value.reason == "identity_location"
    finally:
        copied.unlink(missing_ok=True)


def test_backup_refuses_when_server_holds_a_private_identity(env, src_db, keys):
    cfg = env.config()
    leak = cfg.recipients_file.parent / "leak.txt"
    leak.write_text(keys["identity"].read_text(), encoding="utf-8")
    try:
        with pytest.raises(ConfigError, match="private age identity"):
            run_backup(cfg, RcloneStorage(cfg), "nightly", now=unique_now())
    finally:
        leak.unlink(missing_ok=True)
    assert not list(cfg.work_dir.glob("*")) if cfg.work_dir.exists() else True


def test_corrupted_ciphertext_is_detected_before_decryption(env, src_db, keys, s3_root, drop_later):
    cfg = env.config()
    storage = RcloneStorage(cfg)
    result = run_backup(cfg, storage, "nightly", now=unique_now())
    target_file = s3_root / "mda-test" / result.dump_key
    data = bytearray(target_file.read_bytes())
    data[len(data) // 2] ^= 0x01  # one flipped bit
    target_file.write_bytes(bytes(data))

    target = f"mda_restore_{uuid.uuid4().hex[:8]}"
    drop_later.append(target)
    with pytest.raises(restore_mod.RestoreError) as exc:
        restore_mod.restore_backup(cfg, storage, result.manifest_key, keys["identity"], target)
    assert exc.value.reason == "ciphertext_sha256"
    assert _psql(f"select count(*) from pg_database where datname = '{target}'") == "0"


def test_manifest_that_disagrees_with_the_plaintext_is_detected(env, src_db, keys, s3_root, drop_later):
    cfg = env.config()
    storage = RcloneStorage(cfg)
    result = run_backup(cfg, storage, "nightly", now=unique_now())
    manifest_file = s3_root / "mda-test" / result.manifest_key
    manifest = json.loads(manifest_file.read_text())
    manifest["dump"]["plaintext_sha256"] = "0" * 64
    manifest_file.write_text(json.dumps(manifest))
    target = f"mda_restore_{uuid.uuid4().hex[:8]}"
    drop_later.append(target)
    with pytest.raises(restore_mod.RestoreError) as exc:
        restore_mod.restore_backup(cfg, storage, result.manifest_key, keys["identity"], target)
    assert exc.value.reason == "plaintext_sha256"


def test_wrong_identity_fails_closed_without_creating_a_database(env, src_db, tmp_path, drop_later):
    cfg = env.config()
    storage = RcloneStorage(cfg)
    result = run_backup(cfg, storage, "nightly", now=unique_now())
    other = tmp_path / "other-recovery"
    other.mkdir()
    wrong = other / "identity.txt"
    subprocess.run(["age-keygen", "-o", str(wrong)], check=True, capture_output=True)
    target = f"mda_restore_{uuid.uuid4().hex[:8]}"
    drop_later.append(target)
    with pytest.raises(restore_mod.RestoreError) as exc:
        restore_mod.restore_backup(cfg, storage, result.manifest_key, wrong, target)
    assert exc.value.reason == "command_failed"
    assert _psql(f"select count(*) from pg_database where datname = '{target}'") == "0"


def test_restore_of_latest_nightly_finds_newest_complete_manifest(env, src_db, keys, drop_later):
    cfg = env.config()
    storage = RcloneStorage(cfg)
    first = run_backup(cfg, storage, "nightly", now=unique_now())
    second = run_backup(cfg, storage, "nightly", now=unique_now())
    assert restore_mod.latest_manifest_key(storage) == second.manifest_key
    assert first.manifest_key != second.manifest_key


# --- failures that must leave nothing usable behind ---------------------------------------------

def test_low_disk_stops_before_any_dump(env, src_db):
    cfg = env.config(MDA_BACKUP_MIN_FREE_MB="999999999")
    with pytest.raises(BackupError) as exc:
        run_backup(cfg, RcloneStorage(cfg), "nightly", now=unique_now())
    assert exc.value.reason == "low_disk"
    assert not list(cfg.local_dir.glob("*.age"))
    assert not list(cfg.work_dir.glob("*.work")) if cfg.work_dir.exists() else True


def test_missing_credentials_produce_no_data(env_factory, src_db):
    env = env_factory(secret="wrong-secret", sub="badcreds")
    cfg = env.config()
    with pytest.raises(CredentialsError):
        run_backup(cfg, RcloneStorage(cfg), "nightly", now=unique_now())
    assert not list(cfg.local_dir.glob("*.age"))
    assert not list(cfg.work_dir.glob("*.work")) if cfg.work_dir.exists() else True
    assert json.loads((cfg.local_dir / "status.json").read_text())["reason"] == "credentials"


def test_cli_exit_codes_for_configuration_and_credentials(env_factory, src_db):
    env = env_factory(secret="wrong-secret", sub="cli-creds")
    cp = subprocess.run(cli_command("backup", "--kind", "nightly"), env=env.environ(), capture_output=True,
                        text=True, cwd=Path(__file__).resolve().parents[1])
    assert cp.returncode == 3, cp.stdout + cp.stderr
    assert json.loads(cp.stdout)["error"] == "credentials"

    bad = env.environ(MDA_BACKUP_BUCKET="")
    cp = subprocess.run(cli_command("backup"), env=bad, capture_output=True, text=True,
                        cwd=Path(__file__).resolve().parents[1])
    assert cp.returncode == 2
    assert json.loads(cp.stdout)["error"] == "config"


def test_retention_is_native_and_this_code_never_deletes():
    """The backup code has no delete path: expiry is R2 lifecycle, protection is Bucket Lock."""
    source = (Path(backup_mod.__file__)).read_text()
    assert "delete(" not in source and ".delete_" not in source
    storage_src = Path(restore_mod.__file__).with_name("storage.py").read_text()
    assert "def delete" not in storage_src
    assert policy.EXPIRY_DAYS["nightly"] == 30
