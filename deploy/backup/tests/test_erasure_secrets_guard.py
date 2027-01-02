"""Erasure replay, encrypted secrets bundle, and the guard that keeps restored copies silent."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import _psql, pg_env
from mda_backup import erasure
from mda_backup import restore as restore_mod
from mda_backup.backup import run_backup
from mda_backup.config import ConfigError
from mda_backup.secrets import build_secrets_bundle
from mda_backup.storage import RcloneStorage, StorageError

from test_backup_restore import unique_now
from conftest import proxy_endpoint

BACKEND = Path(__file__).resolve().parents[3] / "backend"


def _active_user(db: str) -> str:
    return _psql(f"select id::text from users where status = 'active' order by email limit 1", db=db)


# --- erasure ledger and replay ---------------------------------------------------------------

def test_removal_after_the_backup_is_reapplied_on_restore(env, src_db, keys, drop_later):
    """The scenario from the design: backup taken, then an account is deactivated, then an old copy is restored."""
    cfg = env.config()
    storage = RcloneStorage(cfg)
    backup_time = unique_now()
    result = run_backup(cfg, storage, "nightly", now=backup_time)
    user = _active_user(src_db)

    # Application order: ledger first (must be confirmed), then the database change.
    entry = erasure.make_entry("deactivate_user", user, "account_deactivated",
                               at=backup_time + timedelta(minutes=30))
    erasure.write_entry(storage, entry, cfg.work_dir / "ledger")
    _psql(f"update users set status = 'inactive' where id = '{user}'", db=src_db)

    ledger = erasure.read_entries(storage, cfg.work_dir / "ledger")
    with_ledger = f"mda_restore_{uuid.uuid4().hex[:8]}"
    drop_later.append(with_ledger)
    report = restore_mod.restore_backup(cfg, storage, result.manifest_key, keys["identity"], with_ledger,
                                        ledger=ledger)
    # The shared test bucket may hold other tests' ledger entries after this backup; at least ours is applied.
    assert report.replayed_statements >= 1
    assert _psql(f"select status from users where id = '{user}'", db=with_ledger) == "inactive"

    # Without the ledger the old copy would reactivate the account. This is what the replay prevents.
    without = f"mda_restore_{uuid.uuid4().hex[:8]}"
    drop_later.append(without)
    restore_mod.restore_backup(cfg, storage, result.manifest_key, keys["identity"], without, ledger=[])
    assert _psql(f"select status from users where id = '{user}'", db=without) == "active"


def test_removals_made_before_the_backup_are_not_replayed(env, src_db, keys, drop_later):
    cfg = env.config()
    storage = RcloneStorage(cfg)
    backup_time = unique_now()
    result = run_backup(cfg, storage, "nightly", now=backup_time)
    user = _active_user(src_db)
    earlier = erasure.make_entry("deactivate_user", user, "account_deactivated",
                                 at=backup_time - timedelta(days=2))
    target = f"mda_restore_{uuid.uuid4().hex[:8]}"
    drop_later.append(target)
    report = restore_mod.restore_backup(cfg, storage, result.manifest_key, keys["identity"], target,
                                        ledger=[earlier])
    assert report.replayed_statements == 0


def test_ledger_entries_hold_no_personal_text():
    entry = erasure.make_entry("deactivate_user", str(uuid.uuid4()), "account_deactivated")
    assert set(entry) == {"schema", "at", "op", "subject", "reason"}


def test_unknown_operations_and_injection_attempts_are_refused():
    user = str(uuid.uuid4())
    with pytest.raises(erasure.LedgerError):
        erasure.make_entry("set_active", user, "reactivated")
    with pytest.raises(erasure.LedgerError):
        erasure.make_entry("deactivate_user", "x'); drop table users; --", "account_deactivated")
    with pytest.raises(erasure.LedgerError):
        erasure.make_entry("deactivate_user", user, "Free text reason!")
    forged = {"schema": 1, "at": datetime.now(timezone.utc).isoformat(), "op": "drop_table", "subject": user}
    with pytest.raises(erasure.LedgerError):
        erasure.replay_sql([forged], since=datetime(2000, 1, 1, tzinfo=timezone.utc))


def test_no_replayed_statement_can_set_a_user_active():
    for template in erasure.ALLOWED.values():
        assert "status = 'active'" not in template
        assert "active" not in template.replace("inactive", "")


def test_a_ledger_write_that_is_not_confirmed_raises(env_factory, proxy, src_db):
    env = env_factory(endpoint=proxy_endpoint(proxy), sub="ledger-fail")
    cfg = env.config()
    proxy.fail("PUT", "/ledger/", times=100)
    entry = erasure.make_entry("deactivate_user", str(uuid.uuid4()), "account_deactivated")
    with pytest.raises(StorageError):
        erasure.write_entry(RcloneStorage(cfg), entry, cfg.work_dir / "ledger")
    proxy.fail_rules.clear()


# --- secrets bundle ---------------------------------------------------------------------------

def _secret_files(tmp_path: Path) -> list[Path]:
    folder = tmp_path / "server-files"
    folder.mkdir(exist_ok=True)
    env_file = folder / "env"
    env_file.write_text("MDA_EMAIL_MODE=off\nMDA_DATABASE_URL=postgresql://synthetic\n", encoding="utf-8")
    vapid = folder / "vapid_private.pem"
    vapid.write_text("-----BEGIN SYNTHETIC KEY-----\n", encoding="utf-8")
    return [env_file, vapid]


def test_secrets_bundle_round_trips_and_lists_hashes_only(env, keys, tmp_path):
    cfg = env.config()
    storage = RcloneStorage(cfg)
    files = _secret_files(tmp_path)
    manifest_key = build_secrets_bundle(cfg, storage, files, now=unique_now())

    manifests = [o.name for o in storage.list_prefix("manifests/secrets")]
    assert manifests and manifest_key.endswith(".json")
    local_manifest = next(cfg.local_dir.glob("secrets-*.manifest.json"))
    manifest = json.loads(local_manifest.read_text())
    assert {item["path"] for item in manifest["inventory"]} == {str(f) for f in files}
    assert all("contents" not in item for item in manifest["inventory"])

    ct = next(cfg.local_dir.glob("secrets-*.tar.gz.age"))
    plain = tmp_path / "bundle.tar.gz"
    subprocess.run(["age", "-d", "-i", str(keys["identity"]), "-o", str(plain), str(ct)], check=True,
                   capture_output=True)
    with tarfile.open(plain) as tar:
        names = tar.getnames()
    assert any(n.endswith("env") for n in names) and any(n.endswith("vapid_private.pem") for n in names)
    assert not list(cfg.work_dir.iterdir()), "no plaintext archive may remain"


def test_secrets_bundle_refuses_backup_credentials_and_private_keys(env, keys, tmp_path):
    cfg = env.config()
    storage = RcloneStorage(cfg)
    folder = tmp_path / "creds"
    folder.mkdir()
    rc = folder / "rclone.conf"
    rc.write_text("[r2]\nsecret_access_key = x\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="backup credentials"):
        build_secrets_bundle(cfg, storage, [rc], now=unique_now())

    leaked = folder / "notes.txt"
    leaked.write_text(keys["identity"].read_text(), encoding="utf-8")
    with pytest.raises(ConfigError, match="private age identity"):
        build_secrets_bundle(cfg, storage, [leaked], now=unique_now())
    assert not list(cfg.local_dir.glob("secrets-*.age"))


# --- restored environments stay silent ---------------------------------------------------------

def _settings_under(env_overrides: dict[str, str]) -> dict:
    code = (
        "import json\n"
        "from app.core.config import get_settings\n"
        "from app.accounts import mailer\n"
        "from app.notifications import worker\n"
        "s = get_settings()\n"
        "try:\n"
        "    mailer.send('nobody@example.test', 's', 't', 'h')\n"
        "    sent = True\n"
        "except mailer.MailNotConfigured as exc:\n"
        "    sent = False\n"
        "print(json.dumps({'email_mode': s.email_mode, 'push_channel': s.push_channel,\n"
        "                  'resend_key': bool(s.resend_api_key), 'vapid': bool(s.vapid_private_key_path),\n"
        "                  'base': s.public_base_url, 'sent': sent,\n"
        "                  'channel_none': worker.get_channel() is None}))\n"
    )
    env = dict(pg_env())
    env.update({"PYTHONPATH": str(BACKEND), "MDA_DATABASE_URL": "postgresql+psycopg://x@127.0.0.1:1/none"})
    env.update(env_overrides)
    cp = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env, capture_output=True, text=True)
    assert cp.returncode == 0, cp.stderr[-800:]
    return json.loads(cp.stdout.strip().splitlines()[-1])


def test_restored_environment_cannot_send_email_or_push(keys):
    """Uses the real application settings and mailer with the restore overrides applied."""
    overrides = restore_mod.restore_environment("postgresql+psycopg://x@127.0.0.1:1/mda_restore_test")
    # Simulate a production-like configuration that leaks into the restore host.
    leaky = {"MDA_EMAIL_MODE": "resend", "MDA_RESEND_API_KEY": "synthetic-not-real",
             "MDA_EMAIL_FROM_ADDRESS": "notifications@example.test", "MDA_PUSH_CHANNEL": "webpush"}
    result = _settings_under({**leaky, **overrides})
    assert result["email_mode"] == "off"
    assert result["push_channel"] == "none"
    assert result["resend_key"] is False
    assert result["vapid"] is False
    assert result["base"] == "https://restore.invalid"
    assert result["sent"] is False, "mailer must refuse to send from a restored environment"
    assert result["channel_none"] is True, "no push channel may be created from a restored environment"


def test_restore_environment_never_points_at_the_real_site():
    env = restore_mod.restore_environment("postgresql+psycopg://x@h/mda_restore_a")
    assert "youthrishon" not in json.dumps(env)
    assert env["MDA_EMAIL_MODE"] == "off" and env["MDA_PUSH_CHANNEL"] == "none"


def test_neutralisation_suppresses_queued_messages_on_a_restored_copy(env, src_db, keys, drop_later):
    cfg = env.config()
    storage = RcloneStorage(cfg)
    result = run_backup(cfg, storage, "nightly", now=unique_now())
    target = f"mda_restore_{uuid.uuid4().hex[:8]}"
    drop_later.append(target)
    restore_mod.restore_backup(cfg, storage, result.manifest_key, keys["identity"], target)
    assert _psql("select count(*) from notification_outbox where status = 'queued'", db=target) == "0"
    assert _psql("select count(*) from notification_outbox where status = 'simulated'", db=target) == "0"
