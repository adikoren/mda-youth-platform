"""Missed-backup and usage monitoring. Reads only object names in R2 (list permission), never the Droplet.

It runs from a different machine or schedule than the backup job, so it still reports when the
Droplet is down, the timer is disabled or the job never started. Silence is treated as a failure:
the absence of an expected nightly manifest is a finding, not a non-event.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from datetime import datetime, timezone

from . import policy

NAME = re.compile(r"^nightly-(\d{8}T\d{6}Z)")


@dataclass(frozen=True)
class Finding:
    level: str  # ok | warn | crit
    code: str
    message: str


def _created_from_name(name: str) -> datetime | None:
    match = NAME.match(name)
    if not match:
        return None
    return datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def nightly_manifest_times(names: list[str]) -> list[datetime]:
    out = []
    for name in names:
        created = _created_from_name(name)
        if created is not None:
            out.append(created)
    return sorted(out)


def evaluate(now: datetime, manifest_names: list[str], bucket_bytes: int | None) -> list[Finding]:
    """Findings for the current state. `manifest_names` are the file names under manifests/nightly/."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    times = nightly_manifest_times(manifest_names)
    present_days = {t.astimezone(policy.TZ).date() for t in times}
    findings: list[Finding] = []

    missed = policy.missed_nightly_days(now, present_days)
    if missed:
        findings.append(Finding("crit", "missed_nightly", f"no manifest for {len(missed)} expected night(s): "
                                f"{', '.join(d.isoformat() for d in missed[-5:])}"))

    newest = times[-1] if times else None
    if policy.is_stale(newest, now):
        age = "never" if newest is None else f"{(now - newest).total_seconds() / 3600:.1f} h ago"
        findings.append(Finding("crit", "stale", f"newest nightly backup: {age}"))

    if bucket_bytes is not None and bucket_bytes >= policy.STORAGE_ALERT_BYTES:
        findings.append(Finding("warn", "storage_high",
                                f"bucket holds {bucket_bytes} bytes, alert at {policy.STORAGE_ALERT_BYTES}"))

    if not findings:
        findings.append(Finding("ok", "ok", "nightly backups present for every expected night"))
    return findings


def exit_code(findings: list[Finding]) -> int:
    levels = {f.level for f in findings}
    if "crit" in levels:
        return 2
    if "warn" in levels:
        return 1
    return 0


def as_dicts(findings: list[Finding]) -> list[dict]:
    return [asdict(f) for f in findings]
