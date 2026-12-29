"""Sending once and saying truthfully what happened, threading, reading a body, and the stored grant."""

import asyncio
import base64
import os
import sys
import tempfile
import time
import unittest
from email import message_from_bytes
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import authorize  # noqa: E402
import ops_report  # noqa: E402

ops_report._off = True  # a test's failures are not the service's: nothing here goes to the live responder
import gmail_mcp as g  # noqa: E402
import pydantic  # noqa: E402
from googleapiclient.errors import HttpError  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402


def http_error(status, reason="because"):
    return HttpError(SimpleNamespace(status=status, reason=reason), b"")


class FakeGmail:
    """users().messages(): a Sent folder, and a send that can fail before or after the mail goes."""

    def __init__(self, error=None, goes=True, original=None):
        self.error, self.goes, self.original = error, goes, original
        self.sent, self.sends = [], 0

    def users(self): return self
    def messages(self): return self

    def _do(self, fn):
        return SimpleNamespace(execute=fn)

    def send(self, userId, body):
        def go():
            self.sends += 1
            m = message_from_bytes(base64.urlsafe_b64decode(body["raw"]))
            if self.goes:
                self.sent.append({"id": f"m{self.sends}", "threadId": "t1", "internalDate": str(int(time.time() * 1000)),
                                  "payload": {"headers": [{"name": k, "value": m[k]} for k in ("To", "Subject")]}, "mime": m})
            if self.error:
                raise self.error
            return self.sent[-1]
        return self._do(go)

    def list(self, **_):
        return self._do(lambda: {"messages": [{"id": m["id"]} for m in self.sent]})

    def get(self, userId, id, **_):
        return self._do(lambda: self.original if self.original and id == "orig" else next(m for m in self.sent if m["id"] == id))


class Base(unittest.TestCase):
    def setUp(self):
        for name, new in (("log", mock.Mock()), ("SETTLE_WAITS_S", (0, 0))):
            p = mock.patch.object(g, name, new)
            p.start()
            self.addCleanup(p.stop)

    def send(self, gmail, **kw):
        with mock.patch.object(g, "_gmail", return_value=gmail):
            return g.send_email(**{"to": "Pat <pat@x.example>", "subject": "Hi", "body": "b", "expect_reply": False, **kw})


class Send(Base):
    def test_sent(self):
        gm = FakeGmail()
        self.assertEqual(self.send(gm)["message_id"], "m1")

    def test_a_mail_that_went_before_the_connection_died_is_reported_sent(self):
        for error in (ConnectionResetError("reset"), TimeoutError("read"), http_error(503)):
            gm = FakeGmail(error)
            r = self.send(gm)
            self.assertEqual((r["sent"], r["message_id"], gm.sends), (True, "m1", 1))

    def test_an_unknown_outcome_says_so_and_is_not_sent_again(self):
        gm = FakeGmail(ConnectionResetError("reset"), goes=False)
        with self.assertRaises(ToolError) as cm:
            self.send(gm)
        self.assertIn("may or may not", str(cm.exception))
        self.assertEqual(gm.sends, 1)

    def test_another_mail_in_sent_is_not_taken_for_this_one(self):
        old = FakeGmail()
        self.send(old, subject="Other")
        self.send(old, to="else@x.example")
        self.send(old)
        old.sent[-1]["internalDate"] = "1000"
        gm = FakeGmail(ConnectionResetError("reset"), goes=False)
        gm.sent = old.sent
        with self.assertRaises(ToolError):
            self.send(gm)

    def test_a_refusal_is_a_refusal(self):
        gm = FakeGmail(http_error(400), goes=False)
        with self.assertRaises(HttpError):
            self.send(gm)

    def test_a_reply_joins_the_whole_thread(self):
        gm = FakeGmail(original={"id": "orig", "threadId": "t1", "payload": {"headers": [
            {"name": "Message-Id", "value": "<2@x>"}, {"name": "References", "value": "<0@x>\r\n <1@x>"}]}})
        self.send(gm, reply_to_message_id="orig")
        m = gm.sent[0]["mime"]
        self.assertEqual((m["In-Reply-To"], m["References"].split()), ("<2@x>", ["<0@x>", "<1@x>", "<2@x>"]))


class Errors(Base):
    def test_the_caller_is_told_why_google_refused(self):
        with mock.patch.object(g, "_gmail", side_effect=http_error(404, "Not Found")):
            with self.assertRaises(ToolError) as cm:
                asyncio.run(g.mcp.call_tool("get_email", {"message_id": "x"}))
        self.assertIn("404", str(cm.exception))
        g.log.error.assert_called_once()


