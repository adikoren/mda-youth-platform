"""Pure tests: schedule (DST), retention window, R2 policy consistency, configuration safety, monitoring.

These need no PostgreSQL, rclone or age.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from mda_backup import monitor, policy
from mda_backup.config import Config, ConfigError, check_no_identity_on_server, check_recipients

TZ = ZoneInfo("Asia/Jerusalem")
ROOT = Path(__file__).resolve().parents[1]


# --- schedule and daylight saving -------------------------------------------------------------

@pytest.mark.parametrize(
    "day, utc_hour",
    [
        (date(2026, 3, 27), 0),   # Friday: IDT (UTC+3) already in force after 02:00
        (date(2026, 3, 28), 0),
        (date(2026, 10, 25), 1),  # clocks went back at 02:00 that Sunday: IST (UTC+2)
        (date(2026, 12, 5), 1),
    ],
)
def test_nightly_run_is_03_00_local_across_dst(day, utc_hour):
    run = policy.scheduled_local(day)
    assert (run.hour, run.minute) == (3, 0)
    assert run.astimezone(timezone.utc).hour == utc_hour


def test_expected_days_window_is_thirty_days_and_waits_for_the_run():
    before_run = datetime(2026, 12, 5, 4, 0, tzinfo=TZ)  # 03:00 run + 2 h grace ends at 05:00
    days = policy.expected_nightly_days(before_run)
    assert date(2026, 12, 5) not in days, "today must not be expected before 05:00 local"
    assert days[-1] == date(2026, 12, 4)

    after_grace = datetime(2026, 12, 5, 5, 30, tzinfo=TZ)
    days = policy.expected_nightly_days(after_grace)
    assert len(days) == policy.RETENTION_DAYS == 30
    assert days[-1] == date(2026, 12, 5)
    assert days[0] == date(2026, 12, 5) - timedelta(days=29)


def test_expected_days_across_the_dst_change():
    now = datetime(2026, 10, 26, 6, 0, tzinfo=TZ)
    days = policy.expected_nightly_days(now)
    assert date(2026, 10, 25) in days and date(2026, 10, 26) in days
    assert len(days) == 30


def test_naive_datetime_is_rejected():
    with pytest.raises(ValueError):
        policy.expected_nightly_days(datetime(2026, 12, 5, 6, 0))


def test_expiry_is_thirty_days_after_creation():
    created = datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)
    assert policy.expires_at(created) == created + timedelta(days=30)


# --- missed backups and staleness -------------------------------------------------------------

def test_missed_nights_are_reported_even_without_any_failure_message():
    now = datetime(2026, 12, 5, 6, 0, tzinfo=TZ)
    present = set(policy.expected_nightly_days(now))
    present.discard(date(2026, 12, 3))  # one night silently never ran
    assert policy.missed_nightly_days(now, present) == [date(2026, 12, 3)]


@pytest.mark.parametrize(
    "hours, stale",
    [(25.9, False), (26.0, False), (26.1, True)],
)
def test_staleness_boundary(hours, stale):
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    newest = now - timedelta(hours=hours)
    assert policy.is_stale(newest, now) is stale


def test_no_backup_at_all_is_stale():
    assert policy.is_stale(None, datetime(2026, 12, 5, tzinfo=timezone.utc))


# --- R2 lock and lifecycle policy -------------------------------------------------------------

def test_shipped_policy_is_consistent_and_matches_the_generator():
    current = policy.r2_policy()
    assert policy.validate_policy(current) == []
    shipped = json.loads((ROOT / "r2" / "r2-policy.json").read_text(encoding="utf-8"))
    assert shipped == current, "run: python -m mda_backup policy --write r2/r2-policy.json"


def test_lock_shorter_than_expiry_is_rejected():
    broken = policy.r2_policy()
    for rule in broken["lock"]:
        if rule["id"] == "lock-nightly":
            rule["lockForDays"] = 7
    problems = policy.validate_policy(broken)
    assert any("shorter than lifecycle expire-nightly" in p for p in problems)


def test_missing_lock_for_a_prefix_is_rejected():
    broken = policy.r2_policy()
    broken["lock"] = [r for r in broken["lock"] if r["id"] != "lock-secrets"]
    assert any("no lock covers lifecycle rule expire-secrets" in p for p in policy.validate_policy(broken))


def test_ledger_outlives_backups():
    assert policy.LEDGER_RETENTION_DAYS > policy.RETENTION_DAYS


def test_retention_is_native_lifecycle_not_tiers():
    text = json.dumps(policy.r2_policy())
    assert "weekly" not in text and "monthly" not in text


# --- configuration safety -----------------------------------------------------------------------

def test_missing_bucket_is_a_configuration_error():
    with pytest.raises(ConfigError, match="MDA_BACKUP_BUCKET"):
        Config.from_env({})


def test_defaults_point_at_server_paths():
    cfg = Config.from_env({"MDA_BACKUP_BUCKET": "b"})
    assert cfg.recipients_file == Path("/etc/mda-backup/recipients.txt")
    assert cfg.work_dir == Path("/run/mda-backup")
    assert cfg.local_dir == Path("/var/backups/mda-pg")
    assert cfg.local_keep_days == 3 and cfg.upload_attempts == 3


def test_private_identity_in_recipients_file_is_refused(tmp_path):
    f = tmp_path / "recipients.txt"
    f.write_text("AGE-SECRET-KEY-1EXAMPLE\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="private age identity"):
        check_recipients(f)


def test_recipients_file_needs_a_public_key(tmp_path):
    f = tmp_path / "recipients.txt"
    f.write_text("# nothing here\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="no age1"):
        check_recipients(f)


def test_identity_found_on_server_is_refused(tmp_path):
    (tmp_path / "old-key.txt").write_text("# key\nAGE-SECRET-KEY-1EXAMPLE\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="private age identity found"):
        check_no_identity_on_server([tmp_path])


# --- monitoring ---------------------------------------------------------------------------------

def _ok_days(now):
    return policy.expected_nightly_days(now)


def _manifest_name(day):
    run_utc = (datetime.combine(day, datetime.min.time(), TZ) + timedelta(hours=3)).astimezone(timezone.utc)
    return f"nightly-{run_utc:%Y%m%dT%H%M%SZ}.json"


def test_monitor_ok_when_every_expected_night_is_present():
    now = datetime(2026, 12, 5, 6, 0, tzinfo=TZ)
    names = [_manifest_name(d) for d in _ok_days(now)]
    findings = monitor.evaluate(now.astimezone(timezone.utc), names, bucket_bytes=1024)
    assert [f.level for f in findings] == ["ok"]
    assert monitor.exit_code(findings) == 0


def test_monitor_flags_a_missed_night_and_stale_newest():
    now = datetime(2026, 12, 5, 6, 0, tzinfo=TZ)
    days = _ok_days(now)[:-1]  # newest night (today) missing
    names = [_manifest_name(d) for d in days]
    findings = monitor.evaluate(now.astimezone(timezone.utc), names, bucket_bytes=0)
    codes = {f.code for f in findings}
    assert "missed_nightly" in codes and "stale" in codes
    assert monitor.exit_code(findings) == 2


def test_monitor_with_no_manifests_is_critical():
    now = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)
    findings = monitor.evaluate(now, [], bucket_bytes=None)
    assert monitor.exit_code(findings) == 2


def test_monitor_warns_before_the_free_allowance_is_exceeded():
    now = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)
    findings = monitor.evaluate(now, [], bucket_bytes=policy.STORAGE_ALERT_BYTES)
    assert any(f.code == "storage_high" for f in findings)


def test_monitor_ignores_names_it_does_not_understand():
    now = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)
    assert monitor.nightly_manifest_times(["something-else.json", "ondemand-20261205T000000Z.json"]) == []
