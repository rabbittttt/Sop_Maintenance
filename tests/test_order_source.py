"""Source selection defaults to auto (Contract 2.0 first, Excel fallback per file)."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from sop.order_source import ORDER_FILES, SourceError, database_path, mode, resolve_files


class SourceSelectionTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, ORDER_PREPROCESS_DB="")
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ORDER_SOURCE_MODE", None)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "shared" / "订单汇总"
        self.source.mkdir(parents=True)
        self.book = self.source / ORDER_FILES[0]
        self.book.touch()
        self.db = self.root / "database" / "order-preprocess" / "order-preprocess.sqlite3"
        self.db.parent.mkdir(parents=True)

    def test_default_auto_and_strict_database(self):
        self.assertEqual(database_path(self.source), self.db)
        self.assertEqual(mode(), "auto")
        for value in ("", "  ", "auto"):
            with patch.dict(os.environ, ORDER_SOURCE_MODE=value):
                self.assertEqual(resolve_files(self.source), [self.book])
        for value in ("database", "SQLite"):
            with patch.dict(os.environ, ORDER_SOURCE_MODE=value):
                with self.assertRaisesRegex(SourceError, "缺数据"):
                    resolve_files(self.source)
        self.assertFalse(self.db.exists())
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE run_file(file_name TEXT)")
        for value in ("database", "auto"):
            with patch.dict(os.environ, ORDER_SOURCE_MODE=value):
                with self.assertRaisesRegex(SourceError, "op2_contract"):
                    resolve_files(self.source)

    def test_manual_excel_and_broken_db(self):
        with patch.dict(os.environ, ORDER_SOURCE_MODE="auto"):
            self.assertEqual(resolve_files(self.source), [self.book])
        self.db.write_bytes(b"broken")
        with patch.dict(os.environ, ORDER_SOURCE_MODE="excel"), patch("sqlite3.connect") as connect:
            self.assertEqual(resolve_files(self.source), [self.book])
            connect.assert_not_called()
        with patch.dict(os.environ, ORDER_SOURCE_MODE="auto"), self.assertRaises(SourceError):
            resolve_files(self.source)
        with self.assertRaises(SourceError):
            resolve_files(self.source)

    def test_only_published_reports_can_supply_order_inputs(self):
        auxiliary = self.source / "辅助输入.xlsx"
        auxiliary.touch()
        archive = self.book.with_name(self.book.stem + "_2021-2025.xlsx")
        archive.touch()
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE VIEW op2_contract AS SELECT 2 major,0 minor;
                CREATE TABLE op2_head(file_name);
                CREATE VIEW op2_current AS SELECT file_name FROM op2_head;
            """)
        with patch.dict(os.environ, ORDER_SOURCE_MODE="database"):
            self.assertEqual(resolve_files(self.source), [auxiliary])
            with self.assertRaisesRegex(SourceError, self.book.stem):
                resolve_files(self.source, required=(self.book.name,))
        self.assertEqual(sorted(p.name for p in resolve_files(self.source)),
                         sorted([auxiliary.name, self.book.name, archive.name]))
