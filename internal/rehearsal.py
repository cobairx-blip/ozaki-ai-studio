"""Offline dispatcher rehearsal. All resources live in a disposable local directory."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile

from internal import compute
from internal.catalog import DB


def _init(db):
    db.exec("""CREATE TABLE requests (
        token TEXT PRIMARY KEY, project TEXT NOT NULL, deadline INTEGER NOT NULL,
        cost INTEGER NOT NULL CHECK(cost=0), state TEXT NOT NULL, receipt INTEGER)""")
    db.exec("""CREATE TABLE resources (
        id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT UNIQUE REFERENCES requests(token),
        project TEXT NOT NULL, checksum TEXT NOT NULL)""")


def _file(db, number):
    return db.path.parent / f"result-{number:d}.bin"


def _lookup(db, project, token, now):
    rows = db.query("""SELECT r.id, r.checksum, q.state FROM requests q JOIN resources r
        ON q.token=r.token AND q.project=r.project
        WHERE q.token=? AND q.project=? AND q.deadline>? AND q.state IN ('unknown','ready')
        AND (q.receipt IS NULL OR q.receipt=r.id)""", token, project, now)
    if not rows:
        raise PermissionError("Нет действующего допуска.")
    return rows[0]


def _submit(db, project, token, now, deadline, price=0, *, drop_reply=False):
    if type(price) not in (int, float) or price != 0 or deadline <= now:
        raise PermissionError("Разрешена только бесплатная проба до истечения срока.")
    with db.transaction():
        old = db.query("SELECT project,deadline FROM requests WHERE token=?", token)
        if old and old[0] != {"project": project, "deadline": deadline}:
            raise PermissionError("Запрос уже связан с другими условиями.")
        if not old:
            db.exec("INSERT INTO requests VALUES(?,?,?,?,'unknown',NULL)",
                    token, project, deadline, price)
    # Commit the simulated provider's grant independently of the local acknowledgement.
    # An ambiguous retry can only look up the grant. Never allocate a replacement.
    if not old:
        data = b"synthetic CPU result: " + token.encode()
        with db.transaction():
            number = db.exec("INSERT INTO resources(token,project,checksum) VALUES(?,?,?)",
                             token, project, sha256(data).hexdigest()).lastrowid
            with _file(db, number).open("xb") as stream:
                stream.write(data)
        if drop_reply:
            raise TimeoutError("Ответ не получен.")
    with db.transaction():
        number = _lookup(db, project, token, now)["id"]
        db.exec("UPDATE requests SET state='ready',receipt=? WHERE token=?", number, token)
        return number


def _collect(db, project, token, now):
    with db.transaction():
        row = _lookup(db, project, token, now)
        if row["state"] != "ready":
            raise PermissionError("Сначала нужна сверка запроса.")
        data = _file(db, row["id"]).read_bytes()
        if sha256(data).hexdigest() != row["checksum"]:
            raise ValueError("Результат изменён.")
        return data


def _revoke(db, project, token, now):
    with db.transaction():
        _lookup(db, project, token, now)
        db.exec("UPDATE requests SET state='revoked' WHERE token=?", token)


def _sweep(path, now):
    """Independent run using only the persisted registry and a virtual time."""
    with closing(DB(path)) as db, db.transaction():
        rows = db.query("""SELECT r.id,r.token FROM resources r JOIN requests q
            ON q.token=r.token AND q.project=r.project
            WHERE (q.state='revoked' OR q.deadline<=?) AND (q.receipt IS NULL OR q.receipt=r.id)""",
                        now)
        for row in rows:
            _file(db, row["id"]).unlink(missing_ok=True)
            db.exec("DELETE FROM resources WHERE id=?", row["id"])
            db.exec("UPDATE requests SET state='closed' WHERE token=?", row["token"])
        return {row["id"] for row in rows}


def _raises(error, action, *args, **kwargs):
    try:
        action(*args, **kwargs)
    except error:
        return True
    return False


def _exercise(path, check):
    for family in ("wan", "flux"):
        profile = dict(family=family, min_vram_mb=8192, cost=0)
        cases = [(compute.simulate("cpu"), "no_gpu"),
                 (compute.simulate("low_vram"), "vram"),
                 ({**compute.simulate("gpu"), family: False}, "model_missing"),
                 (compute.simulate("gpu"), "matched")]
        outcomes = [(compute.validate_profile(profile, device), expected)
                    for device, expected in cases]
        check("profile_" + family, family.upper() + " · проверка GPU, памяти и модели без запуска",
              all(item["state"] == expected and item["ok"] == (expected == "matched")
                  and item["can_run"] is False for item, expected in outcomes))
    untouched = path.parent / "unrelated.bin"
    untouched.write_bytes(b"keep")
    with closing(DB(path)) as db:
        _init(db)
        denied = all(_raises(PermissionError, _submit, db, "A", "paid", 0, 30, price)
                     for price in (0.000001, 1, 100))
        check("zero_budget", "Платные запросы отклонены до выдачи ресурса",
              denied and not db.query("SELECT * FROM requests") and not db.query("SELECT * FROM resources"))
        lost = _raises(TimeoutError, _submit, db, "A", "first", 0, 30, drop_reply=True)
        before = db.query("SELECT id FROM resources")
        check("lost_reply", "После потери ответа сохранён запрос для сверки",
              lost and len(before) == 1 and db.query("SELECT state,receipt FROM requests")
              == [{"state": "unknown", "receipt": None}])

    with closing(DB(path)) as db:
        first = _submit(db, "A", "first", 1, 30)
        repeat = _submit(db, "A", "first", 2, 30)
        check("reconcile", "После перезапуска повторная выдача исключена",
              first == repeat and before == db.query("SELECT id FROM resources") == [{"id": first}])
        second = _submit(db, "B", "second", 2, 40)
        a, b = _collect(db, "A", "first", 3), _collect(db, "B", "second", 3)
        for project, other in (("A", "second"), ("B", "first")):
            check("isolation_" + project.lower(), f"Проект {project} не может читать или отзывать чужой результат",
                  all(_raises(PermissionError, fn, db, project, other, 4) for fn in (_collect, _revoke)))
        _file(db, first).write_bytes(b"corrupt")
        check("integrity", "Повреждённый результат отклонён",
              a != b and _raises(ValueError, _collect, db, "A", "first", 5))
        _revoke(db, "A", "first", 6)
        revoked = _raises(PermissionError, _collect, db, "A", "first", 6)
        file_a, file_b = _file(db, first), _file(db, second)

    removed = _sweep(path, 7)
    check("revocation", "После отзыва удалён только указанный ресурс",
          revoked and removed == {first} and not file_a.exists() and file_b.read_bytes() == b)
    with closing(DB(path)) as db:
        expires = (_collect(db, "B", "second", 39) == b and
                   _raises(PermissionError, _collect, db, "B", "second", 40))
    removed = _sweep(path, 40)
    with closing(DB(path)) as db:
        check("expiry", "По истечении срока доступ закрыт и остатки удалены",
              expires and removed == {second} and not file_b.exists() and
              not db.query("SELECT * FROM resources") and not db.query("SELECT * FROM requests WHERE state!='closed'"))
    check("cleanup_replay", "Повторная очистка не затрагивает другие файлы",
          not _sweep(path, 41) and path.is_file() and untouched.read_bytes() == b"keep")


def run_rehearsal():
    """Return a privacy-safe report. No profile lookup, network, accounts or real clock."""
    checks = []

    def check(code, label, passed):
        checks.append(dict(id=code, label=label, ok=bool(passed)))

    try:
        with tempfile.TemporaryDirectory(prefix="ozaki-rehearsal-") as folder:
            _exercise(Path(folder) / "registry.sqlite3", check)
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        check("local_failure", "Не удалось завершить локальную проверку", False)
    return dict(ok=bool(checks) and all(c["ok"] for c in checks),
                cost_usd=0, simulation=True, checks=checks)
