"""Isolated infrastructure tests, run with python -B -m unittest -v test_catalog."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import hashlib
import sqlite3
import tempfile
import threading
import unittest

from internal.catalog import DB, digest, restore


class CatalogTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "Новая папка #1"
        self.db = DB(self.root / "каталог.sqlite")
        self.addCleanup(self.db.close)
        self.db.exec("CREATE TABLE items(id INTEGER PRIMARY KEY, name TEXT, qty INTEGER DEFAULT 0)")

    def test_parameters_types_wal_and_close(self):
        self.assertEqual(self.db.query("PRAGMA journal_mode"), [{"journal_mode": "wal"}])
        self.assertEqual(self.db.query("PRAGMA foreign_keys"), [{"foreign_keys": 1}])
        name = "Пример' ; DELETE FROM items; -- 🐦\0"
        row_id = self.db.exec("INSERT INTO items(name) VALUES(?)", name).lastrowid
        rows = self.db.query("SELECT *,NULL AS other FROM items WHERE id=?", row_id)
        self.assertEqual(rows, [{"id": 1, "name": name, "qty": 0, "other": None}])
        self.db.close()
        self.assertRaises(sqlite3.ProgrammingError, self.db.query, "SELECT 1")

    def test_nested_and_failed_transactions(self):
        with self.db.transaction() as tx:
            tx.exec("INSERT INTO items(name) VALUES(?)", "one")
            with self.assertRaises(ValueError), tx.transaction():
                tx.exec("INSERT INTO items(name) VALUES(?)", "two")
                raise ValueError("rollback savepoint")
            tx.exec("INSERT INTO items(name) VALUES(?)", "three")
        with self.assertRaises(sqlite3.IntegrityError), self.db.transaction():
            self.db.exec("DELETE FROM items")
            self.db.exec("INSERT INTO items(id) VALUES(1),(1)")
        self.assertEqual(self.db.query("SELECT name FROM items ORDER BY id"),
                         [{"name": "one"}, {"name": "three"}])
        self.db.exec("CREATE TABLE rel(ref REFERENCES items(id) DEFERRABLE INITIALLY DEFERRED)")
        with self.assertRaises(sqlite3.IntegrityError), self.db.transaction():
            self.db.exec("INSERT INTO rel VALUES(100)")
        self.assertEqual(self.db.query("SELECT * FROM rel"), [])

    def test_immediate_and_guards(self):
        with self.db.transaction(), closing(sqlite3.connect(self.db.path, timeout=0)) as other:
            self.assertRaises(sqlite3.OperationalError, other.execute, "BEGIN IMMEDIATE")
            self.assertRaises(RuntimeError, self.db.backup, self.root / "blocked")
            self.assertRaises(RuntimeError, self.db.close)
        self.assertFalse((self.root / "blocked").exists())

    def test_concurrent_read_modify_write(self):
        self.db.exec("INSERT INTO items(name) VALUES('counter')")
        barrier = threading.Barrier(5)

        def increment(_):
            barrier.wait(timeout=10)
            for _ in range(20):
                with self.db.transaction() as tx:
                    previous = tx.query("SELECT qty FROM items")[0]["qty"]
                    tx.exec("UPDATE items SET qty=?", previous + 1)

        with ThreadPoolExecutor(5) as workers:
            list(workers.map(increment, range(5)))
        self.assertEqual(self.db.query("SELECT qty FROM items"), [{"qty": 100}])

    def test_portable_live_backup_and_restore(self):
        self.db.exec("INSERT INTO items(name) VALUES(?)", "Снимок")
        backup = self.root / "Архив #1" / "копия.sqlite"
        restored = self.root / "База 2.sqlite"
        self.assertGreater(Path(str(self.db.path) + "-wal").stat().st_size, 0)
        self.db.backup(backup)
        checksum = digest(backup)
        self.assertEqual(checksum, hashlib.sha256(backup.read_bytes()).hexdigest())
        self.db.exec("DELETE FROM items")
        restore(backup, restored)
        self.assertEqual(list(backup.parent.iterdir()), [backup])
        self.assertEqual(checksum, digest(backup))
        with closing(DB(restored)) as other:
            self.assertEqual(other.query("SELECT name FROM items"), [{"name": "Снимок"}])
            other.exec("DELETE FROM items")
            self.assertEqual(other.query("PRAGMA integrity_check"), [{"integrity_check": "ok"}])
        self.assertEqual(checksum, digest(backup))

    def test_no_overwrite_sidecars_or_corrupt_restore(self):
        src, dst = self.root / "копия", self.root / "результат"
        self.db.backup(src)
        checksum = digest(src)
        for path in (dst, Path(str(dst) + "-wal"), Path(str(dst) + "-shm"), Path(str(dst) + "-journal")):
            path.write_bytes(b"preserve")
            self.assertRaises(FileExistsError, restore, src, dst)
            self.assertRaises(FileExistsError, self.db.backup, dst)
            self.assertEqual(path.read_bytes(), b"preserve")
            path.unlink()
        self.assertRaises(FileExistsError, restore, src, src)
        self.assertEqual(checksum, digest(src))
        for data in (b"", b"hello", src.read_bytes()[:125]):
            src.write_bytes(data)
            self.assertRaises(sqlite3.DatabaseError, restore, src, dst)
            self.assertFalse(dst.exists())
        self.assertFalse(list(self.root.glob(".catalog-*")))

    def test_restore_race(self):
        src, dst = self.root / "src", self.root / "dst"
        self.db.backup(src)
        gate = threading.Barrier(4)

        def attempt(_):
            gate.wait(timeout=10)
            try:
                restore(src, dst)
                return True
            except FileExistsError:
                return False

        with ThreadPoolExecutor(4) as workers:
            self.assertEqual(sum(workers.map(attempt, range(4))), 1)
        with closing(DB(dst)) as result:
            self.assertEqual(result.query("SELECT * FROM items"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
