"""Test fixtures: synthetic PostgreSQL database (migrated with the app's own Alembic history), a local
S3-compatible endpoint (`rclone serve s3`), a fault-injecting proxy, and throwaway age keys.

Nothing here touches production, Cloudflare, or any real data. Requirements (see README.md):
PostgreSQL 16 server reachable with the MDA_BACKUP_TEST_PG_* variables, rclone, age and the
backend's Python dependencies in the interpreter running pytest.
"""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
BACKUP_ROOT = HERE.parent
BACKEND = BACKUP_ROOT.parents[1] / "backend"
sys.path.insert(0, str(BACKUP_ROOT))
sys.path.insert(0, str(HERE))

from faulty_proxy import FaultyProxy  # noqa: E402

from mda_backup.config import Config  # noqa: E402

PG_HOST = os.environ.get("MDA_BACKUP_TEST_PG_HOST", "127.0.0.1")
PG_PORT = os.environ.get("MDA_BACKUP_TEST_PG_PORT", "55432")
PG_USER = os.environ.get("MDA_BACKUP_TEST_PG_USER", "postgres")
PG_BIN = os.environ.get("MDA_BACKUP_TEST_PG_BIN", "/opt/homebrew/opt/postgresql@16/bin")  # client tools must match the server major version
BUCKET = "mda-test"
RCLONE_REMOTE = "r2test"
ACCESS, SECRET = "testkey", "testsecret"
TEMPLATE_DB = "mda_bk_template"


def _tool(name: str) -> str:
    if PG_BIN and name in {"pg_dump", "pg_restore", "pg_dumpall", "psql"}:
        return str(Path(PG_BIN) / name)
    return name


def _have(name: str) -> bool:
    return shutil.which(_tool(name)) is not None


def pg_env() -> dict[str, str]:
    env = dict(os.environ)
    env.update({"PGHOST": PG_HOST, "PGPORT": PG_PORT, "PGUSER": PG_USER, "LC_ALL": "C", "LANG": "C"})
    return env


def _psql(sql: str, db: str = "postgres") -> str:
    cp = subprocess.run([_tool("psql"), "-X", "-At", "-d", db, "-c", sql], env=pg_env(),
                        capture_output=True, text=True, check=False)
    if cp.returncode != 0:
        raise RuntimeError(cp.stderr)
    return cp.stdout.strip()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_port(port: int, timeout: float = 20) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    raise RuntimeError(f"port {port} did not open")


@pytest.fixture(scope="session")
def _require_tools():
    for tool in ("rclone", "age", "age-keygen"):
        if not shutil.which(tool):
            pytest.skip(f"{tool} not installed")
    for tool in ("pg_dump", "pg_restore", "pg_dumpall", "psql"):
        if not _have(tool):
            pytest.skip(f"{tool} not installed")
    try:
        _psql("select 1")
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"PostgreSQL not reachable at {PG_HOST}:{PG_PORT}: {exc}")


@pytest.fixture(scope="session")
def template_db(_require_tools) -> str:
    """Migrate once with the app's Alembic history and seed synthetic rows. Per-test databases copy it."""
    _psql(f"drop database if exists {TEMPLATE_DB} with (force)")
    _psql(f"create database {TEMPLATE_DB}")
    env = pg_env()
    env["MDA_DATABASE_URL"] = f"postgresql+psycopg://{PG_USER}@{PG_HOST}:{PG_PORT}/{TEMPLATE_DB}"
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, env=env, check=True,
                   capture_output=True)
    seed = (HERE / "fixtures" / "synthetic_seed.sql").read_text(encoding="utf-8")
    subprocess.run([_tool("psql"), "-X", "-v", "ON_ERROR_STOP=1", "-d", TEMPLATE_DB, "-f", "-"],
                   input=seed, text=True, env=pg_env(), check=True, capture_output=True)
    return TEMPLATE_DB


@pytest.fixture()
def src_db(template_db: str):
    name = f"mda_bk_src_{uuid.uuid4().hex[:10]}"
    _psql(f"create database {name} template {template_db}")
    yield name
    _psql(f"drop database if exists {name} with (force)")


@pytest.fixture()
def drop_later():
    names: list[str] = []
    yield names
    for name in names:
        _psql(f"drop database if exists {name} with (force)")


