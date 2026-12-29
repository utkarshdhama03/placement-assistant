from contextlib import closing
from datetime import datetime

import pytest

import database as db
from backup import back_up
from eligibility import Profile

ME = Profile(6.8, ("CSE",), 2028, 0)
NOON = datetime(2027, 1, 5, 12, 0, 0)


def test_backup_is_a_dated_copy_that_opens(tmp_path):
    source = tmp_path / "placement.db"
    with closing(db.connect(source)) as conn:  # still open, as when the app runs
        db.save_profile(conn, ME)
        copy = back_up(source, tmp_path / "backups", NOON)
    assert copy.name == "placement-2027-01-05-120000.db"
    with closing(db.connect(copy)) as conn:
        assert db.load_profile(conn) == ME


def test_backup_never_overwrites_an_older_one(tmp_path):
    source = tmp_path / "placement.db"
    db.connect(source).close()
    back_up(source, tmp_path / "backups", NOON)
    with pytest.raises(FileExistsError):
        back_up(source, tmp_path / "backups", NOON)


def test_missing_database_is_reported_and_not_created(tmp_path):
    source = tmp_path / "placement.db"
    with pytest.raises(FileNotFoundError):
        back_up(source, tmp_path / "backups", NOON)
    assert not source.exists()
    assert not (tmp_path / "backups").exists()
