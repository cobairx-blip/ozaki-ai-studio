"""HTTP checks on loopback, a temporary catalog and generated calibration files only."""
import http.client
import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from internal import media
from internal.service import Service
from studio import LocalServer


class AppTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.http = LocalServer()
        self.app = self.http.app = Service(self.root)
        self.addCleanup(self.app.close)
        self.addCleanup(self.http.server_close)
        thread = threading.Thread(target=self.http.serve_forever, args=(.02,),daemon=True)
        thread.start()
        self.addCleanup(self.http.shutdown)
        self.cookie = ""
        route = "/start/" + self.http.claim
        self.assertEqual(self.send(route)[0],303)
        self.assertEqual(self.send(route,Cookie="")[0],403)

    def send(self, path, payload=None, **headers):
        client = http.client.HTTPConnection(self.http.host, timeout=10)
        base = {"Cookie":self.cookie,"Content-Type":"application/json",
                "X-Ozaki":self.http.csrf,"Origin":self.http.origin}
        client.request("GET" if payload is None else "POST",path,
                       None if payload is None else json.dumps(payload),{**base,**headers})
        res = client.getresponse()
        if res.status == 303:
            self.cookie = res.getheader("Set-Cookie").split(";")[0]
        body = res.read()
        client.close()
        return res.status,body

    def post(self, path, **kwargs):
        status,raw = self.send("/api/"+path,kwargs)
        self.assertEqual(status,200,raw)
        return json.loads(raw)

    def test_session_and_limits(self):
        status, page = self.send("/")
        self.assertEqual(status,200)
        self.assertIn(self.http.csrf.encode(),page)
        self.assertNotIn(b"OZ_SESSION_TOKEN",page)
        for path in ["/app.js","/ui.css","/api/status"]:
            self.assertEqual(self.send(path)[0],200)
        self.assertEqual(self.send("/api/status",Cookie="")[0],403)
        self.assertEqual(self.send("/api/status",Host="localhost")[0],403)
        for bad in [{"Origin":"null"},{"X-Ozaki":""},{"Cookie":""}]:
            self.assertEqual(self.send("/api/pause",dict(paused=True),**bad)[0],403)
        self.assertEqual(self.send("/api/pause",dict(paused=1))[0],400)
        self.assertEqual(self.send("/api/probe",dict(port=-1))[0],400)
        self.assertEqual(self.send("/api/probe",dict(port=8188,host="host"))[0],400)
        self.assertEqual(self.send("/api/project",dict(name="A"*5000))[0],413)
        self.assertEqual(self.send("/api/prompt",{})[0],404)
        self.assertEqual(self.send("/api/file/../studio.sqlite3")[0],404)
        self.assertEqual(self.send("/studio.sqlite3")[0],404)

    def test_brief_not_in_diagnostic_report_or_queue(self):
        path = self.root / "brief.json"
        path.write_text(json.dumps({"title":"private title","text":"not for export"}), encoding="utf-8")
        self.app.brief = self.app._brief()
        self.assertEqual(json.loads(self.send("/api/status")[1])["brief"]["title"], "private title")
        report = self.send("/api/report")[1]
        for value in [b"brief", b"private title", b"not for export"]:
            self.assertNotIn(value, report)
        self.assertEqual(self.app.status()["jobs"], [])
        self.assertEqual(self.send("/brief.json")[0],404)
        path.write_text("malformed", encoding="utf-8")
        self.assertIsNone(self.app._brief())

    def test_pilot_cut_boundaries(self):
        self.assertEqual(self.send("/api/pilot", Cookie="")[0], 403)
        status, raw = self.send("/api/pilot")
        self.assertEqual(status, 200)
        pilot = json.loads(raw)
        self.assertEqual(pilot, json.loads((Path(__file__).parent / "web/afterimage.json").read_bytes()))
        self.assertEqual(pilot["id"], "afterimage-s02-v18-r1")
        self.assertEqual((pilot["source"]["frames"], pilot["source"]["fps"]), (1824, 24))
        spans = {s["id"]: (s["in"], s["out"]) for s in pilot["shots"]}
        order = ["S10", "S20", "S30", "S40", "S50", "S60"]
        bounds = [326, 365, 420, 457, 518, 543, 565]
        self.assertEqual(len(pilot["shots"]), len(order))
        self.assertEqual(spans, dict(zip(order, zip(bounds, bounds[1:]))))
        for choice, length in (("A", 239), ("B", 202)):
            sequence = pilot["cuts"][choice]["shots"]
            self.assertEqual(sequence, order if choice == "A" else [k for k in order if k != "S30"])
            self.assertEqual(sum(spans[k][1] - spans[k][0] for k in sequence), length)

    def test_story_plan_has_its_own_clock(self):
        plan = json.loads(self.send("/api/pilot")[1])
        draft = plan["treatment"]
        self.assertEqual(draft["status"], "proposal")
        self.assertEqual(set(plan["cuts"]), {"A", "B"})
        self.assertEqual(len(draft["beats"]), 9)
        end = 0
        for index, beat in enumerate(draft["beats"], 1):
            self.assertEqual(beat["id"], f"C{index:02}")
            self.assertEqual(end, beat["in"])
            self.assertTrue(beat["action"] and beat["sound"])
            self.assertGreater(beat["out"], end)
            end = beat["out"]
        self.assertEqual(end, draft["frames"])
        self.assertEqual(end, draft["fps"] * 26)

    def test_edit_revision_rollback_and_privacy(self):
        plan = "afterimage-s02-v18-r1"
        edit = dict(plan=plan, revision=0, choice="B")
        def current():
            return json.loads(self.send("/api/status")[1])["edit"]
        self.assertEqual(current(), dict(plan=plan, revision=0, choice="A"))
        self.assertEqual(self.send("/api/edit", edit)[0], 400)
        pin = "AB" * 32
        (self.root / "brief.json").write_text(json.dumps(
            dict(title="test title", text="test note", source_sha256=pin)), encoding="utf-8")
        self.app.brief = self.app._brief()
        self.assertEqual(self.app.brief["source_sha256"], pin.lower())
        self.assertEqual(self.send("/api/edit", edit, **{"X-Ozaki": ""})[0], 403)
        for invalid in (dict(plan="other"), dict(revision=False), dict(revision=-1),
                        dict(choice="A"), dict(choice="C"), dict(source_sha256=pin)):
            self.assertEqual(self.send("/api/edit", {**edit, **invalid})[0], 400)
        self.assertTrue(self.post("edit", **edit)["ok"])
        self.assertEqual(current(), dict(plan=plan, revision=1, choice="B"))
        self.assertTrue(self.post("edit", plan=plan, revision=1, choice="A")["ok"])
        self.assertEqual(self.send("/api/edit", edit)[0], 400)  # Stale tab after A → B → A.
        self.assertEqual(current(), dict(plan=plan, revision=2, choice="A"))
        report = self.send("/api/report")[1].decode().lower()
        for value in (pin.lower(), "source_sha256", "test title", "test note", "afterimage", '"edit"'):
            self.assertNotIn(value, report)
        self.assertEqual(self.app.status()["jobs"], [])

    def test_rehearsal_api_isolated(self):
        self.assertEqual(self.send("/api/rehearsal", {}, Origin="null")[0], 403)
        self.assertEqual(self.send("/api/rehearsal", {"cost": 1})[0], 400)
        before = self.app.status()
        result = self.post("rehearsal")["rehearsal"]
        self.assertTrue(result["simulation"] and result["ok"])
        self.assertEqual(result["cost_usd"], 0)
        self.assertTrue(all(c["ok"] and c["label"] for c in result["checks"]))
        self.assertTrue({"zero_budget", "reconcile", "integrity", "expiry", "profile_wan", "profile_flux"}
                        <= {c["id"] for c in result["checks"]})
        after = self.app.status()
        for key in ("jobs", "projects", "edit", "cost", "compute"):
            self.assertEqual(before[key], after[key])

    def test_queue_and_files(self):
        key = self.post("project",name="Приватный проект")["id"]
        self.post("pause",paused=True)
        first = self.post("test",project=key,request_id="test-job-0001")["id"]
        self.assertEqual(first,self.post("test",project=key,request_id="test-job-0001")["id"])
        self.assertEqual(self.app.status()["jobs"][0]["status"],"queued")
        self.post("cancel",id=first)
        self.assertEqual(self.app.status()["jobs"][0]["status"],"cancelled")
        self.app.binary = None
        second = self.post("test",project=key,request_id="test-job-0002")["id"]
        self.post("pause",paused=False)
        for _ in range(100):
            if self.app.file(second):
                break
            time.sleep(.03)
        route = "/api/file/"+second
        self.assertEqual(self.send(route,Range="bytes=0-5"),(206,b"GIF89a"))
        self.assertEqual(self.send(route,Cookie="")[0],403)
        self.assertEqual(self.send(route,Range="bytes=99999999-")[0],416)
        report = self.send("/api/report")[1]
        self.assertNotIn("Приватный проект".encode(),report)
        self.assertEqual(json.loads(report)["cost"],0)
        self.post("backup")
        self.assertEqual(len(self.app.status()["backups"]),1)
        self.app.file(second)[0].write_bytes(b"changed")
        self.assertEqual(self.send(route)[0],404)

    def test_restart(self):
        with tempfile.TemporaryDirectory() as td:
            svc = Service(td)
            try:
                svc.pause(True)
                target = svc.create("Pending")
                job = svc.submit(target,"request-12345")
                svc.db.exec("UPDATE jobs SET status='running' WHERE id=?",job)
            finally:
                svc.close()
            svc = Service(td)
            try:
                self.assertTrue(svc.paused())
                self.assertEqual(svc.status()["jobs"][0]["status"],"interrupted")
                self.assertEqual(svc.submit(target,"request-12345"),job)
            finally:
                svc.close()

    def test_ffmpeg(self):
        binary = media.ffmpeg()
        if not binary:
            self.skipTest("No FFmpeg")
        target = self.root/"private.mp4"
        media.render(binary,target,lambda:False)
        result = media.inspect(target)
        self.assertNotIn("private.mp4",str(result))
        self.assertTrue(result["decoded"])
        if shutil.which("ffprobe"):
            self.assertEqual([x["codec_name"] for x in result["streams"]],["h264","aac"])
            self.assertAlmostEqual(float(result["format"]["duration"]),3,places=1)
        target.write_bytes(b"not a film")
        with self.assertRaises(ValueError) if shutil.which("ffprobe") else self.subTest(invalid=True):
            self.assertFalse(media.inspect(target)["decoded"])


if __name__ == "__main__":
    unittest.main()
