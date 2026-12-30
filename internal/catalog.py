"""Local SQLite catalog. Each DB instance serializes access to its own connection."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

# Python 3.10 may omit named SQLite result codes.
_BUSY = (getattr(sqlite3, "SQLITE_BUSY", 5), getattr(sqlite3, "SQLITE_LOCKED", 6))


def digest(file_path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _configure(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA trusted_schema=OFF")
    if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
        raise sqlite3.OperationalError("Не удалось включить WAL для базы.")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")


def _check(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise sqlite3.DatabaseError("Проверка целостности SQLite не пройдена.")
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise sqlite3.IntegrityError("В каталоге нарушены связи между записями.")


def _require_new(path: Path) -> None:
    # Orphan sidecars must never attach to a newly installed database.
    if any(os.path.lexists(str(path) + suffix) for suffix in ("", "-wal", "-shm", "-journal")):
        raise FileExistsError(f"Нужно свободное имя для новой базы: {path.name}")


def _copy(source: sqlite3.Connection, new_path, *, prepare=None) -> None:
    if source.in_transaction:
        raise RuntimeError("Завершите транзакцию перед резервным копированием.")
    path = Path(new_path).absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    _require_new(path)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".catalog-") as temp:
        staged = Path(temp) / "copy.sqlite3"
        staged.touch(mode=0o600)
        with closing(sqlite3.connect(staged, isolation_level=None)) as dest:
            dest.execute("PRAGMA trusted_schema=OFF")
            # Pin the read snapshot before checking it, including committed WAL pages.
            source.execute("BEGIN")
            try:
                _check(source)
                deadline = time.monotonic() + 30

                def progress(status, remaining, total):
                    if status in _BUSY and time.monotonic() > deadline:
                        raise TimeoutError("База временно занята.")

                source.backup(dest, pages=512, progress=progress, sleep=0.05)
            finally:
                source.rollback()
            _configure(dest)
            if prepare is not None:
                prepare(dest)
            _check(dest)
            if dest.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] != 0:
                raise sqlite3.OperationalError("Не удалось завершить запись копии.")
        # Publish the verified, closed file atomically, even with racing callers.
        _require_new(path)
        if os.name == "nt":
            os.rename(staged, path)  # Windows rename fails if the target exists.
        else:
            os.link(staged, path)  # POSIX rename would overwrite an existing file.


def restore(backup_path, new_path, *, prepare=None) -> None:
    """Verify the source and restore a fresh standalone database. Never replace files."""
    path = Path(backup_path).absolute()
    with path.open("rb") as stream:
        if stream.read(16) != b"SQLite format 3\0":
            raise sqlite3.DatabaseError("Неверный заголовок резервной копии SQLite.")
    uri = path.as_uri() + "?mode=ro"
    # A closed standalone backup can be read without creating adjacent files.
    if not any(os.path.lexists(str(path) + ext) for ext in ("-wal", "-shm", "-journal")):
        uri += "&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as source:
        source.execute("PRAGMA trusted_schema=OFF")
        source.execute("PRAGMA query_only=ON")
        _copy(source, new_path, prepare=prepare)


class DB:
    def __init__(self, path):
        self.path = Path(path).absolute()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise ValueError("Путь базы не должен быть символической ссылкой.")
        try:
            self.path.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            if not self.path.is_file():
                raise
        self._lock = threading.RLock()
        self._depth = 0
        self._conn = sqlite3.connect(self.path, isolation_level=None, timeout=5,
                                     check_same_thread=False)
        try:
            self._conn.row_factory = sqlite3.Row
            _configure(self._conn)
        except BaseException:
            self._conn.close()
            raise

    def exec(self, q: str, *args) -> sqlite3.Cursor:
        """Execute one statement. Use query for fully locked row retrieval."""
        with self._lock:
            return self._conn.execute(q, args)

    def query(self, q: str, *args) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._conn.execute(q, args)]

    @contextmanager
    def transaction(self):
        """Serialize the whole unit of work. Nested transactions use savepoints."""
        with self._lock:
            outer = self._depth == 0
            marker = f"nested_{self._depth}"
            self._conn.execute("BEGIN IMMEDIATE" if outer else f"SAVEPOINT {marker}")
            self._depth += 1
            try:
                yield self
                self._conn.execute("COMMIT" if outer else f"RELEASE {marker}")
            except BaseException:
                if self._conn.in_transaction:
                    if outer:
                        self._conn.rollback()
                    else:
                        self._conn.execute(f"ROLLBACK TO {marker}")
                        self._conn.execute(f"RELEASE {marker}")
                raise
            finally:
                self._depth -= 1

    def backup(self, new_path, *, prepare=None) -> None:
        with self._lock:
            _copy(self._conn, new_path, prepare=prepare)

    def close(self) -> None:
        with self._lock:
            if self._depth:
                raise RuntimeError("Завершите транзакцию перед закрытием базы.")
            self._conn.close()
