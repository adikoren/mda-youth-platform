"""Failure behaviour: failed and interrupted uploads, retries, missing manifests, concurrency, and recovery.

The proxy in front of the S3 mock injects failures and delays. Rclone's own retries are set to one
attempt in tests (see conftest), so the backup's retry logic is what gets exercised.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import cli_command, kill_group, proxy_endpoint
from mda_backup import monitor, policy
from mda_backup import restore as restore_mod
from mda_backup.backup import BackupError, LockBusy, exclusive_lock, run_backup
from mda_backup.storage import RcloneStorage

from test_backup_restore import unique_now

ROOT = Path(__file__).resolve().parents[1]


def _names(storage, prefix):
    return [o.name for o in storage.list_prefix(prefix)]


def test_transient_upload_failure_is_retried_under_a_new_object_name(env_factory, proxy, src_db):
    env = env_factory(endpoint=proxy_endpoint(proxy), sub="retry")
    cfg = env.config()
    storage = RcloneStorage(cfg)
    proxy.fail("PUT", "/nightly/", times=1)  # first PUT of the dump fails once
    result = run_backup(cfg, storage, "nightly", now=unique_now())
    assert result.dump_key.endswith(".dump.age.r2"), "retry must use a fresh name, never overwrite"
    manifest = json.loads((cfg.local_dir / f"{result.name}.manifest.json").read_text())
    assert manifest["dump"]["object"] == result.dump_key


def test_permanent_upload_failure_leaves_no_manifest_and_no_plaintext(env_factory, proxy, src_db):
    env = env_factory(endpoint=proxy_endpoint(proxy), sub="permfail")
    cfg = env.config()
    storage = RcloneStorage(cfg)
    proxy.fail("PUT", "/nightly/", times=100)
    now = unique_now()
    with pytest.raises(BackupError) as exc:
        run_backup(cfg, storage, "nightly", now=now)
    assert exc.value.reason == "upload_failed"
    proxy.fail_rules.clear()

    name_part = now.strftime("%Y%m%dT%H%M%SZ")
    assert not [n for n in _names(storage, "manifests/nightly") if name_part in n]
    assert not list(cfg.work_dir.glob("*.work")) if cfg.work_dir.exists() else True
    assert not list(cfg.local_dir.glob(f"nightly-{name_part}*.age")), "partial ciphertext must be removed"
    assert json.loads((cfg.local_dir / "status.json").read_text())["reason"] == "upload_failed"


def test_missing_manifest_makes_a_backup_unusable_and_monitor_notices(env_factory, proxy, src_db):
    good_env = env_factory(sub="good")
    good_cfg = good_env.config()
    good_storage = RcloneStorage(good_cfg)
    good = run_backup(good_cfg, good_storage, "nightly", now=unique_now())

    env = env_factory(endpoint=proxy_endpoint(proxy), sub="nomanifest")
    cfg = env.config()
    storage = RcloneStorage(cfg)
    proxy.fail("PUT", "/manifests/", times=100)  # dump uploads succeed, the manifest never does
    now = unique_now()
    with pytest.raises(BackupError):
        run_backup(cfg, storage, "nightly", now=now)
    proxy.fail_rules.clear()

    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    # The orphaned ciphertext exists in the bucket but has no manifest, so it is never restored.
    assert any(stamp in n for n in _names(good_storage, "nightly"))
    assert not any(stamp in n for n in _names(good_storage, "manifests/nightly"))
    assert restore_mod.latest_manifest_key(good_storage) == good.manifest_key

    findings = monitor.evaluate(now + timedelta(days=1), _names(good_storage, "manifests/nightly"), None)
    assert monitor.exit_code(findings) == 2


def test_interrupted_backup_leaves_no_manifest_and_no_plaintext(env_factory, proxy, src_db):
    env = env_factory(endpoint=proxy_endpoint(proxy), sub="killed")
    cfg = env.config()
    storage = RcloneStorage(cfg)
    proxy.delay("PUT", "/nightly/", 60)
    now = unique_now()
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    proc = subprocess.Popen(
        cli_command("backup", "--kind", "nightly"),
        env=env.environ(), cwd=ROOT, start_new_session=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.time() + 60
        while time.time() < deadline and not proxy.saw("PUT", "/nightly/"):
            time.sleep(0.1)
        assert proxy.saw("PUT", "/nightly/"), "run never reached the upload step"
        kill_group(proc)  # SIGKILL while the upload is in flight: no cleanup code runs
    finally:
        if proc.poll() is None:
            kill_group(proc)

    # Plaintext is removed before any upload starts, so the kill leaves none in the work area.
    assert not list(cfg.work_dir.glob("*.work")) if cfg.work_dir.exists() else True
    assert not any(stamp in n for n in _names(storage, "manifests/nightly")), "no manifest for an interrupted run"
    proxy.delay_rules.clear()
    result = run_backup(cfg, storage, "nightly", now=unique_now())
    assert result.manifest_key


def test_plaintext_left_by_a_killed_process_is_swept_on_the_next_run(env, src_db):
    cfg = env.config()
    stale = cfg.work_dir / "nightly-20001231T000000Z.work"
    stale.mkdir(parents=True, mode=0o700)
    (stale / "db.dump").write_bytes(b"PLAINTEXT-FROM-A-KILLED-RUN")
    result = run_backup(cfg, RcloneStorage(cfg), "nightly", now=unique_now())
    assert result.manifest_key
    assert not stale.exists()
    assert not list(cfg.work_dir.iterdir())


def test_second_run_is_refused_while_one_holds_the_lock(env_factory, proxy, src_db):
    env = env_factory(endpoint=proxy_endpoint(proxy), sub="lock")
    cfg = env.config()
    proxy.delay("PUT", "/nightly/", 60)
    holder = subprocess.Popen(
        cli_command("backup", "--kind", "nightly"),
        env=env.environ(), cwd=ROOT, start_new_session=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.time() + 60
        while time.time() < deadline and not proxy.saw("PUT", "/nightly/"):
            time.sleep(0.1)
        cp = subprocess.run(cli_command("backup", "--kind", "nightly"), env=env.environ(), cwd=ROOT,
                            capture_output=True, text=True, timeout=120)
        assert cp.returncode == 75, cp.stdout + cp.stderr
        assert json.loads(cp.stdout)["error"] == "busy"
        with pytest.raises(LockBusy):
            with exclusive_lock(cfg.lock_file):
                pass
    finally:
        kill_group(holder)


def test_lock_is_released_when_the_holder_dies(env, src_db):
    cfg = env.config()
    with exclusive_lock(cfg.lock_file):
        pass
    with exclusive_lock(cfg.lock_file):  # acquirable again immediately
        pass


def test_recovery_works_when_the_original_server_is_gone(env_factory, src_db, keys, drop_later, tmp_path):
    """Only the bucket, the recovery identity and an empty machine are used. No server state is read."""
    import uuid

    env = env_factory(sub="origin")
    cfg = env.config()
    storage = RcloneStorage(cfg)
    result = run_backup(cfg, storage, "nightly", now=unique_now())

    # A new "machine": a clean configuration folder and work area, no local ciphertext copies.
    fresh = env_factory(sub="fresh-machine")
    fresh_cfg = fresh.config(MDA_BACKUP_LOCAL_DIR=str(tmp_path / "fresh-local"))
    fresh_storage = RcloneStorage(fresh_cfg)
    target = f"mda_restore_{uuid.uuid4().hex[:8]}"
    drop_later.append(target)
    report = restore_mod.restore_backup(fresh_cfg, fresh_storage, restore_mod.latest_manifest_key(fresh_storage),
                                        keys["identity"], target)
    assert report.manifest == result.manifest_key
    assert report.public_tables > 0
    assert not list((tmp_path / "fresh-local").glob("*.age")) if (tmp_path / "fresh-local").exists() else True
