"""Create and rotate consistent SQLite backups for a deployed AlgoLens instance."""

from __future__ import annotations

import argparse
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path


def backup_database(
    database_path: Path,
    output_directory: Path,
    *,
    keep: int = 7,
    now: datetime | None = None,
) -> Path:
    """Create a verified SQLite snapshot and retain the newest backups."""
    if keep < 1:
        raise ValueError("keep must be at least 1")

    source = database_path.expanduser().resolve(strict=True)
    if not source.is_file():
        raise ValueError(f"database path is not a file: {source}")

    output_directory.mkdir(parents=True, exist_ok=True)
    timestamp = (now or datetime.now(UTC)).astimezone(UTC)
    backup_path = output_directory / (
        f"algolens-{timestamp.strftime('%Y%m%dT%H%M%SZ')}.db"
    )
    temporary_path = backup_path.with_suffix(".db.tmp")

    if backup_path.exists() or temporary_path.exists():
        raise FileExistsError(f"backup already exists: {backup_path}")

    try:
        with sqlite3.connect(
            f"file:{source}?mode=ro",
            uri=True,
        ) as source_connection:
            with sqlite3.connect(temporary_path) as destination_connection:
                source_connection.backup(destination_connection)
                integrity = destination_connection.execute(
                    "PRAGMA integrity_check"
                ).fetchone()
                if integrity is None or integrity[0] != "ok":
                    raise RuntimeError("SQLite backup integrity check failed")

        os.chmod(temporary_path, 0o600)
        temporary_path.replace(backup_path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise

    backups = sorted(
        output_directory.glob("algolens-????????T??????Z.db"),
        key=lambda path: path.name,
        reverse=True,
    )
    for expired_backup in backups[keep:]:
        expired_backup.unlink()

    return backup_path


def parse_args() -> argparse.Namespace:
    """Parse command-line options for the backup utility."""
    parser = argparse.ArgumentParser(
        description="Create a consistent backup of the AlgoLens SQLite database."
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=Path(os.getenv("DATABASE_PATH", "data/algolens.db")),
        help="SQLite source path (default: DATABASE_PATH or data/algolens.db).",
    )
    parser.add_argument(
        "--output-directory",
        type=Path,
        default=Path("/backups"),
        help="Directory for timestamped backup files (default: /backups).",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=7,
        help="Number of newest backups to retain (default: 7).",
    )
    return parser.parse_args()


def main() -> None:
    """Run a verified backup and print its resulting path."""
    args = parse_args()
    backup_path = backup_database(
        args.database,
        args.output_directory,
        keep=args.keep,
    )
    print(backup_path)


if __name__ == "__main__":
    main()
