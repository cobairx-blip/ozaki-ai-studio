"""Persistent local job queue. Only built-in synthetic jobs can be submitted."""
from __future__ import annotations

import json
import os
import platform
import re
import secrets
import shutil
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from internal import compute, media
from internal.catalog import DB, digest
from internal.snapshot import SCHEMA, snapshot, validate_catalog

VERSION = "0.2.4"
EDIT_ID = "afterimage-s02-v18-r1"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def default_root():
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "OzakiStudio/data"
    return Path.home() / ".local/share/ozaki-studio"


def identifier():
    return secrets.token_hex(12)


class Service:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.brief = self._brief()
        self.outputs = self.root / "outputs"
        self.backups = self.root / "backups"
        for folder in (self.outputs, self.backups):
            folder.mkdir(parents=True, exist_ok=True)
        self.db = DB(self.root / "studio.sqlite3")
        self.binary = media.ffmpeg()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self._verified = {}
        self._file_lock = threading.Lock()
        self.port = 8188
        self.compute = dict(online=False, gpu=False, vram_mb=0, models=0, device="",
                            wan=False, flux=False, state="idle",
                            detail="ComfyUI на этом компьютере или через туннель SSH. Проверка по запросу.")
        with self.db.transaction() as d:
            for statement in SCHEMA:
                d.exec(statement)
            d.exec("INSERT OR IGNORE INTO settings VALUES('paused',0)")
            if not d.query("SELECT id FROM projects LIMIT 1"):
                d.exec("INSERT INTO projects VALUES(?,?,?)", identifier(), "Техническая проверка", now())
            d.exec("""UPDATE jobs SET status='interrupted',detail='Остановка до подтверждения результата'
                      WHERE status='running'""")
            self.event("Запущен локальный исполнитель. Расходы удалённого узла не отслеживаются.")
        self.worker = threading.Thread(target=self.run, name="CPU", daemon=True)
        self.worker.start()

    def _brief(self):
        # Optional local reminder only. Never create a project, job or outbound request.
        path = self.root / "brief.json"
        try:
            if not path.is_symlink() and path.stat().st_size <= 4096:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict) and all(isinstance(data.get(k), str) and
                        0 < len(data[k]) <= n and data[k].isprintable()
                        for k, n in [("title", 80), ("text", 400)]):
                    brief = {"title": data["title"], "text": data["text"]}
                    pin = data.get("source_sha256")
                    if isinstance(pin, str) and re.fullmatch("[a-fA-F0-9]{64}", pin):
                        brief["source_sha256"] = pin.lower()
                    return brief
        except (OSError, ValueError, RecursionError):
            pass
        return None

    def event(self, msg):
        self.db.exec("INSERT INTO events VALUES(?,?)", now(), msg)

    def edit(self):
        # There are exactly two fixed cuts. Every committed switch increments
        # this counter, so an old tab cannot overwrite even an A -> B -> A edit.
        rows = self.db.query("SELECT v FROM settings WHERE k=?", EDIT_ID)
        revision = rows[0]["v"] if rows else 0
        if type(revision) is not int or not 0 <= revision <= 2**53 - 1:
            return None
        return dict(plan=EDIT_ID, revision=revision, choice="B" if revision % 2 else "A")

    def switch_edit(self, plan, revision, choice):
        if not (self.brief or {}).get("source_sha256"):
            raise ValueError("Сначала укажите контрольную сумму версии в локальной памятке.")
        with self.db.transaction() as db:
            current = self.edit()
            if (not current or plan != EDIT_ID or type(revision) is not int
                    or revision != current["revision"] or revision >= 2**53 - 1
                    or choice not in ("A", "B") or choice == current["choice"]):
                raise ValueError("Версия изменилась. Обновите пульт и просмотрите вариант заново.")
            db.exec("INSERT OR REPLACE INTO settings VALUES(?,?)", EDIT_ID, revision+1)
            self.event("AFTERIMAGE · сохранён монтажный вариант " + choice)

    def paused(self):
        return bool(self.db.query("SELECT v FROM settings WHERE k='paused'")[0]["v"])

    def status(self):
        jobs = self.db.query("""SELECT id,project,created,status,detail,mime,sha256 FROM jobs
          ORDER BY CASE WHEN status IN ('queued','running') THEN 0 ELSE 1 END,rowid DESC LIMIT 250""")
        for job in jobs:
            job["file"] = ""
            if job["status"] == "done":
                if self._available(job):
                    job["file"] = "/api/file/" + job["id"]
                else:
                    job["detail"] = "Файл отсутствует или изменён. Для просмотра восстановите копию с видео."
        snapshots = []
        paths = [*self.backups.glob("*.sqlite3"), *self.backups.glob("*.ozaki")]
        for path in sorted(paths, key=lambda p: p.name, reverse=True)[:40]:
            try:
                bundle = path.suffix == ".ozaki"
                if path.is_symlink() or bundle != path.is_dir():
                    continue
                stat = path.stat()
                size = (sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
                        if bundle else stat.st_size)
                snapshots.append(dict(name=path.name, size=size, bundle=bundle,
                                      created=datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()))
            except OSError:
                continue
        return dict(version=VERSION, platform=platform.system(), db=True, brief=self.brief, edit=self.edit(),
                    worker=self.worker.is_alive(), ffmpeg=bool(self.binary), paused=self.paused(),
                    local_only=True, cost=0, free_mb=shutil.disk_usage(self.root).free//1048576,
                    port=self.port, compute=self.compute, jobs=jobs, backups=snapshots,
                    projects=self.db.query("SELECT * FROM projects ORDER BY rowid DESC"),
                    events=self.db.query("SELECT * FROM events ORDER BY rowid DESC LIMIT 100"))

    def create(self, name):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or not name.isprintable():
            raise ValueError("Введите название от 1 до 80 символов.")
        key = identifier()
        with self.db.transaction() as d:
            try:
                d.exec("INSERT INTO projects VALUES(?,?,?)", key, name.strip(), now())
            except sqlite3.IntegrityError:
                raise ValueError("Проект с таким названием уже есть.") from None
            self.event("Создан локальный проект.")
        return key

    def submit(self, project, request_id):
        if not all(isinstance(x,str) for x in (project, request_id)) or not re.fullmatch(
                r"[a-zA-Z0-9_-]{8,90}", request_id):
            raise ValueError("Некорректный идентификатор запроса.")
        key = identifier()
        with self.db.transaction() as d:
            old = d.query("SELECT id,project FROM jobs WHERE request_id=?", request_id)
            if old:
                if old[0]["project"] != project:
                    raise ValueError("Идентификатор уже привязан к другому проекту.")
                return old[0]["id"]
            if not d.query("SELECT id FROM projects WHERE id=?", project):
                raise ValueError("Выберите проект.")
            if d.query("SELECT count(*) n FROM jobs WHERE status='queued'")[0]["n"] >= 32:
                raise ValueError("Очередь заполнена.")
            d.exec("INSERT INTO jobs(id,project,request_id,status,created,detail) VALUES(?,?,?,'queued',?,?)",
                   key, project, request_id, now(), "Техническая проверка")
            self.event("Добавлен тест " + key[:6])
        self.wake.set()
        return key

    def cancel(self, key):
        if not isinstance(key, str):
            raise ValueError("Нужен номер задания.")
        with self.db.transaction() as d:
            count = d.exec("""UPDATE jobs SET status='cancelled',detail='Отменено пользователем'
                               WHERE id=? AND status IN ('queued','running')""", key).rowcount
            if not count:
                raise ValueError("Задание уже завершено или не найдено.")
            self.event("Отмена " + key[:6])

    def pause(self, paused):
        if type(paused) is not bool:
            raise ValueError("Нужен признак паузы.")
        with self.db.transaction() as d:
            d.exec("UPDATE settings SET v=? WHERE k='paused'", int(paused))
            self.event("Выдача приостановлена." if paused else "Очередь запущена.")
        self.wake.set()

    def claim(self):
        with self.db.transaction() as d:
            if self.paused():
                return None
            rows = d.query("SELECT rowid,id FROM jobs WHERE status='queued' ORDER BY rowid LIMIT 1")
            if not rows:
                return None
            key = rows[0]["id"]
            if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{24}", key):
                # Keep the failed request in history with a valid, non-runnable id.
                d.exec("UPDATE jobs SET id=?,status='error',detail='Повреждён идентификатор' WHERE rowid=?",
                       identifier(), rows[0]["rowid"])
                self.event("Пропущена повреждённая запись очереди.")
                return None
            d.exec("UPDATE jobs SET status='running',detail='Проверка' WHERE id=?", key)
            return key

    def run(self):
        failures = 0
        while not self.stop.is_set():
            try:
                key = self.claim()
                failures = 0
            except sqlite3.OperationalError:
                failures += 1
                if failures >= 3:
                    return  # show unavailable instead of advertising a stalled worker
                self.stop.wait(0.25 * failures)
                continue
            if not key:
                self.wake.wait(1)
                self.wake.clear()
                continue
            tmp = self.outputs / (key + ".part")
            target = self.outputs / (key + (".mp4" if self.binary else ".gif"))
            def cancelled():
                return self.stop.is_set() or not self.db.query(
                    "SELECT id FROM jobs WHERE id=? AND status='running'",key)
            try:
                detail = media.render(self.binary, tmp, cancelled)
                sha = digest(tmp)
                with self.db.transaction() as d:
                    if cancelled():
                        d.exec("UPDATE jobs SET status='interrupted',detail='Остановка до записи' "
                               "WHERE id=? AND status='running'", key)
                        continue
                    tmp.replace(target)
                    mime = "video/mp4" if self.binary else "image/gif"
                    d.exec("UPDATE jobs SET status='done',detail=?,mime=?,sha256=? WHERE id=?",
                           detail, mime, sha, key)
                    self.event("Завершено " + key[:6])
            except Exception as exc:
                state = "interrupted" if self.stop.is_set() else "error"
                msg = str(exc) if isinstance(exc, RuntimeError) else "Сбой локальной проверки."
                self.db.exec("UPDATE jobs SET status=?,detail=? WHERE id=? AND status='running'",
                             state, msg, key)
                self.event("Остановлено " + key[:6])
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    self.event("Временный файл занят. Результат задания не изменён.")

    def _available(self, job):
        key = job["id"]
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{24}", key):
            return False
        path = self.outputs / (key + (".mp4" if job["mime"] == "video/mp4" else ".gif"))
        try:
            if path.is_symlink() or not path.is_file():
                return False
            # Avoid reading every file on each UI poll. Serving still rehashes the file.
            with self._file_lock:
                st = path.stat()
                stamp = (st.st_mtime_ns, st.st_size, st.st_ino, job["sha256"])
                if self._verified.get(key) != stamp:
                    if digest(path) != job["sha256"]:
                        return False
                    self._verified[key] = stamp
                return True
        except OSError:
            return False

    def file(self, key):
        if not re.fullmatch("[a-f0-9]{24}",key):
            return None
        rows = self.db.query("SELECT mime,sha256 FROM jobs WHERE id=? AND status='done'", key)
        if rows:
            mime = rows[0]["mime"]
            path = self.outputs / (key + (".mp4" if mime == "video/mp4" else ".gif"))
            if path.is_file() and not path.is_symlink() and digest(path) == rows[0]["sha256"]:
                return path, mime
        return None

    def backup(self):
        filename = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + identifier()[:8]+".sqlite3"
        snap = self.backups / filename
        self.db.backup(snap, prepare=validate_catalog)
        self.event("Создана копия каталога SQLite.")
        return snap

    def snapshot(self):
        filename = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + identifier()[:8] + ".ozaki"
        target = self.backups / filename
        snapshot(self.db, self.outputs, target)
        self.event("Сохранена база со всеми готовыми тестовыми файлами.")
        return target

    def probe(self, port):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Недопустимый порт.")
        state = compute.probe(port)
        self.port, self.compute = port, state
        self.event(state["detail"])
        return state

    def close(self):
        self.stop.set()
        self.wake.set()
        self.worker.join()
        self.db.close()
