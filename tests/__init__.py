"""Isolated published vehicle-rule fixtures."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from sop import source_rules


def write_rules(path, groups, *, state_id=2):
    rows = ([{"name": name, "members": members} for name, members in groups.items()]
            if isinstance(groups, dict) else groups)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY, revision INTEGER, data TEXT)")
        db.execute("INSERT OR REPLACE INTO state VALUES (?,1,?)", (state_id, json.dumps({"merge_groups": rows})))
        db.commit()


_fixture = TemporaryDirectory()
empty_rules_db = Path(_fixture.name) / "rules.sqlite3"
write_rules(empty_rules_db, {})
source_rules.RULES_DB_PATH = empty_rules_db
