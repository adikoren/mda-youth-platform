"""Object storage through rclone (S3 backend). Works against Cloudflare R2 and the local S3 mock.

The backup code deliberately has NO delete operation. Backup credentials can write and read; expiry is
done by the bucket's native lifecycle rule, and Bucket Lock stops early deletion or overwrite.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .config import Config
from .proc import CommandError, run

CHUNK = 1024 * 1024


class StorageError(Exception):
    pass


class CredentialsError(StorageError):
    """The remote is unreachable or refuses the credentials. Raised before any data is produced."""


@dataclass(frozen=True)
class RemoteObject:
    name: str
    size: int
    modified: datetime


def sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


class RcloneStorage:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._base = [cfg.rclone]
        if cfg.rclone_config is not None:
            self._base += ["--config", str(cfg.rclone_config)]
        self._common = [
            "--retries", str(cfg.rclone_retries),
            "--low-level-retries", str(cfg.rclone_low_level_retries),
            "--s3-no-check-bucket",
        ]

    def _path(self, key: str) -> str:
        return f"{self.cfg.rclone_remote}:{self.cfg.bucket}/{key}"

    def _run(self, args: Iterable[str], *, timeout: int | None = None) -> subprocess.CompletedProcess:
        try:
            return run([*self._base, *args], env=self.cfg.env, timeout=timeout or self.cfg.command_timeout_seconds)
        except CommandError as exc:
            raise StorageError(f"rclone: {exc.detail}") from exc

    def check(self) -> None:
        """Verify that the bucket is reachable with the configured credentials (no data is written)."""
        try:
            self._run(["lsjson", f"{self.cfg.rclone_remote}:{self.cfg.bucket}", "--max-depth", "1"], timeout=120)
        except StorageError as exc:
            raise CredentialsError(str(exc)) from exc

    def put_file(self, local: Path, key: str) -> None:
        self._run(["copyto", str(local), self._path(key), *self._common])

    def list_prefix(self, prefix: str) -> list[RemoteObject]:
        """Files directly under `prefix` (names only, no recursion). Missing prefix = empty list."""
        target = f"{self.cfg.rclone_remote}:{self.cfg.bucket}/{prefix.rstrip('/')}"
        try:
            cp = run(
                [*self._base, "lsjson", target, "--files-only", "--no-mimetype"],
                env=self.cfg.env,
                timeout=self.cfg.command_timeout_seconds,
            )
        except CommandError as exc:
            if exc.returncode == 3:  # rclone: directory not found
                return []
            raise StorageError(f"rclone: {exc.detail}") from exc
        items = json.loads(cp.stdout or b"[]")
        return [
            RemoteObject(
                name=i["Name"],
                size=int(i.get("Size", 0)),
                modified=datetime.fromisoformat(i["ModTime"].replace("Z", "+00:00")),
            )
            for i in items
        ]

    def bucket_bytes(self) -> int:
        """Total bytes in the bucket (rclone size). Used by the usage alert, not by the backup itself."""
        cp = self._run(["size", f"{self.cfg.rclone_remote}:{self.cfg.bucket}", "--json"], timeout=600)
        return int(json.loads(cp.stdout or b"{}").get("bytes", 0))

    def size_of(self, key: str) -> int | None:
        prefix, _, name = key.rpartition("/")
        for obj in self.list_prefix(prefix):
            if obj.name == name:
                return obj.size
        return None

    def download(self, key: str, dest: Path) -> str:
        """Copy an object to `dest` and return its SHA-256."""
        self._run(["copyto", self._path(key), str(dest), *self._common])
        digest, _ = sha256_file(dest)
        return digest

    def remote_sha256(self, key: str) -> tuple[str, int]:
        """SHA-256 and size of an object, streamed (the object is not written to disk)."""
        proc = subprocess.Popen(
            [*self._base, "cat", self._path(key), *self._common],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(self.cfg.env),
        )
        digest = hashlib.sha256()
        size = 0
        assert proc.stdout is not None
        while chunk := proc.stdout.read(CHUNK):
            digest.update(chunk)
            size += len(chunk)
        err = proc.stderr.read() if proc.stderr else b""
        if proc.wait() != 0:
            raise StorageError(f"rclone cat failed: {err.decode(errors='replace')[-300:]}")
        return digest.hexdigest(), size
