import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from internal import media
from internal.catalog import digest
from internal.service import Service
from internal.snapshot import restore_studio
from studio import LocalServer, single_instance


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="Ozaki CPU Тест ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.svc = self.start("catalog")
        self.project = self.svc.status()["projects"][0]["id"]

    def start(self, name):
        service = Service(self.root / name)
        self.addCleanup(service.close)
        service.binary = None
        return service

    def wait(self, condition):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(.025)
        self.fail("worker timeout")

    def finish(self):
        key = self.svc.submit(self.project, "render-001")
        self.wait(lambda: self.svc.file(key))
        return key

    def test_bundle_roundtrip_pause_and_no_overwrite(self):
        key = self.finish()
        expected = digest(self.svc.file(key)[0])
        self.svc.pause(True)
        pending = self.svc.submit(self.project, "pending-01")
        self.svc.db.exec("UPDATE jobs SET status='running' WHERE id=?", pending)
        bundle = self.svc.snapshot()
        self.assertTrue(self.svc.status()["backups"][0]["bundle"])
        moved = bundle.rename(self.root / "copied.ozaki")
        target = self.root / "restored"
        restore_studio(moved, target)
        with self.assertRaises(FileExistsError):
            restore_studio(moved, target)
        copy = self.start("restored")
        self.assertTrue(copy.paused())
        self.assertEqual(digest(copy.file(key)[0]), expected)
        self.assertEqual(copy.status()["jobs"][0]["status"], "interrupted")
        self.assertEqual(copy.submit(self.project, "render-001"), key)

    def test_database_only_restores_paused_with_no_broken_links(self):
        key = self.finish()
        backup = self.svc.backup()
        before = digest(backup)
        restore_studio(backup, self.root / "restored")
        self.assertEqual(before, digest(backup))
        copy = self.start("restored")
        self.assertTrue(copy.paused())
        job = copy.status()["jobs"][0]
        self.assertEqual((job["id"], job["file"], job["status"]), (key, "", "done"))
        self.assertIsNone(copy.file(key))
        with self.assertRaises(FileExistsError):
            restore_studio(backup, self.root / "restored")

    def test_incompatible_sqlite_rejected_before_publication(self):
        source = self.root / "other.sqlite3"
        with closing(sqlite3.connect(source)) as db:
            db.execute("CREATE TABLE unrelated(k)")
        with self.assertRaises(ValueError):
            restore_studio(source, self.root / "restore")
        self.assertFalse((self.root / "restore/studio.sqlite3").exists())

    def test_corrupt_components_never_publish(self):
        key = self.finish()
        bundle = self.svc.snapshot()
        for artifact in [bundle / "manifest.json", bundle / "outputs" / (key + ".gif"),
                         bundle / "studio.sqlite3"]:
            with self.subTest(part=artifact.suffix):
                data = artifact.read_bytes()
                artifact.write_bytes(b"broken")
                with self.assertRaises((sqlite3.Error, ValueError)):
                    restore_studio(bundle, self.root / "target")
                self.assertFalse((self.root / "target").exists())
                artifact.write_bytes(data)

    def test_changed_output_fails_closed(self):
        key = self.finish()
        self.assertTrue(self.svc.status()["jobs"][0]["file"])
        self.svc.file(key)[0].write_bytes(b"changed")
        self.assertFalse(self.svc.status()["jobs"][0]["file"])
        with self.assertRaises(ValueError):
            self.svc.snapshot()
        self.assertEqual(self.svc.status()["backups"], [])

    def test_full_queue_concurrent_replay_and_project_boundary(self):
        self.svc.pause(True)
        with ThreadPoolExecutor(max_workers=5) as pool:
            ids = list(pool.map(lambda _: self.svc.submit(self.project, "shared-id"), range(20)))
        self.assertEqual(len(set(ids)), 1)
        with self.assertRaises(ValueError):
            self.svc.submit(self.svc.create("Другой"), "shared-id")
        for i in range(31):
            self.svc.submit(self.project, f"queued-id-{i}")
        with self.assertRaises(ValueError):
            self.svc.submit(self.project, "overflow")
        self.assertEqual(self.svc.submit(self.project, "shared-id"), ids[0])
        self.svc.cancel(ids[0])
        self.svc.submit(self.project, "now-fits")

    def test_cancellation_during_render_and_recovery(self):
        started, resume = threading.Event(), threading.Event()
        def hold(_binary, path, cancelled):
            path.write_bytes(b"unused")
            started.set()
            resume.wait(4)
            return "ok"
        with patch.object(media, "render", hold):
            key = self.svc.submit(self.project, "cancel-running")
            self.assertTrue(started.wait(3))
            self.svc.cancel(key)
            resume.set()
            self.wait(lambda: not list(self.svc.outputs.glob("*.part")))
        self.assertFalse(list(self.svc.outputs.iterdir()))
        self.assertEqual(self.svc.status()["jobs"][0]["status"], "cancelled")
        self.finish()

    def test_temporary_busy_and_malformed_job_do_not_block_queue(self):
        self.svc.pause(True)
        self.svc.submit(self.project, "bad-record")
        self.svc.db.exec("UPDATE jobs SET id='bad'")
        claim = self.svc.claim
        first = threading.Event()
        def transient():
            if not first.is_set():
                first.set()
                raise sqlite3.OperationalError("busy")
            return claim()
        with patch.object(self.svc, "claim", transient):
            self.svc.pause(False)
            self.finish()
        self.assertTrue(first.is_set())
        self.assertEqual(self.svc.status()["jobs"][-1]["status"], "error")
        for name, source in [("db-copy", self.svc.backup()), ("bundle-copy", self.svc.snapshot())]:
            restore_studio(source, self.root / name)
            copy = self.start(name)
            self.assertEqual([j["status"] for j in copy.status()["jobs"]], ["done", "error"])
            self.assertTrue(copy.paused())

    def test_unrecoverable_catalog_not_advertised_as_backup(self):
        key = self.finish()
        self.svc.db.exec("UPDATE jobs SET sha256='bad' WHERE id=?", key)
        with self.assertRaises(ValueError):
            self.svc.backup()
        self.assertEqual(self.svc.status()["backups"], [])

    def test_one_instance_per_folder_and_different_session_names(self):
        folder = self.root / "lock"
        with single_instance(folder):
            with self.assertRaises(OSError), single_instance(folder):
                self.fail("second lock acquired")
        with single_instance(folder), LocalServer() as one, LocalServer() as two:
            self.assertNotEqual(one.cookie_name, two.cookie_name)
            self.assertEqual(one.server_address[0], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
