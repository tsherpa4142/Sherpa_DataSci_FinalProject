"""Start, migrate and seed the app-owned PostGIS database on a private socket."""
import argparse
import fcntl
import os
from pathlib import Path
import shutil
import shlex
import subprocess

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from load_settings import ROOT
import config
from migrate_database import apply_migrations


def postgres_bin():
    """Find PostgreSQL binaries whose installation also includes PostGIS."""
    override = os.environ.get("PG_BIN_DIR")
    if override:
        candidates = [Path(override).expanduser()]
    else:
        candidates = []
        if shutil.which("brew"):
            brew = subprocess.run(
                ["brew", "--prefix", "postgresql@17"], capture_output=True, text=True,
            )
            if brew.returncode == 0:
                candidates.append(Path(brew.stdout.strip()) / "bin")
        pg_config = shutil.which("pg_config")
        if pg_config:
            bindir = subprocess.check_output([pg_config, "--bindir"], text=True).strip()
            candidates.append(Path(bindir))
    required = ("pg_config", "pg_ctl", "initdb", "pg_dump")
    for directory in candidates:
        if not all((directory / name).is_file() for name in required):
            continue
        shared = subprocess.check_output([directory / "pg_config", "--sharedir"], text=True).strip()
        if (Path(shared) / "extension" / "postgis.control").is_file():
            return directory
    raise SystemExit(
        "Install PostgreSQL with PostGIS or set PG_BIN_DIR to the matching PostgreSQL bin directory. "
        "See README.md."
    )


def pgctl(binary, *args, **kwargs):
    """Send a service command to the app-owned local PostgreSQL cluster."""
    return subprocess.run([binary / "pg_ctl", "-D", config.LOCAL_DB_DIR / "data", *args], **kwargs)


def start(binary):
    """Start the private socket, apply migrations and seed the grid if needed."""
    data = config.LOCAL_DB_DIR / "data"
    socket = config.LOCAL_DB_SOCKET
    socket.mkdir(mode=0o700, exist_ok=True)
    if not (data / "PG_VERSION").is_file():
        subprocess.run(
            [binary / "initdb", "-D", data, "-U", config.LOCAL_DB_USER,
             "--auth-local=peer", "--auth-host=scram-sha-256", "--encoding=UTF8", "--locale=C"],
            check=True, stdout=subprocess.DEVNULL,
        )
    if pgctl(binary, "status", stdout=subprocess.DEVNULL).returncode != 0:
        # No TCP listener. Only the local account can enter the socket directory,
        # and peer authentication checks that account against the database user.
        options = shlex.join([
            "-p", str(config.LOCAL_DB_PORT), "-h", "",
            "-k", str(socket), "-c", "unix_socket_permissions=0700",
        ])
        pgctl(binary, "-l", config.LOCAL_DB_DIR / "postgres.log", "-o", options, "-w", "start", check=True)
    admin_url = make_conninfo(config.LOCAL_DATABASE_URL, dbname="postgres")
    with psycopg.connect(admin_url, autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (config.LOCAL_DB_NAME,)).fetchone():
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(config.LOCAL_DB_NAME)))
    apply_migrations(config.LOCAL_DATABASE_URL)

    import city_scan
    import db

    with db.connect() as conn:
        grid = city_scan.progress(conn)
    if not grid["total"]:
        cells = city_scan.seed()
        print(f"Initialized {cells:,} Ann Arbor scan cells.")


def main():
    """Serialize local database commands with a lock shared by app launchers."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "status", "stop"])
    action = parser.parse_args().action
    if config.DATABASE_MODE != "local":
        parser.error("Set DATABASE_MODE=local to manage the app's local database.")
    binary = postgres_bin()
    config.LOCAL_DB_DIR.mkdir(mode=0o700, exist_ok=True)
    with (config.LOCAL_DB_DIR / "service.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "start":
            start(binary)
        elif action == "status":
            return pgctl(binary, "status").returncode
        elif pgctl(binary, "status", stdout=subprocess.DEVNULL).returncode == 0:
            pgctl(binary, "-m", "fast", "-w", "stop", check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
