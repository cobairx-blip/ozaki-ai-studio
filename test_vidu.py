"""In-memory HTTP protocol checks. No Windows vault, sockets or live Vidu account."""
import io
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from internal import vidu
from internal.service import Service
from studio import Handler, LocalServer


KEY = "vda_" + "a" * 30
BALANCE = {"remains": [{"type": "metered", "credit_remain": 3}]}


class ViduTest(unittest.TestCase):
    def mock(self, target, **kwargs):
        mocked = patch(target, **kwargs)
        self.addCleanup(mocked.stop)
        return mocked.start()

    def setUp(self):
        self.mock("socket.create_connection", side_effect=AssertionError("unexpected network"))
        self.mock("internal.vidu.vault", side_effect=AssertionError("unexpected credential access"))
        self.mock("internal.vidu.ssl.create_default_context")
        self.read = self.mock("internal.vidu.get_key", return_value=None)
        self.save = self.mock("internal.vidu.save")
        self.https = self.mock("internal.vidu.HTTPSConnection")
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = json.dumps(BALANCE).encode()

    def check_result(self, result, credits=None):
        self.assertIs(result["ok"], credits is not None)
        self.assertEqual(result["credits"], credits)
        self.assertTrue(result["message"])
        self.assertNotIn(KEY, json.dumps(result))

    def test_balance_only_one_authenticated_get(self):
        self.read.return_value = KEY
        self.check_result(vidu.probe(), 3)
        self.https.assert_called_once()
        self.assertEqual(self.https.call_args.args, ("api.vidu.com",))
        self.conn.request.assert_called_once()
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args, ("GET", "/ent/v2/credits"))
        self.assertIsNone(kwargs.get("body"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Token " + KEY)
        self.conn.close.assert_called_once()
        self.save.assert_not_called()

    def test_balance_formats_do_not_count_concurrency(self):
        self.read.return_value = KEY
        for rows, expected in [([], 0), ([{"type": "concurrent", "credit_remain": 200},
                                          {"type": "test", "credit_remain": 7},
                                          *BALANCE["remains"]], 10)]:
            self.response.read.return_value = json.dumps({"remaining_credits": rows, "private": KEY}).encode()
            self.check_result(vidu.probe(), expected)

    def test_missing_or_existing_credential_never_triggers_link(self):
        self.check_result(vidu.probe())
        for bad_key in ("", "invalid", True, KEY + "\n"):
            self.check_result(vidu.probe(bad_key))
        self.read.return_value = KEY
        self.check_result(vidu.probe(KEY))
        self.read.side_effect = OSError(KEY)
        self.check_result(vidu.probe())
        self.https.assert_not_called()
        self.save.assert_not_called()

    def test_http_errors_no_save_no_retry_no_echo(self):
        self.response.read.return_value = json.dumps({"error": KEY}).encode()
        for i, status in enumerate((401, 403, 429, 302, 503), 1):
            with self.subTest(status=status):
                self.response.status = status
                self.check_result(vidu.probe(KEY))
                self.assertEqual(self.conn.request.call_count, i)
        self.conn.request.side_effect = TimeoutError(KEY)
        self.check_result(vidu.probe(KEY))
        self.save.assert_not_called()

    def test_malformed_or_untrusted_credit_responses(self):
        for body in (b"?", b" " * 262145 + b'{"remains":[]}', b"{}",
                     b'{"error":true,"remains":[]}', b'{"remains":[{"type":"unknown","credit_remain":3}]}',
                     b'{"remains":[{"type":"test","credit_remain":true}]}',
                     b'{"remains":[{"type":"metered","credit_remain":-1}]}'):
            self.response.read.return_value = body
            self.check_result(vidu.probe(KEY))
        self.save.assert_not_called()

    def test_save_only_after_valid_balance(self):
        self.save.side_effect = OSError(KEY)
        self.check_result(vidu.probe(KEY))
        self.save.assert_called_once_with(KEY)
        self.save.side_effect = None
        self.response.read.return_value = b'{"remaining_credits":[]}'
        self.check_result(vidu.probe(KEY), 0)
        self.assertEqual(self.save.call_count, 2)

    def make_server(self):
        # Exercise the real HTTP handler with in-memory streams and no listening port.
        self.mock("socket.socket").return_value.getsockname.return_value = ("127.0.0.1", 50001)
        self.mock("socket.getfqdn", return_value="localhost")
        self.server = LocalServer()
        self.addCleanup(self.server.server_close)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.server.app = Service(temp.name)
        self.addCleanup(self.server.app.close)

    def send(self, path, body=None, **overrides):
        s = self.server
        request, response = Mock(), bytearray()
        payload = json.dumps(body).encode() if body is not None else b""
        headers = {"Host": s.host, "Origin": s.origin, "Cookie": s.cookie_name + "=" + s.cookie,
                   "X-Ozaki": s.csrf, "Content-Type": "application/json",
                   "Content-Length": str(len(payload)), **overrides}
        verb = "POST" if body is not None else "GET"
        lines = [f"{verb} /api/{path} HTTP/1.0", *(f"{k}: {v}" for k, v in headers.items()), "", ""]
        request.makefile.return_value = io.BytesIO("\r\n".join(lines).encode() + payload)
        request.sendall.side_effect = response.extend
        Handler(request, ("127.0.0.1", 50002), s)
        self.assertNotIn(KEY.encode(), response)
        head, raw = response.split(b"\r\n\r\n", 1)
        return int(head.split()[1]), raw

    def test_protected_routes_and_no_automatic_checks(self):
        self.make_server()
        self.assertIs(self.server.vidu_setup, False)
        for path in ("status", "report"):
            self.assertEqual(self.send(path)[0], 200)
        for path in ("vidu", "vidu-link", "vidu-generate"):
            self.assertEqual(self.send(path)[0], 404)
        self.assertEqual(self.send("vidu-generate", {})[0], 404)
        self.assertEqual(self.send("vidu-link", {"key": KEY})[0], 404)
        self.assertEqual(self.send("vidu", {"key": KEY})[0], 400)
        self.server.vidu_setup = True
        for invalid in ({}, {"key": None}, {"key": KEY, "url": "disabled"}):
            self.assertEqual(self.send("vidu-link", invalid)[0], 400)
        for path, body in (("vidu", {}), ("vidu-link", {"key": KEY})):
            for missing in ("Cookie", "Origin", "X-Ozaki"):
                self.assertEqual(self.send(path, body, **{missing: ""})[0], 403)
        self.read.assert_not_called()
        self.save.assert_not_called()
        self.https.assert_not_called()

    def test_link_is_one_shot_and_private(self):
        self.make_server()
        self.server.vidu_setup = True
        self.response.status = 401
        status, body = self.send("vidu-link", {"key": KEY})
        self.assertIn(status, (200, 400))
        self.check_result(json.loads(body))
        self.assertTrue(self.server.vidu_setup)
        self.save.assert_not_called()
        self.response.status = 200
        status, body = self.send("vidu-link", {"key": KEY})
        self.assertEqual(status, 200)
        self.check_result(json.loads(body), 3)
        self.assertFalse(self.server.vidu_setup)
        self.assertEqual(self.send("vidu-link", {"key": KEY})[0], 404)
        self.read.return_value = KEY
        status, body = self.send("vidu", {})
        self.assertEqual(status, 200)
        self.check_result(json.loads(body), 3)
        self.save.assert_called_once_with(KEY)
        for path in ("status", "report"):
            status, raw = self.send(path)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["jobs"], [])
        self.assertEqual(self.conn.request.call_count, 3)
