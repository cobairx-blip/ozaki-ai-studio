"""Local snapshots for the technical catalog and its immutable synthetic outputs."""
import json
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from internal.catalog import digest, restore


SCHEMA = (
    "CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v INT)",
    "CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, name TEXT UNIQUE, created TEXT)",
    """CREATE TABLE IF NOT EXISTS jobs(
        id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id),
        request_id TEXT UNIQUE, status TEXT NOT NULL, created TEXT, detail TEXT,
        mime TEXT DEFAULT '', sha256 TEXT DEFAULT '', cost INTEGER DEFAULT 0 CHECK(cost=0))""",
    "CREATE TABLE IF NOT EXISTS events(created TEXT, text TEXT)",
    "CREATE INDEX IF NOT EXISTS queue ON jobs(status)",
)
DB_NAME = "studio.sqlite3"
MANIFEST = "manifest.json"


def validate_catalog(db):
    # Also accepts original 0.1.0 catalogs (no application_id or user_version).
    def definitions(conn):
        return sorted(" ".join(row[0].split()) for row in conn.execute(
            "SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL"))

    with closing(sqlite3.connect(":memory:")) as expected:
        for query in SCHEMA:
            expected.execute(query)
        if definitions(db) != definitions(expected) or db.execute("PRAGMA user_version").fetchone()[0]:
            raise ValueError("Неизвестная схема каталога Ozaki Studio.")
    if db.execute("SELECT v FROM settings WHERE k='paused'").fetchone() not in ((0,), (1,)):
        raise ValueError("Нет состояния очереди.")
    invalid = db.execute("""SELECT 1 FROM jobs WHERE id IS NULL OR length(id) != 24
        OR id GLOB '*[^a-f0-9]*' OR status NOT IN
        ('queued','running','interrupted','done','cancelled','error') OR cost IS NOT 0 LIMIT 1""")
    if invalid.fetchone():
        raise ValueError("Ошибка в очереди резервной копии.")
    files = {}
    for key, mime, sha in db.execute("SELECT id,mime,sha256 FROM jobs WHERE status='done'"):
        ext = {"video/mp4": ".mp4", "image/gif": ".gif"}.get(mime)
        if not ext or not re.fullmatch("[a-f0-9]{64}", sha or "") or not re.fullmatch("[a-f0-9]{24}", key):
            raise ValueError("Ошибка в описании тестового файла.")
        files[key + ext] = sha
    return files


def _pause(db):
    validate_catalog(db)
    db.execute("UPDATE settings SET v=1 WHERE k='paused'")
    db.execute("UPDATE jobs SET status='interrupted', detail='Прервано до восстановления' "
               "WHERE status='running'")


def _read_files(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        return validate_catalog(db)


def _copy_media(source, dest, files):
    if source.is_symlink():
        raise ValueError("Ожидалась папка тестовых файлов.")
    dest.mkdir()
    for name, sha in files.items():
        path = source / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("Отсутствует тестовый файл. Можно сохранить базу отдельно.")
        shutil.copyfile(path, dest / name)
        if digest(dest / name) != sha:
            raise ValueError("Контрольная сумма тестового файла не совпала.")


def _manifest(path, files):
    return {"schema": "ozaki.cpu/1", "catalog_sha256": digest(path), "outputs": files}


def snapshot(db, outputs, target):
    """Take a consistent SQLite snapshot before collecting the files it references."""
    if os.path.lexists(target):
        raise FileExistsError(target.name)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".new-") as temp:
        stage = Path(temp) / "bundle"
        stage.mkdir()
        path = stage / DB_NAME
        db.backup(path)
        files = _read_files(path)
        _copy_media(outputs, stage / "outputs", files)
        (stage / MANIFEST).write_text(json.dumps(_manifest(path, files), indent=2), encoding="utf-8")
        stage.rename(target)


def restore_studio(source, target):
    """Do not publish a partial restore or automatically run queued work."""
    source, target = Path(source).absolute(), Path(target).absolute()
    if not source.is_dir():
        if target.exists() and any(target.iterdir()):
            raise FileExistsError("Для восстановления базы укажите пустую папку.")
        restore(source, target / DB_NAME, prepare=_pause)
        return
    if os.path.lexists(target):
        raise FileExistsError("Для комплекта укажите новую папку.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".restore-") as temp:
        stage = Path(temp) / "bundle"
        stage.mkdir()
        for name in (DB_NAME, MANIFEST):
            if (source / name).is_symlink() or not (source / name).is_file():
                raise ValueError("Неполный комплект Ozaki Studio.")
        # Operate on a standalone private copy, ignoring any unrelated sidecars.
        path = Path(temp) / DB_NAME
        shutil.copyfile(source / DB_NAME, path)
        files = _read_files(path)
        if json.loads((source / MANIFEST).read_text(encoding="utf-8")) != _manifest(path, files):
            raise ValueError("Комплект и ведомость контрольных сумм не совпадают.")
        restore(path, stage / DB_NAME, prepare=_pause)
        _copy_media(source / "outputs", stage / "outputs", files)
        stage.rename(target)
