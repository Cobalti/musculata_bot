import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tarfile

import pytest


@pytest.mark.parametrize("problem", [None, "missing_db", "missing_table"])
def test_restore_checks_all_databases(tmp_path, problem):
    bash = shutil.which("bash")
    if not bash or not shutil.which("sqlite3"):
        pytest.skip("Bash and the SQLite CLI are required")

    tables = {
        "orders.db": ["orders"],
        "subscriptions.db": ["subscriptions"],
        "referrals.db": ["referrals"],
        "consent.db": ["consent"],
        "pack4.db": ["pack4_composition", "pack4_claims"],
        "oath_events.db": ["oath_events"],
    }
    if problem == "missing_db":
        del tables["oath_events.db"]
    elif problem == "missing_table":
        tables["pack4.db"].remove("pack4_claims")

    with tarfile.open(tmp_path / "musculata-db-test.tar.gz", "w:gz") as archive:
        for name, db_tables in tables.items():
            path = tmp_path / name
            conn = sqlite3.connect(path)
            try:
                for table in db_tables:
                    conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
            finally:
                conn.close()
            archive.add(path, arcname=name)

    original = Path(__file__).resolve().parents[1] / "test_restore_backup.sh"
    script = tmp_path / original.name
    script.write_text(original.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    result = subprocess.run(
        [bash, script.as_posix()],
        cwd=tmp_path,
        env={**os.environ, "BACKUP_DIR": ".", "TMPDIR": "."},
        capture_output=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == (0 if problem is None else 1), result.stdout + result.stderr
    expected = "pack4_claims" if problem == "missing_table" else "oath_events.db"
    assert expected in result.stdout


def test_fresh_databases_can_be_backed_up_and_restored(app, tmp_path):
    bash = shutil.which("bash")
    if not bash or not shutil.which("sqlite3"):
        pytest.skip("Bash and the SQLite CLI are required")

    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "MUSCULATA_DATA_DIR": ".", "BACKUP_DIR": "backups", "TMPDIR": "."}
    for source in (root / "deploy" / "backup.sh", root / "test_restore_backup.sh"):
        script = tmp_path / source.name
        script.write_text(source.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        result = subprocess.run(
            [bash, script.as_posix()], cwd=tmp_path, env=env,
            capture_output=True, encoding="utf-8", timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    archive_path, = (tmp_path / "backups").glob("musculata-db-*.tar.gz")
    with tarfile.open(archive_path) as archive:
        assert set(archive.getnames()) == set(app.bot_main.health_check.DB_TABLES)
