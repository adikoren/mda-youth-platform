"""Subprocess helper. Arguments never contain secrets: credentials come from files or the environment."""

from __future__ import annotations

import subprocess
from typing import Mapping, Sequence


class CommandError(Exception):
    def __init__(self, tool: str, returncode: int, detail: str):
        super().__init__(f"{tool} failed (exit {returncode}): {detail}")
        self.tool = tool
        self.returncode = returncode
        self.detail = detail


def _tail(data: bytes | None, limit: int = 400) -> str:
    text = (data or b"").decode("utf-8", errors="replace").strip()
    return text[-limit:]


def run(
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    timeout: int | None = None,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess:
    tool = argv[0].rsplit("/", 1)[-1]
    try:
        cp = subprocess.run(
            list(argv),
            env=dict(env) if env is not None else None,
            capture_output=True,
            timeout=timeout,
            input=input_bytes,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CommandError(tool, -1, f"timed out after {timeout}s") from exc
    except FileNotFoundError as exc:
        raise CommandError(tool, -1, "executable not found") from exc
    if cp.returncode != 0:
        raise CommandError(tool, cp.returncode, _tail(cp.stderr))
    return cp
