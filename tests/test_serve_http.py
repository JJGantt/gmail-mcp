"""The shared HTTP server and the caller's session id: the token gate, /healthz, the Host check, and
send_email watching a reply for the session named in X-Hub-Session-Id.

Run: .venv/bin/python -m unittest discover -s tests
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["GMAIL_MCP_TOKEN"] = "test-token"

import ops_report  # noqa: E402

ops_report._off = True  # a test's failures are not the service's: nothing here goes to the live responder
import gmail_mcp  # noqa: E402
import serve_http  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

HDR = {"accept": "application/json, text/event-stream", "content-type": "application/json",
       "authorization": "Bearer test-token"}


def rpc(id_, method, params=None):
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}


def result(resp):
    for line in resp.text.splitlines():
        if line.startswith("data: "):
            return json.loads(line[6:])
    return resp.json()


class FakeGmail:
    """Just enough of the Gmail client for send_email: send answers with a message in a thread."""
    def users(self): return self
    def messages(self): return self
    def send(self, userId, body): return self
    def execute(self): return {"id": "m1", "threadId": "t1"}


class ServeHttp(unittest.TestCase):
    # The SDK's session manager runs once per process, so the whole class shares one app.
    @classmethod
    def setUpClass(cls):
        serve_http.TOKEN = "test-token"
        cls.client = TestClient(serve_http.build_app(), base_url=f"http://127.0.0.1:{serve_http.PORT}")
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def session(self, extra=None):
        h = {**HDR, **(extra or {})}
        r = self.client.post("/mcp", headers=h, json=rpc(1, "initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}))
        self.assertEqual(r.status_code, 200)
        h["mcp-session-id"] = r.headers["mcp-session-id"]
        self.client.post("/mcp", headers=h, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        return h

    def test_refuses_without_the_token(self):
        self.assertEqual(self.client.get("/healthz").status_code, 401)
        bad = {**HDR, "authorization": "Bearer no"}
        self.assertEqual(self.client.post("/mcp", headers=bad, json=rpc(1, "initialize")).status_code, 401)

    def test_health_answers_with_the_token(self):
        r = self.client.get("/healthz", headers={"authorization": "Bearer test-token"})
        self.assertEqual((r.status_code, r.text), (200, "ok"))

    def test_refuses_a_foreign_host_header(self):
        r = self.client.post("/mcp", headers={**HDR, "host": "evil.example"}, json=rpc(1, "initialize"))
        self.assertEqual(r.status_code, 421)

    def test_ctx_is_not_a_tool_argument(self):
        h = self.session()
        tools = result(self.client.post("/mcp", headers=h, json=rpc(2, "tools/list")))["result"]["tools"]
        send = next(t for t in tools if t["name"] == "send_email")
        self.assertNotIn("ctx", send["inputSchema"]["properties"])

    def _send(self, extra):
        h = self.session(extra)
        with mock.patch.object(gmail_mcp, "_gmail", return_value=FakeGmail()), \
             mock.patch.object(gmail_mcp, "_build_mime", return_value={}), \
             mock.patch.object(gmail_mcp, "_watch_thread", return_value={"key": "k"}) as watch:
            r = self.client.post("/mcp", headers=h, json=rpc(3, "tools/call", {
                "name": "send_email", "arguments": {"to": "a@b.c", "subject": "s", "body": "b"}}))
        self.assertFalse(result(r)["result"].get("isError"), r.text)
        return watch

    def test_send_watches_the_reply_for_the_calling_session(self):
        watch = self._send({"x-hub-session-id": "s-abc"})
        watch.assert_called_once_with("t1", "s-abc")

    def test_send_outside_a_session_watches_nothing(self):
        with mock.patch.dict(os.environ, {"HUB_SESSION_ID": "s-server-env"}):
            watch = self._send({"x-hub-session-id": ""})
        watch.assert_not_called()


class CallerOverStdio(unittest.TestCase):
    def test_no_request_falls_back_to_the_environment(self):
        with mock.patch.dict(os.environ, {"HUB_SESSION_ID": "s-env"}):
            self.assertEqual(gmail_mcp.caller_session(None), "s-env")


if __name__ == "__main__":
    unittest.main()
