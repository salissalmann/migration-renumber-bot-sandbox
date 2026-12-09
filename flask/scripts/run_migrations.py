#!/usr/bin/env python3
"""ALE-1635: run Rococo forward migrations and fail loudly if they stop early.

`rococo-postgres rf` catches any exception raised by a migration, prints
"Halting." and still exits 0, so docker-entrypoint.sh would happily start the
API on a half-built schema. This wrapper runs the same command, then reads the
database version back and exits non-zero unless it matches the newest
migration file on disk.

ALE-1811 adds two guards around that run:
  * before touching the database it checks the migration files form one
    linked list (rococo silently skips one of two files with the same
    down_revision). main is briefly in that state after a merge, until the
    renumber bot pushes its fix, so an image built from it refuses to migrate.
  * it holds a PostgreSQL advisory lock while rococo runs, so two containers
    starting together (two nodes, a scale-out) never run the same migration
    twice. The second one waits, then finds nothing to do.

Usage (from the flask/ directory, i.e. /api in the container):
    python3 scripts/run_migrations.py [--migrations-dir app/migrations]
"""
import argparse
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rococo_migration_numbers  # noqa: E402  (same folder; standard library only)

MIGRATION_FILE_RE = re.compile(r"^(\d{10})_(\d{10})_[A-Za-z0-9_]+\.py$")
VERSION_LINE_RE = re.compile(r"^DB version:\s*(\S+)\s*$", re.MULTILINE)
HALT_MARKERS = ("Halting.", "Error applying migration")
# pg_advisory_lock key shared by every API container on the same database.
MIGRATION_LOCK_KEY = 18110001
CONNECTION_VARS = ("POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")


def latest_migration_revision(migrations_dir: Path) -> str:
    revisions = [
        m.group(1)
        for p in migrations_dir.iterdir()
        if (m := MIGRATION_FILE_RE.match(p.name))
    ]
    if not revisions:
        raise SystemExit(f"[migrations] no migration files found in {migrations_dir}")
    return max(revisions)


def parse_db_version(output: str):
    match = VERSION_LINE_RE.search(output)
    return match.group(1) if match else None


def check_result(rf_returncode: int, rf_output: str, db_version, latest: str) -> list:
    """Return a list of failure reasons (empty when the run is healthy)."""
    problems = []
    if rf_returncode != 0:
        problems.append(f"rococo-postgres rf exited with code {rf_returncode}")
    for marker in HALT_MARKERS:
        if marker in rf_output:
            problems.append(f"rococo-postgres rf output contains {marker!r}")
            break
    if db_version is None:
        problems.append("could not read the database version after migrating")
    elif not db_version.isdigit():
        problems.append(f"database version {db_version!r} is not numeric")
    elif int(db_version) < int(latest):
        problems.append(
            f"database is at version {db_version} but the newest migration file is {latest}"
        )
    return problems


def chain_problems(migrations_dir: Path) -> list:
    """Why the files are not one linked list from 0000000000 (empty when they are)."""
    return rococo_migration_numbers.chain_problems(rococo_migration_numbers.load_directory(migrations_dir))


def connection_settings() -> dict:
    """The database rococo-postgres will use: env vars, else .env.secrets + <APP_ENV>.env like rococo."""
    settings = {var: os.environ.get(var) for var in CONNECTION_VARS}
    if all(settings.values()):
        return settings
    if os.path.isfile(".env.secrets"):
        from dotenv import dotenv_values

        merged = dict(dotenv_values(".env.secrets"))
        app_env = merged.get("APP_ENV")
        if app_env and os.path.isfile(f"{app_env}.env"):
            merged.update(dotenv_values(f"{app_env}.env"))
        settings = {var: settings[var] or merged.get(var) for var in CONNECTION_VARS}
    return settings


@contextmanager
def migration_lock(settings: dict, key: int = MIGRATION_LOCK_KEY):
    """Hold a session advisory lock for the whole rococo run; released when the connection closes."""
    import psycopg2

    conn = psycopg2.connect(
        host=settings["POSTGRES_HOST"],
        port=int(settings["POSTGRES_PORT"]),
        user=settings["POSTGRES_USER"],
        password=settings["POSTGRES_PASSWORD"],
        dbname=settings["POSTGRES_DB"],
        application_name="ale-run-migrations",
    )
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(%s)", (key,))
            if not cur.fetchone()[0]:
                print("[migrations] another container is migrating this database; waiting for it...")
                sys.stdout.flush()
                cur.execute("SELECT pg_advisory_lock(%s)", (key,))
        yield
    finally:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock(%s)", (key,))
        finally:
            conn.close()


def _run(cmd: list) -> subprocess.CompletedProcess:
    # Stream nothing until done; then echo so the container log keeps the
    # original rococo output.
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    sys.stdout.write(result.stdout)
    sys.stdout.flush()
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--migrations-dir", default="app/migrations")
    args = parser.parse_args(argv)

    migrations_dir = Path(args.migrations_dir)
    latest = latest_migration_revision(migrations_dir)

    broken = chain_problems(migrations_dir)
    if broken:
        print("[migrations] FAILED - the migration files are not one chain, refusing to migrate:", file=sys.stderr)
        for problem in broken:
            print(f"[migrations]   - {problem}", file=sys.stderr)
        print(
            "[migrations]   main is like this for about a minute after a merge, until the renumber bot "
            "pushes its fix: rebuild from the newer commit. On a branch, run "
            "`python flask/scripts/rococo_migration_numbers.py repair --base origin/main`.",
            file=sys.stderr,
        )
        return 1

    settings = connection_settings()
    if not all(settings.values()):
        missing = ", ".join(var for var, value in settings.items() if not value)
        print(f"[migrations] FAILED - missing database settings: {missing}", file=sys.stderr)
        return 1

    with migration_lock(settings):
        rf = _run(["rococo-postgres", "--migrations-dir", str(migrations_dir), "rf"])
        version = _run(["rococo-postgres", "--migrations-dir", str(migrations_dir), "version"])
    db_version = parse_db_version(version.stdout)

    problems = check_result(rf.returncode, rf.stdout, db_version, latest)
    if version.returncode != 0:
        problems.append(f"rococo-postgres version exited with code {version.returncode}")

    if problems:
        print("[migrations] FAILED - refusing to continue:", file=sys.stderr)
        for problem in problems:
            print(f"[migrations]   - {problem}", file=sys.stderr)
        return 1

    if int(db_version) > int(latest):
        # Image older than the schema (e.g. a rollback deploy). Not fatal.
        print(
            f"[migrations] WARNING: database version {db_version} is ahead of the "
            f"newest migration file {latest} in this image."
        )
    print(f"[migrations] OK - database at version {db_version} (latest file {latest}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
