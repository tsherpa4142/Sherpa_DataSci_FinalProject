"""Apply versioned SQL to the Ann Arbor database."""
import argparse
from pathlib import Path
from urllib.parse import urlsplit

import psycopg

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from load_settings import ROOT
import config


def main():
    """Validate the configured connection and apply pending schema migrations."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-ref", help="Unused when DATABASE_MODE=local (default for this project)")
    args = parser.parse_args()
    if config.DATABASE_MODE != "local":
        config.require_dedicated_project(config.DATABASE_URL)
    elif args.project_ref:
        parser.error("This Ann Arbor checkout uses DATABASE_MODE=local only.")
    apply_migrations(config.DATABASE_URL)


def apply_migrations(url):
    """Apply migration files once and initialize the dedicated study schema."""
    local = config.is_managed_local_database(url)
    if not local:
        config.require_dedicated_project(url)
    files = sorted((ROOT / "db_schema" / "migrations").glob("*.sql"))
    if not files:
        raise RuntimeError("Migration files are missing.")
    with psycopg.connect(url, sslmode="disable" if local else "require") as conn:
        conn.execute("SELECT pg_advisory_xact_lock(23527407)")
        identity_exists = conn.execute(
            "SELECT to_regclass('a2_footprints.deployment_identity') IS NOT NULL"
        ).fetchone()[0]
        if not identity_exists:
            # Require an empty project so the port cannot be applied alongside an
            # existing footprint dataset.
            existing = conn.execute(
                """SELECT table_schema FROM information_schema.tables
                   WHERE table_name IN ('detection', 'scanned_area')
                   AND table_schema NOT IN ('pg_catalog', 'information_schema') LIMIT 1"""
            ).fetchone()
            if existing:
                raise RuntimeError("This project already contains footprint tables. Use a new Ann Arbor database.")
        for path in files:
            version = path.stem.split("_", 1)[0]
            applied = identity_exists and conn.execute(
                "SELECT 1 FROM a2_footprints.port_migrations WHERE version=%s", (version,)
            ).fetchone()
            if applied:
                print(f"Already applied {path.name}")
                continue
            conn.execute(path.read_text())
            conn.execute("INSERT INTO a2_footprints.port_migrations (version) VALUES (%s)", (version,))
            identity_exists = True
            print(f"Applied {path.name}")


if __name__ == "__main__":
    main()
