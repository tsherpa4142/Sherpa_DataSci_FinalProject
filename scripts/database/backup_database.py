"""Backup PostGIS schema ``a2_footprints`` with pg_dump (Python CLI).

Run: ``.venv/bin/python scripts/database/backup_database.py``
"""
import argparse
from datetime import UTC, datetime
import os
from pathlib import Path
import subprocess
from psycopg.conninfo import conninfo_to_dict

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from load_settings import ROOT
import config


def main():
    """Write a PostgreSQL archive of the configured Ann Arbor database."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    local = config.is_managed_local_database(config.DATABASE_URL)
    if local:
        from local_postgres import postgres_bin
        dump = postgres_bin() / "pg_dump"
    else:
        config.require_dedicated_project(config.DATABASE_URL)
        dump = "pg_dump"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output = args.output or ROOT / "exports" / f"ann_arbor_database_{stamp}.dump"
    output.parent.mkdir(parents=True, exist_ok=True)
    connection = conninfo_to_dict(config.DATABASE_URL)
    env_names = {"host": "PGHOST", "port": "PGPORT", "user": "PGUSER", "dbname": "PGDATABASE", "password": "PGPASSWORD"}
    env = {**os.environ, **{env_names[k]: v for k, v in connection.items() if k in env_names}, "PGSSLMODE": "disable" if local else "require"}
    with output.open("xb") as handle:
        subprocess.run(
            [dump, "--schema", config.STUDY_SCHEMA, "--format=custom", "--no-owner", "--no-privileges"],
            env=env,
            stdout=handle, check=True,
        )
    print(output)


if __name__ == "__main__":
    main()
