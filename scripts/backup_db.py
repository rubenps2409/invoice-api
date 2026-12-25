"""Back up the Compose database and prove the backup restores.

    uv run python scripts/backup_db.py dump backups/invoices.dump
    uv run python scripts/backup_db.py verify backups/invoices.dump

`dump` writes a pg_dump custom-format file (already compressed). `verify` restores it into
a scratch database next to the real one, compares the row count of every table with the
live database, and drops the scratch database. It never touches the live data. The
database user and name come from the container's own environment: nothing is read from
.env here. A backup nobody has restored is a hope, not a backup.

It runs pg_dump and pg_restore inside the `db` service of docker-compose.yaml. For a
hosted database (Neon, Render) use that provider's own backups or run pg_dump against its
connection string.
"""

import argparse
import subprocess
import sys
from pathlib import Path

SERVICE = "db"
SCRATCH = "invoice_restore_check"
_SHELL_USER_DB = '-U "$POSTGRES_USER" -d "$POSTGRES_DB"'


def compose(
    shell_command: str, *, stdin: bytes | None = None, check: bool = True
) -> subprocess.CompletedProcess[bytes]:
    """Run a shell command inside the database container."""
    return subprocess.run(
        ["docker", "compose", "exec", "-T", SERVICE, "sh", "-c", shell_command],
        input=stdin,
        capture_output=True,
        check=check,
    )


def dump(target: Path) -> int:
    result = compose(f"pg_dump {_SHELL_USER_DB} --format=custom --no-owner")
    if not result.stdout.startswith(b"PGDMP"):
        raise SystemExit("pg_dump did not produce a custom-format dump")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Everybody's invoices and password hashes: for the owner of the file only (on Windows,
    # what the folder allows).
    target.touch(mode=0o600)
    target.chmod(0o600)
    target.write_bytes(result.stdout)
    return len(result.stdout)


def _scalar(database: str, sql: str) -> str:
    result = compose(f'psql -U "$POSTGRES_USER" -d {database} -At -c "{sql}"')
    return result.stdout.decode().strip()


def _row_counts(database: str) -> dict[str, int]:
    tables = _scalar(
        database, "select tablename from pg_tables where schemaname = 'public' order by 1"
    ).split()
    return {t: int(_scalar(database, f'select count(*) from public."{t}"')) for t in tables}


def verify(source: Path) -> dict[str, int]:
    """Restore the dump into a scratch database and return its row counts; raise if they
    differ from the live database's."""
    data = source.read_bytes()
    live = _row_counts('"$POSTGRES_DB"')
    compose(f'dropdb -U "$POSTGRES_USER" --if-exists {SCRATCH}')
    compose(f'createdb -U "$POSTGRES_USER" {SCRATCH}')
    try:
        compose(
            f'pg_restore -U "$POSTGRES_USER" -d {SCRATCH} --no-owner --exit-on-error',
            stdin=data,
        )
        restored = _row_counts(SCRATCH)
    finally:
        compose(f'dropdb -U "$POSTGRES_USER" --if-exists {SCRATCH}', check=False)
    if restored != live:
        raise SystemExit(f"The restored data differs from the live data:\n{live}\n{restored}")
    return restored


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("dump", "verify"))
    parser.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "dump":
            print(f"Wrote {dump(args.file)} bytes to {args.file}")
        else:
            counts = verify(args.file)
            print(f"Restored into a scratch database and matched: {counts}")
    except subprocess.CalledProcessError as exc:
        sys.exit(f"{exc.cmd[-1]!r} failed: {exc.stderr.decode(errors='replace')[:500]}")


if __name__ == "__main__":
    main()
