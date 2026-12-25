"""The backup script: what it refuses and how it cleans up (no Docker needed)."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "backup_db.py"
spec = importlib.util.spec_from_file_location("backup_db", SCRIPT)
assert spec is not None and spec.loader is not None
backup_db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup_db)


class FakeContainer:
    """Answers what the script asks the database container, remembering every command."""

    def __init__(self, live, restored, dump=b"PGDMP-data"):
        self.live, self.restored, self.dump = live, restored, dump
        self.commands = []

    def __call__(self, shell_command, *, stdin=None, check=True):
        self.commands.append(shell_command)
        out = b""
        if shell_command.startswith("pg_dump"):
            out = self.dump
        elif "from pg_tables" in shell_command:
            tables = self.restored if backup_db.SCRATCH in shell_command else self.live
            out = "\n".join(tables).encode()
        elif "count(*)" in shell_command:
            tables = self.restored if backup_db.SCRATCH in shell_command else self.live
            table = shell_command.split('public."')[1].split('"')[0]
            out = str(tables[table]).encode()
        return subprocess.CompletedProcess([], 0, stdout=out, stderr=b"")


def install(monkeypatch, fake):
    monkeypatch.setattr(backup_db, "compose", fake)
    return fake


def test_dump_writes_a_custom_format_file(monkeypatch, tmp_path):
    install(monkeypatch, FakeContainer({}, {}))

    size = backup_db.dump(tmp_path / "sub" / "x.dump")

    assert size == len(b"PGDMP-data")
    assert (tmp_path / "sub" / "x.dump").read_bytes() == b"PGDMP-data"


def test_dump_refuses_something_that_is_not_a_dump(monkeypatch, tmp_path):
    install(monkeypatch, FakeContainer({}, {}, dump=b"<html>error</html>"))

    with pytest.raises(SystemExit, match="custom-format"):
        backup_db.dump(tmp_path / "x.dump")

    assert not (tmp_path / "x.dump").exists()


def test_verify_passes_when_the_counts_match_and_drops_the_scratch_database(
    monkeypatch, tmp_path
):
    fake = install(monkeypatch, FakeContainer({"users": 3}, {"users": 3}))
    (tmp_path / "x.dump").write_bytes(b"PGDMP")

    assert backup_db.verify(tmp_path / "x.dump") == {"users": 3}

    assert fake.commands[-1].startswith("dropdb") and backup_db.SCRATCH in fake.commands[-1]


def test_verify_fails_when_the_restore_differs_and_still_cleans_up(monkeypatch, tmp_path):
    fake = install(monkeypatch, FakeContainer({"users": 3}, {"users": 2}))
    (tmp_path / "x.dump").write_bytes(b"PGDMP")

    with pytest.raises(SystemExit, match="differs"):
        backup_db.verify(tmp_path / "x.dump")

    assert fake.commands[-1].startswith("dropdb")


def test_verify_cleans_up_when_the_restore_itself_fails(monkeypatch, tmp_path):
    fake = FakeContainer({"users": 3}, {"users": 3})

    def failing(shell_command, *, stdin=None, check=True):
        if shell_command.startswith("pg_restore"):
            raise subprocess.CalledProcessError(1, shell_command, stderr=b"boom")
        return fake(shell_command, stdin=stdin, check=check)

    monkeypatch.setattr(backup_db, "compose", failing)
    (tmp_path / "x.dump").write_bytes(b"PGDMP")

    with pytest.raises(subprocess.CalledProcessError):
        backup_db.verify(tmp_path / "x.dump")

    assert fake.commands[-1].startswith("dropdb")


def test_the_script_never_reads_the_env_file():
    source = SCRIPT.read_text(encoding="utf-8")
    assert ".env" not in source.replace("docker-compose.yaml", "").split('"""')[2]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such permissions")
def test_only_the_owner_can_read_the_dump(monkeypatch, tmp_path):
    install(monkeypatch, FakeContainer({}, {}))
    target = tmp_path / "x.dump"
    target.write_bytes(b"older")
    target.chmod(0o644)

    backup_db.dump(target)

    assert target.stat().st_mode & 0o777 == 0o600
