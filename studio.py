"""Ozaki Studio. A loopback-only control plane for a single user."""
from __future__ import annotations

import argparse
import contextlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from internal import media, vidu, wan_runner, wan_result
from internal.catalog import restore, digest
from internal.rehearsal import run_rehearsal
from internal.service import Service, VERSION, default_root, identifier
from internal.snapshot import restore_studio
from gpu.wan_lora_workflow import make_graph

WEB = Path(__file__).resolve().parent / "web"
CSP = ("default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; media-src 'self' blob:; base-uri 'none'; "
       "form-action 'none'; frame-ancestors 'none'; object-src 'none'")


class LocalServer(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = False

    def __init__(self, port=0):
        self.cookie = secrets.token_hex(32)
        self.csrf = secrets.token_hex(32)
        self.claim = secrets.token_urlsafe(32)
        self.gate = threading.Lock()
        self.wan_assets = {}
        self.vidu_setup = False
        super().__init__(("127.0.0.1", port), Handler)
        self.host = "127.0.0.1:" + str(self.server_port)
        self.cookie_name = f"ozaki_{self.server_port}"
        self.origin = "http://" + self.host
        self.url = self.origin + "/start/" + self.claim


class Handler(BaseHTTPRequestHandler):
    server_version = "Ozaki"
    sys_version = ""
    timeout = 8

    def log_message(self, *args):
        # Never print the startup URL or request headers to web logs.
        pass

    def send(self, data=b"", mime="text/plain; charset=utf-8", code=200, **headers):
        self.send_response(code)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(data)

    def json(self, val, code=200, **headers):
        self.send(json.dumps(val, ensure_ascii=False, indent=2).encode(),
                  "application/json; charset=utf-8", code, **headers)

    def authorized(self, write=False):
        s = self.server
        if self.headers.get("Host") != s.host:
            return False
        jar = cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
            valid = hmac.compare_digest(jar[s.cookie_name].value, s.cookie)
            if write:
                valid = valid and self.headers.get("Origin") == s.origin and hmac.compare_digest(
                    self.headers.get("X-Ozaki",""), s.csrf)
            return valid
        except (cookies.CookieError, KeyError, TypeError):
            return False

    def do_GET(self):
        s = self.server
        if self.path.startswith("/start/") and self.headers.get("Host") == s.host:
            with s.gate:
                if s.claim and self.path == "/start/" + s.claim:
                    s.claim = None
                    return self.send(code=303, Location="/",
                                     Set_Cookie=s.cookie_name+"="+s.cookie+"; HttpOnly; SameSite=Strict; Path=/")
        if not self.authorized():
            return self.send(b"Open Studio using the address in its console.", code=403)
        if self.path == "/":
            page = (WEB / "index.html").read_text(encoding="utf-8")
            page = page.replace("OZ_VIDU_SETUP","on" if s.vidu_setup else "off")
            return self.send(page.replace("OZ_SESSION_TOKEN",s.csrf).encode(), "text/html; charset=utf-8")
        if self.path in ("/app.js","/pilot.js","/ui.css"):
            mime = "text/javascript" if self.path.endswith(".js") else "text/css"
            return self.send((WEB / self.path[1:]).read_bytes(),mime+"; charset=utf-8")
        if self.path == "/api/status":
            state = s.app.status()
            state['wan_guard'] = wan_runner.guard_status(s.app.root)
            return self.json(state)
        if self.path == "/api/pilot":
            return self.send((WEB / "afterimage.json").read_bytes(), "application/json; charset=utf-8")
        if self.path == "/api/report":
            state = s.app.status()
            # Deliberately exclude paths, titles, individual identifiers and all media.
            result = {k:state[k] for k in ("version","platform","db","worker","ffmpeg","paused",
                                          "local_only","cost","free_mb","port","compute")}
            result["jobs"] = [{k:j[k] for k in ("created","mime","status")} for j in state["jobs"]]
            return self.json(result,Content_Disposition='attachment; filename="ozaki-check.json"')
        if self.path.startswith("/api/wan-file/"):
            key = self.path.removeprefix("/api/wan-file/")
            if not re.fullmatch(r"[a-f0-9]{24}", key):
                return self.send(code=404)
            with s.gate:
                checksum = s.wan_assets.get(key)
            folder = s.app.root / "wan-results"
            file = folder / ("wan_neutral_" + key + ".mp4")
            if (not checksum or folder.is_symlink() or file.is_symlink() or not file.is_file()
                    or file.stat().st_size > wan_result._MAX_BYTES or digest(file) != checksum):
                return self.send(code=404)
            data = file.read_bytes()
            if self.headers.get("Range"):
                match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers["Range"])
                if not match:
                    return self.send(code=416)
                a = int(match[1])
                b = min(len(data)-1, int(match[2])) if match[2] else len(data)-1
                if a > b:
                    return self.send(code=416)
                return self.send(data[a:b+1], "video/mp4", 206, Accept_Ranges="bytes",
                                 Content_Range=f"bytes {a}-{b}/{len(data)}")
            return self.send(data, "video/mp4", Accept_Ranges="bytes")
        if self.path.startswith("/api/file/"):
            asset = s.app.file(self.path.split("/api/file/",1)[1])
            if asset:
                file,mime = asset
                data = file.read_bytes()
                if self.headers.get("Range"):
                    match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers["Range"])
                    if not match:
                        return self.send(code=416)
                    a = int(match[1])
                    b = min(len(data)-1, int(match[2])) if match[2] else len(data)-1
                    if a > b:
                        return self.send(code=416)
                    return self.send(data[a:b+1],mime,206,Accept_Ranges="bytes",
                                     Content_Range=f"bytes {a}-{b}/{len(data)}")
                return self.send(data,mime,Accept_Ranges="bytes")
        self.send(code=404)

    def do_POST(self):
        app = self.server.app
        result = {}
        try:
            if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
                return self.send(code=415)
            n = int(self.headers.get("Content-Length","0"))
            # Windows may reset a socket closed with unread request data. Bound the
            # drain and never parse a rejected request or expand the 4 KiB JSON limit.
            payload = self.rfile.read(n) if 0 < n <= 65536 else b""
            if not self.authorized(True):
                return self.send(code=403)
            if self.headers.get_content_type() != "application/json":
                return self.send(code=415)
            if not 2 <= n <= 4096:
                return self.send(code=413)
            if len(payload) != n:
                return self.send(code=400)
            body = json.loads(payload)
            spec = {"project":{"name"},"test":{"project","request_id"},
                    "pause":{"paused"},"cancel":{"id"},"backup":set(),"snapshot":set(),
                    "edit":{"plan","revision","choice"}, "rehearsal":set(),
                    "probe":{"port"},"shutdown":set(),"vidu":set(),
                    "wan-graph":{"image","high_model","low_model","high_lora","low_lora","text_encoder","vae","mode"},
                    "wan-run":{"graph","port","confirm","wait_seconds"},
                    "wan-clear":{"confirm"},
                    "wan-result":{"job","port"}}
            if self.server.vidu_setup:
                spec["vidu-link"] = {"key"}
            action = self.path.removeprefix("/api/")
            if action not in spec or self.path != "/api/"+action:
                return self.send(code=404)
            if not isinstance(body,dict) or set(body) != spec[action]:
                raise ValueError("Некорректные параметры.")
            if action == "wan-graph":
                graph = make_graph(**body)
                return self.json(dict(ok=True, graph=graph,
                    message="Граф подготовлен локально. Задание не отправлено, загрузка модели не проверена."))
            if action == "wan-run":
                result = wan_runner.run(body['graph'], body['port'], confirm=body['confirm'],
                                        wait_seconds=body['wait_seconds'], guard_dir=app.root)
                return self.json(dict(ok=result['state'] == 'completed', **result))
            if action == "wan-clear":
                return self.json(wan_runner.clear_guard(app.root, confirm=body['confirm']))
            if action == "wan-result":
                folder = app.root / "wan-results"
                if folder.is_symlink():
                    raise ValueError("Каталог результатов недоступен.")
                folder.mkdir(exist_ok=True)
                output = wan_result.retrieve(body['job'], folder, body['port'])
                file = Path(output['path'])
                match = re.fullmatch(r"wan_neutral_([a-f0-9]{24})\.mp4", file.name)
                if not match or file.parent != folder:
                    raise RuntimeError("Некорректное расположение результата.")
                key = match.group(1)
                with self.server.gate:
                    self.server.wan_assets[key] = output['sha256']
                return self.json(dict(ok=True, file="/api/wan-file/" + key,
                                      bytes=output['bytes'], sha256=output['sha256'],
                                      message=output['detail']))
            if action in ("vidu", "vidu-link"):
                if action == "vidu-link" and not isinstance(body["key"],str):
                    return self.send(code=400)
                outcome = vidu.probe(**body)
                if action == "vidu-link" and outcome["ok"]:
                    self.server.vidu_setup = False
                return self.json(outcome, 200 if outcome["ok"] else 400)
            if action == "project":
                result["id"] = app.create(body["name"])
                msg = "Проект создан."
            elif action == "test":
                result["id"] = app.submit(**body)
                msg = "Тест добавлен в очередь."
            elif action == "pause":
                app.pause(body["paused"])
                msg = "Выдача приостановлена." if body["paused"] else "Очередь запущена."
            elif action == "cancel":
                app.cancel(body["id"])
                msg = "Задание отменено."
            elif action == "backup":
                app.backup()
                msg = "Копия каталога проверена."
            elif action == "snapshot":
                app.snapshot()
                msg = "База и все тестовые файлы сохранены и проверены."
            elif action == "probe":
                msg = app.probe(body["port"])["detail"]
            elif action == "edit":
                app.switch_edit(**body)
                msg = "Порядок планов сохранён. Исходное видео не изменено."
            elif action == "rehearsal":
                checks = result["rehearsal"] = run_rehearsal()
                msg = "Имитация завершена." if checks["ok"] else "Есть ошибки в имитации."
            else:
                msg = "Студия остановлена."
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            self.json(dict(ok=True,message=msg,**result))
        except (ValueError,TypeError,RecursionError) as exc:
            self.json(dict(ok=False,message=str(exc) if type(exc)==ValueError else "Неверный запрос."),400)
        except (OSError,sqlite3.Error,RuntimeError,subprocess.SubprocessError):
            self.json(dict(ok=False,message="Ошибка записи. Проверьте доступ к каталогу и свободное место."),500)