class Body(unittest.TestCase):
    def body(self, *parts):
        return g._walk_body({"parts": [{"mimeType": f"text/{k}", "body": {"data": base64.urlsafe_b64encode(v.encode()).decode()}}
                                       for k, v in parts]})

    def test_plain_first_unless_it_is_blank(self):
        self.assertEqual(self.body(("plain", "hello"), ("html", "<p>rich</p>")), "hello")
        self.assertEqual(self.body(("plain", " \r\n"), ("html", "<p>rich</p>")), "rich")

    def test_html_reads_as_text(self):
        self.assertEqual(self.body(("html", "<head><title>t</title></head><style>p{}</style><p>Fish &amp; chips</p><p>two&nbsp;x</p>")),
                         "Fish & chips\ntwo x")


class Attachments(unittest.TestCase):
    MAIL = {"id": "x", "threadId": "t", "payload": {"mimeType": "multipart/mixed", "parts": [
        {"mimeType": "multipart/alternative", "filename": "", "parts": [
            {"mimeType": "text/plain", "filename": "", "body": {"size": 2, "data": "aGk="}}]},
        {"mimeType": "application/pdf", "filename": "lease.pdf", "body": {"size": 1234, "attachmentId": "A1"}}]}}
    PDF = [{"name": "lease.pdf", "type": "application/pdf", "bytes": 1234}]

    def test_a_message_names_its_files(self):
        with mock.patch.object(g, "_gmail", return_value=FakeGmail(original={**self.MAIL, "id": "orig"})):
            m = g.get_email("orig")
        self.assertEqual((m["body"], m["attachments"]), ("hi", self.PDF))

    def test_a_thread_names_each_messages_files(self):
        plain = {"id": "y", "payload": self.MAIL["payload"]["parts"][0]}
        api = mock.MagicMock()
        api.users().threads().get().execute.return_value = {"messages": [self.MAIL, plain]}
        with mock.patch.object(g, "_gmail", return_value=api):
            self.assertEqual([m["attachments"] for m in g.get_email_thread("t")], [self.PDF, []])


class Grant(unittest.TestCase):
    def test_a_new_grant_keeps_the_rest_of_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text("GMAIL_MCP_TOKEN=keep\nGOOGLE_REFRESH_TOKEN=old\n")
            authorize.write_env(env, {"GOOGLE_REFRESH_TOKEN": "new"})
            self.assertEqual(env.read_text(), "GMAIL_MCP_TOKEN=keep\nGOOGLE_REFRESH_TOKEN=new\n")
            self.assertEqual(os.stat(env).st_mode & 0o777, 0o600)
            fresh = Path(d) / "new.env"
            authorize.write_env(fresh, {"A": "1"})
            self.assertEqual(fresh.read_text(), "A=1\n")


class UnknownArguments(unittest.TestCase):
    """An argument a tool does not have is refused before the tool runs, never dropped."""

    def test_it_is_refused_naming_the_real_ones(self):
        tool = g.mcp._tool_manager.get_tool("send_email")
        with mock.patch.object(tool, "fn", side_effect=AssertionError("the tool ran")), \
             self.assertLogs("gmail-mcp", "WARNING") as logs, self.assertRaises(ToolError) as caught:
            asyncio.run(g.mcp.call_tool("send_email", {"to": "private", "subject": "s", "body": "b", "files": ["private"]}))
        for name in ("files", "to", "subject", "attachments"):
            self.assertIn(name, str(caught.exception))
        self.assertEqual([r.levelname for r in logs.records], ["WARNING"])
        self.assertIn("files", logs.output[0])
        self.assertNotIn("private", logs.output[0])

    def test_every_real_argument_is_known(self):
        for tool in g.mcp._tool_manager.list_tools():
            g.mcp._refuse_unknown_arguments(tool.name, dict.fromkeys(tool.fn_metadata.arg_model.model_fields))


class WrongArguments(unittest.TestCase):
    """A call missing an argument, or with one of the wrong type, never runs and is a warning saying which it was."""

    def refused(self, arguments):
        tool = g.mcp._tool_manager.get_tool("get_email")
        with mock.patch.object(tool, "fn", side_effect=AssertionError("the tool ran")), \
             self.assertLogs("gmail-mcp", "WARNING") as logs, self.assertRaises(Exception):
            asyncio.run(g.mcp.call_tool("get_email", arguments))
        self.assertEqual([r.levelname for r in logs.records], ["WARNING"])
        return logs.output[0]

    def test_a_missing_one(self):
        self.assertIn("message_id missing", self.refused({}))

    def test_a_mistyped_one_without_its_value(self):
        line = self.refused({"message_id": ["private"]})
        self.assertIn("message_id string_type", line)
        self.assertNotIn("private", line)

    def test_a_validation_failure_inside_the_tool_is_an_error(self):
        class Row(pydantic.BaseModel):
            n: int

        tool = g.mcp._tool_manager.get_tool("get_email")
        with mock.patch.object(tool, "fn", side_effect=lambda **_: Row(n="private")), \
             self.assertLogs("gmail-mcp", "ERROR") as logs, self.assertRaises(Exception):
            asyncio.run(g.mcp.call_tool("get_email", {"message_id": "x"}))
        self.assertIn("failed validating its own data", logs.output[0])
        self.assertNotIn("private", logs.output[0])


if __name__ == "__main__":
    unittest.main()
