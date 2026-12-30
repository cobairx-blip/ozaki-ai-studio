import json
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from internal import rehearsal as r
from internal.catalog import DB


class RehearsalTest(unittest.TestCase):
    def test_offline_repeat(self):
        with patch("socket.socket", side_effect=AssertionError("unexpected network")):
            result = r.run_rehearsal()
            self.assertEqual(result, r.run_rehearsal())
        self.assertTrue(result["ok"] and result["simulation"])
        self.assertEqual(result["cost_usd"], 0)
        self.assertEqual(json.loads(json.dumps(result)), result)
        self.assertEqual({c["id"] for c in result["checks"]}, {
            "profile_flux", "profile_wan",
            "zero_budget", "lost_reply", "reconcile", "isolation_a", "isolation_b",
            "integrity", "revocation", "expiry", "cleanup_replay"})

    def test_unconfirmed_grant_expires_even_without_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "registry.sqlite3"
            with closing(DB(path)) as db:
                r._init(db)
                for price in (1e-25, -1, "0", False, None, float("nan"), float("inf")):
                    self.assertRaises(PermissionError, r._submit, db, "A", "job", 1, 5, price)
                self.assertFalse(db.query("SELECT * FROM requests"))
                with self.assertRaises(TimeoutError):
                    r._submit(db, "A", "job", 1, 5, drop_reply=True)
                self.assertRaises(PermissionError, r._collect, db, "A", "job", 2)
                self.assertRaises(PermissionError, r._submit, db, "B", "job", 2, 5)
                self.assertRaises(PermissionError, r._submit, db, "A", "job", 2, 6)
                resource = db.query("SELECT id FROM resources")[0]["id"]
            self.assertEqual(r._sweep(path, 4), set())
            self.assertEqual(r._sweep(path, 5), {resource})
            self.assertFalse(list(path.parent.glob("*.bin")))
            with closing(DB(path)) as db:
                self.assertRaises(PermissionError, r._submit, db, "A", "job", 6, 9)
                self.assertFalse(db.query("SELECT * FROM resources"))

    def test_failure_is_redacted(self):
        with patch.object(r, "_sweep", side_effect=OSError("sensitive path")):
            result = r.run_rehearsal()
        self.assertFalse(result["ok"])
        self.assertNotIn("sensitive path", str(result))
        self.assertFalse(result["checks"][-1]["ok"])