@contextlib.contextmanager
def single_instance(folder):
    folder.mkdir(parents=True,exist_ok=True)
    with (folder/"instance.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield


def self_test():
    # Exercise the bundled trust store without making an external request.
    tls = ssl.create_default_context()
    if not tls.check_hostname or tls.verify_mode != ssl.CERT_REQUIRED:
        raise RuntimeError("TLS verification unavailable")
    with tempfile.TemporaryDirectory() as td:
        with single_instance(Path(td)):
            for fn in ("index.html","app.js","ui.css"):
                if not (WEB/fn).is_file():
                    raise RuntimeError("Отсутствуют файлы интерфейса.")
            svc = Service(td)
            try:
                project = svc.create("Self-test")
                token = identifier()
                job = svc.submit(project,token)
                if svc.submit(project,token) != job:
                    raise RuntimeError("Повторное задание.")
                end = time.monotonic()+120
                while time.monotonic()<end:
                    record = svc.status()["jobs"][0]
                    if record["status"] not in ("running","queued"):
                        break
                    time.sleep(.08)
                if not svc.file(job):
                    raise RuntimeError(record["detail"])
                backup = svc.backup()
                restored = Path(td)/"restored.sqlite3"
                restore(backup,restored)
                with contextlib.closing(sqlite3.connect(restored)) as test:
                    if test.execute("SELECT sha256 FROM jobs WHERE id=?",(job,)).fetchone()[0] != record["sha256"]:
                        raise RuntimeError("Ошибка восстановления.")
                print(json.dumps(dict(ok=True,version=VERSION,asset=record["mime"],restored=True,cost=0)))
            finally:
                svc.close()


def main():
    parser = argparse.ArgumentParser(description="Ozaki Studio")
    parser.add_argument("--data",type=Path,default=default_root())
    parser.add_argument("--port",type=int,default=0)
    parser.add_argument("--no-browser",action="store_true")
    parser.add_argument("--chrome",action="store_true",help="Open the dashboard in the installed Google Chrome")
    parser.add_argument("--setup-vidu",action="store_true",help="Allow one local Vidu credential enrollment")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--self-test",action="store_true")
    group.add_argument("--check-video",type=Path)
    group.add_argument("--restore",type=Path)
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if args.check_video:
        result = media.inspect(args.check_video)
        print(json.dumps(result,indent=2))
        return 0 if result["decoded"] else 1
    if args.restore:
        restore_studio(args.restore, args.data)
        print("Restored into a new directory. Queue paused. " +
              ("Test media verified." if args.restore.is_dir() else "Database only, without media."))
        return 0
    if not 0<=args.port<=65535:
        parser.error("Invalid port")
    with single_instance(args.data), LocalServer(args.port) as httpd:
        httpd.vidu_setup = args.setup_vidu
        httpd.app = Service(args.data)
        try:
            print("Private local session. Open once in your browser:", httpd.url, flush=True)
            if args.chrome and not args.no_browser:
                chrome = next((p for key in ('ProgramFiles','ProgramFiles(x86)','LOCALAPPDATA')
                               if os.environ.get(key) and
                               (p:=Path(os.environ[key])/'Google/Chrome/Application/chrome.exe').is_file()), None)
                if not chrome:
                    raise RuntimeError('Google Chrome не найден.')
                subprocess.Popen([str(chrome),'--new-window',httpd.url],
                                 stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            elif not args.no_browser:
                webbrowser.open(httpd.url)
            httpd.serve_forever(poll_interval=.25)
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
            httpd.app.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError,ValueError,RuntimeError,sqlite3.Error) as err:
        print("Studio:", err, file=sys.stderr)
        sys.exit(1)
