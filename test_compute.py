"""Offline protocol tests. Every HTTP request terminates in this process."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import os
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zlib

from internal import compute as c

JOB = "13374242-ff23-4083-8547-2613e823876a"
PREVIEW = "ComfyUI_temp_abcde_00001_.png"
HISTORY = "/history/" + JOB
VIEW = "/view?type=temp&filename=" + PREVIEW
NODE = "/object_info/"


def png(pixel=b"\x00\xff\xff"):
    def chunk(label, data):
        return struct.pack(">I", len(data)) + label + data + struct.pack(">I", zlib.crc32(label + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
            + chunk(b"tEXt", b"label\0private-info")
            + chunk(b"IDAT", zlib.compress((b"\0" + pixel*64)*64)) + chunk(b"IEND", b""))


def loader(name, field, choices):
    return {name: {"input": {"required": {field: [choices, {}]}}}}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.log.append((self.command, self.path, body))
        obj = self.server.routes.get((self.command, self.path), 404)
        if callable(obj):
            obj = obj()
        if type(obj) is int:
            self.send_response(obj)
            if obj == 302:
                self.send_header("Location", "/forbidden")
            self.end_headers()
            return
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass

    do_POST = do_GET


class Protocol(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dest = Path(self.temp.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        self.port = self.server.server_port
        self.server.log = []
        self.server.routes = self.routes = {
            ("GET", "/system_stats"): {"system": {"argv": ["private-info"]}, "devices": [
                {"type": "cpu", "vram_total": 32768 << 20},
                {"type": "cuda", "name": "private-info", "vram_total": 8192 << 20},
                {"type": "cuda", "name": "private-info", "vram_total": 24576 << 20}]},
            ("GET", NODE+"CheckpointLoaderSimple"): loader("CheckpointLoaderSimple", "ckpt_name",
                ["private-info/FLUX.1-dev.safetensors", "swan.pt", "wan/base.pt"]),
            ("GET", NODE+"UNETLoader"): loader("UNETLoader", "unet_name",
                ["private-info\\FLUX.1-dev.safetensors", "WAN2.2_I2V.safetensors"]),
            ("GET", NODE+"EmptyImage"): {"EmptyImage":{"python_module":"nodes"}},
            ("GET", NODE+"PreviewImage"): {"PreviewImage":{"python_module":"nodes"}},
            ("GET", "/prompt"): {"exec_info":{"queue_remaining":0}},
            ("POST", "/prompt"): {"prompt_id": JOB},
            ("GET", HISTORY): {JOB: {"status":{"completed":True,"status_str":"success"},
                "outputs":{"2":{"images":[{"filename":PREVIEW,"type":"temp","subfolder":""}]}}}},
            ("GET", VIEW): png()
        }
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def tech(self):
        return c.tech_test(self.dest, self.port, confirm=True)

    def sent(self):
        return [json.loads(body) for method, path, body in self.server.log if method == "POST"]

    def test_probe_no_names_or_external_proxy(self):
        with patch.dict(os.environ, {"HTTP_PROXY":"http://127.0.0.1:1", "NO_PROXY":""}):
            result = c.probe(self.port)
        self.assertEqual(set(result), set("online gpu device vram_mb models wan flux state detail".split()))
        self.assertEqual(result["state"], "detected")
        self.assertTrue(result["online"] and result["gpu"] and result["wan"] and result["flux"])
        self.assertEqual((result["device"], result["vram_mb"], result["models"]), ("CUDA", 24576, 4))
        self.assertNotIn("private-info", json.dumps(result))
        self.assertEqual([path for method,path,body in self.server.log if method == "GET" and not body],
            ["/system_stats", NODE+"CheckpointLoaderSimple", NODE+"UNETLoader"])
        self.assertFalse(self.sent())

    def test_invalid_ports(self):
        for bad in (True, 0, 65536, "8188", "127.0.0.1:8188", None, -2):
            self.assertEqual(c.probe(bad)["state"], "invalid_port")
            self.assertFalse(c.tech_test(self.dest, bad, confirm=True)["ok"])
        self.assertFalse(self.server.log)

    def test_cpu_and_missing_model(self):
        self.routes["GET", "/system_stats"]["devices"] = [{"type":"cpu", "vram_total": 1024**3}]
        self.routes["GET", NODE+"UNETLoader"] = loader("UNETLoader","unet_name",[])
        result = c.probe(self.port)
        self.assertEqual((result["device"], result["gpu"], result["vram_mb"], result["wan"]), ("CPU", False, 0, False))
        self.routes["GET", NODE+"UNETLoader"] = 404
        self.assertEqual(c.probe(self.port)["state"], "partial")

    def test_no_redirect_even_for_post(self):
        self.routes["POST", "/prompt"] = 302
        self.assertEqual(self.tech()["state"], "submitted_error")
        self.assertEqual(len(self.sent()), 1)
        self.routes["GET", "/system_stats"] = 302
        self.assertFalse(c.probe(self.port)["online"])
        self.assertNotIn("/forbidden", [path for _,path,_ in self.server.log])

    def test_limits(self):
        for invalid in (b"x", {}, {"devices": None}, b"X"*(c._LIMIT+1)):
            self.routes["GET", "/system_stats"] = invalid
            self.assertFalse(c.probe(self.port)["online"])
        self.routes["GET", "/system_stats"] = lambda: time.sleep(0.2) or {}
        with patch.object(c, "_TIMEOUT", 0.04):
            self.assertEqual(c.probe(self.port)["state"], "offline")

    def test_fails_closed(self):
        for invalid in [False, 1, "true", None]:
            self.assertFalse(c.tech_test(self.dest, self.port, confirm=invalid)["ok"])
        self.assertFalse(self.server.log)
        self.routes["GET", "/prompt"] = {"exec_info":{"queue_remaining":1}}
        self.assertEqual(self.tech()["state"], "busy")
        self.routes["GET", NODE+"PreviewImage"] = {"PreviewImage":{"python_module":"custom_nodes.foo"}}
        self.assertEqual(self.tech()["state"], "unsupported")
        self.assertFalse(self.sent())

    def test_fixed_graph_validated_png(self):
        result = self.tech()
        self.assertTrue(result["ok"])
        self.assertNotIn(str(self.dest), json.dumps(result))
        saved = (self.dest / result["file"]).read_bytes()
        self.assertNotIn(b"private-info", saved)
        self.assertEqual(c._clean_preview(saved), saved)
        self.assertEqual(self.sent(), [{"prompt":{
            "1":{"class_type":"EmptyImage","inputs":{"width":64,"height":64,"batch_size":1,"color":65535}},
            "2":{"class_type":"PreviewImage","inputs":{"images":["1",0]}}}}])

    def test_untrusted_identifiers(self):
        self.routes["GET", HISTORY][JOB]["outputs"]["2"]["images"][0]["filename"] = "../secret.png"
        self.assertEqual(self.tech()["state"], "preview_error")
        self.routes["POST","/prompt"] = {"prompt_id":"../secret"}
        self.assertEqual(self.tech()["state"], "submitted_error")
        self.assertFalse(any("secret" in path for _,path,_ in self.server.log))
        self.assertFalse(list(self.dest.iterdir()))

    def test_failed_job_and_invalid_image(self):
        for bad in (b"not png", png()[:-5], png(b"\0\0\0")):
            self.routes["GET", VIEW] = bad
            self.assertEqual(self.tech()["state"], "preview_error")
        self.routes["GET", HISTORY][JOB]["status"] = {"status_str":"error", "completed":False}
        self.assertEqual(self.tech()["state"], "failed")
        self.assertFalse(list(self.dest.iterdir()))

    def test_simulation_and_validation_never_approve_execution(self):
        p = {"family":"wan","min_vram_mb":8192}
        for mode in ("offline","error","cpu","low_vram","gpu"):
            result = c.validate_profile(p, c.simulate(mode))
            self.assertEqual(result["ok"], mode == "gpu")
            self.assertFalse(result["can_run"])
        for extra in ({"cost":0.01},{"executor":"cloud"},{"graph":{}},{"min_vram_mb":-1},{"family":"other"}):
            self.assertFalse(c.validate_profile({**p, **extra}, c.simulate("gpu"))["ok"])
        self.assertFalse(self.server.log)


if __name__ == "__main__":
    unittest.main()
