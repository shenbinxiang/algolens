from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts.backup_database import backup_database


def _create_database(path: Path, value: str) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE sample (value TEXT NOT NULL)")
        connection.execute("INSERT INTO sample (value) VALUES (?)", (value,))


def test_backup_database_creates_verified_snapshot(tmp_path: Path) -> None:
    database_path = tmp_path / "source.db"
    backup_directory = tmp_path / "backups"
    _create_database(database_path, "private training data")

    backup_path = backup_database(
        database_path,
        backup_directory,
        now=datetime(2026, 7, 24, 8, 30, tzinfo=UTC),
    )

    assert backup_path.name == "algolens-20260724T083000Z.db"
    assert backup_path.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(backup_path) as connection:
        value = connection.execute("SELECT value FROM sample").fetchone()
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
    assert value == ("private training data",)
    assert integrity == ("ok",)


def test_backup_database_rotates_old_snapshots(tmp_path: Path) -> None:
    database_path = tmp_path / "source.db"
    backup_directory = tmp_path / "backups"
    _create_database(database_path, "data")
    start = datetime(2026, 7, 20, tzinfo=UTC)

    for offset in range(4):
        backup_database(
            database_path,
            backup_directory,
            keep=2,
            now=start + timedelta(days=offset),
        )

    assert [path.name for path in sorted(backup_directory.glob("*.db"))] == [
        "algolens-20260722T000000Z.db",
        "algolens-20260723T000000Z.db",
    ]


def test_backup_database_rejects_invalid_retention(tmp_path: Path) -> None:
    database_path = tmp_path / "source.db"
    _create_database(database_path, "data")

    with pytest.raises(ValueError, match="keep must be at least 1"):
        backup_database(database_path, tmp_path / "backups", keep=0)
