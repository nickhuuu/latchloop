"""Exercise the actual HTTP interface, not mocks."""

from http.client import HTTPConnection
import json
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from latchloop.runtime import Runtime
from latchloop.server import LabServer
from latchloop.simulation import DemoClock
from latchloop.wire import wire_demo


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TemporaryDirectory()
        cls.clock = DemoClock()
        cls.httpd = LabServer(Runtime(cls.tmp.name, clock=cls.clock), 0)
        cls.worker = Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": .05})
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.worker.join(timeout=3)
        cls.tmp.cleanup()

    def request(self, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=4)
        try:
            default = {"Content-Type": "application/json"}
            conn.request("POST" if body is not None else "GET", path,
                         None if body is None else json.dumps(body), default | (headers or {}))
            reply = conn.getresponse()
            data = reply.read().decode()
            if reply.getheader("Content-Type").startswith("application/json"):
                data = json.loads(data)
            return reply.status, data
        finally:
            conn.close()

    def test_lab_interface(self):
        for path, expected in (("/", "Recovery lab"), ("/app.css", ".meters"), ("/app.js", "async function api")):
            status, payload = self.request(path)
            self.assertEqual(status, 200)
            self.assertIn(expected, payload)
        self.assertEqual(self.request("/unknown")[0], 404)

    def test_browser_flow_via_api_and_approval_replay(self):
        s, data = self.request("/api/runs", {"scenario":"atlas", "command_id":"http:create"})
        self.assertEqual(s, 200)
        r = data["run"]
        path = "/api/runs/" + r["id"]
        payload = {"revision":1, "digest":r["digest"], "command_id":"http:approve"}
        self.assertEqual(self.request(path + "/approve", payload)[0], 200)
        self.assertEqual(self.request(path + "/approve", payload)[0], 200)
        interrupted = self.request(path + "/step", {"fault":"interrupt"})[1]["run"]
        self.assertEqual(interrupted["phase"], "delivering")
        self.assertEqual(len(interrupted["publications"]), 1)
        self.assertEqual(self.request(path + "/step", {"fault":"none"})[0], 409)
        self.clock.advance(5)
        final = self.request(path + "/step", {"fault":"none"})[1]["run"]
        self.assertEqual(final["phase"], "done")
        self.assertEqual(final["journal"]["events"], 5)
        self.assertEqual(final["publications"], interrupted["publications"])
        self.assertEqual(self.request(path)[1]["journal"], final["journal"])
        self.assertEqual(self.request("/api/runs")[1]["runs"][0]["id"], r["id"])

    def test_rejects_unknown_or_unexpected_fields(self):
        self.assertEqual(self.request("/api/runs", {"scenario":"atlas"})[0], 400)
        self.assertEqual(self.request("/api/runs", {"scenario":"atlas", "command_id":"x","extra":"x"})[0], 400)
        self.assertEqual(self.request("/api/runs/" + "a" * 32)[0], 404)
        self.assertEqual(self.request("/api/runs", {}, {"Content-Type":"text/plain"})[0], 400)
        self.assertEqual(self.request("/api/runs", None, {"Origin":"null"})[0], 403)

    def test_real_http_disconnect_after_commit(self):
        result = wire_demo()
        self.assertIn(result["first_reply"], ("RemoteDisconnected", "ConnectionResetError"))
        self.assertEqual(result["before_retry"], "delivering")
        self.assertIsNone(result["receipt_before_retry"])
        self.assertEqual(result["after_retry"], "done")
        self.assertEqual(result["posts_before_retry"], 1)
        self.assertEqual(result["posts_after_retry"], 1)
        self.assertEqual(result["attempts"], 2)
        self.assertTrue(result["reused"] and result["receipt_matches_original"])
