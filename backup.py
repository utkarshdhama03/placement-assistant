"""Make a dated copy of my database. Run: python backup.py"""

import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent


def back_up(source: Path, folder: Path, now: datetime) -> Path:
    """Copy the database with SQLite's backup API, which is safe while the app runs."""
    if not source.exists():
        raise FileNotFoundError(f"There is no database at {source}")
    target = folder / f"placement-{now:%Y-%m-%d-%H%M%S}.db"
    if target.exists():
        raise FileExistsError(f"{target} already exists")
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source)) as old, closing(sqlite3.connect(target)) as new:
        old.backup(new)
    return target


if __name__ == "__main__":
    database = Path(os.environ.get("PLACEMENT_DB") or HERE / "placement.db")
    try:
        print("Saved", back_up(database, HERE / "backups", datetime.now()))
    except (OSError, sqlite3.Error) as error:
        sys.exit(f"Backup failed: {error}")
