"""Back up, migrate, and audit an AlgoLens database for V0.3 ownership."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from algolens.database import (  # noqa: E402
    SCHEMA_VERSION,
    connect_database,
    initialize_database,
    inspect_unowned_private_records,
)
from scripts.backup_database import backup_database  # noqa: E402

BUSINESS_TABLES = (
    "profiles",
    "problems",
    "submissions",
    "review_sessions",
    "review_messages",
    "review_errors",
    "user_preferences",
    "daily_plans",
    "agent_runs",
)


def _table_counts(database_path: Path) -> dict[str, int]:
    with sqlite3.connect(database_path) as connection:
        existing = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        return {
            table: int(
                connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            )
            for table in BUSINESS_TABLES
            if table in existing
        }


def migrate_and_audit(
    database_path: Path,
    backup_directory: Path,
) -> dict[str, object]:
    """Create a verified backup, migrate, and prove business rows are unchanged."""
    source = database_path.expanduser().resolve(strict=True)
    before_counts = _table_counts(source)
    with sqlite3.connect(source) as connection:
        before_schema = int(connection.execute("PRAGMA user_version").fetchone()[0])
    backup_path = backup_database(source, backup_directory)
    result = initialize_database(source)
    after_counts = _table_counts(source)
    if after_counts != before_counts:
        raise RuntimeError(
            "business table counts changed during authentication migration"
        )
    with connect_database(source) as connection:
        integrity = str(
            connection.execute("PRAGMA integrity_check").fetchone()[0]
        )
        foreign_key_errors = connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()
        unowned = inspect_unowned_private_records(connection)
        journal_mode = str(
            connection.execute("PRAGMA journal_mode").fetchone()[0]
        )
    if integrity != "ok" or foreign_key_errors:
        raise RuntimeError("post-migration SQLite integrity validation failed")
    return {
        "database": str(source),
        "backup": str(backup_path),
        "before_schema": before_schema,
        "after_schema": result.schema_version,
        "target_schema": SCHEMA_VERSION,
        "applied_versions": list(result.applied_versions),
        "business_counts": after_counts,
        "unowned_private_records": unowned,
        "journal_mode": journal_mode,
        "integrity_check": integrity,
        "foreign_key_error_count": len(foreign_key_errors),
    }


def parse_args() -> argparse.Namespace:
    """Parse the explicit source database and backup destination."""
    parser = argparse.ArgumentParser(
        description="Back up and migrate AlgoLens SQLite to the multi-user schema."
    )
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--backup-directory", type=Path, required=True)
    return parser.parse_args()


def main() -> None:
    """Run the audited migration and emit non-secret JSON."""
    args = parse_args()
    print(
        json.dumps(
            migrate_and_audit(args.database, args.backup_directory),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