@pytest.fixture(scope="session")
def s3_root(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("s3root")
    (root / BUCKET).mkdir()
    return root


@pytest.fixture(scope="session")
def s3_endpoint(s3_root: Path):
    port = free_port()
    proc = subprocess.Popen(
        ["rclone", "serve", "s3", str(s3_root), "--addr", f"127.0.0.1:{port}",
         "--auth-key", f"{ACCESS},{SECRET}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    try:
        _wait_port(port)
        yield f"http://127.0.0.1:{port}"
    finally:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=10)


@pytest.fixture(scope="session")
def keys(tmp_path_factory) -> dict:
    """age identity for recovery (outside any 'server' folder) and the public recipient for the server."""
    recovery = tmp_path_factory.mktemp("recovery")
    server = tmp_path_factory.mktemp("server")
    identity = recovery / "identity.txt"
    subprocess.run(["age-keygen", "-o", str(identity)], check=True, capture_output=True)
    public = next(line.split(": ", 1)[1].strip() for line in identity.read_text().splitlines()
                  if line.startswith("# public key:"))
    recipients = server / "recipients.txt"
    recipients.write_text(public + "\n", encoding="utf-8")
    return {"identity": identity, "recipients": recipients, "public": public}


def write_rclone_conf(path: Path, endpoint: str, secret: str = SECRET) -> Path:
    path.write_text(
        f"[{RCLONE_REMOTE}]\n"
        "type = s3\nprovider = Other\n"
        f"access_key_id = {ACCESS}\nsecret_access_key = {secret}\n"
        f"endpoint = {endpoint}\nregion = us-east-1\n",
        encoding="utf-8",
    )
    return path


class Env:
    """Builds configs and CLI environments for one test, with per-test folders."""

    def __init__(self, tmp: Path, endpoint: str, keys: dict, db: str, *, secret: str = SECRET):
        self.tmp = tmp
        self.endpoint = endpoint
        self.keys = keys
        self.db = db
        self.rclone_conf = write_rclone_conf(tmp / "rclone.conf", endpoint, secret)
        self.work = tmp / "work"
        self.local = tmp / "local"
        self.overrides: dict[str, str] = {}

    def environ(self, **extra: str) -> dict[str, str]:
        env = pg_env()
        env.update({
            "MDA_BACKUP_PG_DATABASE": self.db,
            "MDA_BACKUP_BUCKET": BUCKET,
            "MDA_BACKUP_RCLONE_REMOTE": RCLONE_REMOTE,
            "MDA_BACKUP_RCLONE_CONFIG": str(self.rclone_conf),
            "MDA_BACKUP_RECIPIENTS": str(self.keys["recipients"]),
            "MDA_BACKUP_WORK_DIR": str(self.work),
            "MDA_BACKUP_LOCAL_DIR": str(self.local),
            "MDA_BACKUP_LOCK_FILE": str(self.local / ".backup.lock"),
            "MDA_BACKUP_BACKOFF_SECONDS": "0",
            "MDA_BACKUP_MIN_FREE_MB": "1",
            "MDA_BACKUP_RCLONE_RETRIES": "1",
            "MDA_BACKUP_RCLONE_LOW_LEVEL_RETRIES": "1",
            "MDA_BACKUP_COMMAND_TIMEOUT": "120",
            "MDA_BACKUP_CODE_COMMIT": "testcommit",
        })
        if PG_BIN:
            for name, tool in {"MDA_BACKUP_PG_DUMP": "pg_dump", "MDA_BACKUP_PG_RESTORE": "pg_restore",
                               "MDA_BACKUP_PG_DUMPALL": "pg_dumpall", "MDA_BACKUP_PSQL": "psql"}.items():
                env[name] = str(Path(PG_BIN) / tool)
        env.update(self.overrides)
        env.update(extra)
        return env

    def config(self, **overrides: str) -> Config:
        return Config.from_env(self.environ(**overrides))


@pytest.fixture()
def env_factory(tmp_path, s3_endpoint, keys, src_db):
    def make(db: str | None = None, endpoint: str | None = None, secret: str = SECRET, sub: str = "t"):
        folder = tmp_path / sub
        folder.mkdir(parents=True, exist_ok=True)
        return Env(folder, endpoint or s3_endpoint, keys, db or src_db, secret=secret)

    return make


@pytest.fixture()
def env(env_factory):
    return env_factory()


@pytest.fixture()
def proxy(s3_endpoint):
    upstream = s3_endpoint.replace("http://", "")
    host, port = upstream.split(":")
    server = FaultyProxy(("127.0.0.1", 0), host, int(port))
    import threading

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def proxy_endpoint(server: FaultyProxy) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}"


def cli_command(*args: str) -> list[str]:
    return [sys.executable, "-m", "mda_backup", *args]


def kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait(timeout=10)
