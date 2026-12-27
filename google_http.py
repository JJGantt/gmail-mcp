"""An httplib2 transport that does not reuse a connection that may have died while idle, and never sends a write twice.

httplib2 keeps one socket per host open for the life of the process. A process that calls Google a few
times a day finds that socket dead after the machine slept or changed networks, and httplib2 leaves a
socket whose send failed in place, so one dead socket fails two calls. gmail-mcp and gmail-watcher
each carry this file.

httplib2 also sends a request again by itself when the connection closes before an answer comes. For a read that is
harmless. For a write the server may have acted on the first one, and a mail would go out twice, so a write gets one
attempt on a connection of its own and its failure is the caller's to look into.
"""

from __future__ import annotations

import threading
import time

import google_auth_httplib2
import httplib2
from googleapiclient.http import DEFAULT_HTTP_TIMEOUT_SEC

IDLE_S = 30


class FreshHttp(httplib2.Http):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock = threading.Lock()   # httplib2 connections are not thread-safe
        self._last_used = 0.0

    def _drop(self) -> None:
        existing, self.connections = self.connections, {}
        for conn in existing.values():
            conn.close()

    def _conn_request(self, conn, request_uri, method, body, headers):
        if method in ("GET", "HEAD"):
            return super()._conn_request(conn, request_uri, method, body, headers)
        conn.close()            # an open one may be dead already, which only shows once the request is on it
        conn.connect()          # nothing has been sent if this fails
        conn.request(method, request_uri, body, headers)
        response = conn.getresponse()
        content = response.read()
        response = httplib2.Response(response)
        return response, httplib2._decompressContent(response, content, self.limit_kwargs)

    def request(self, *args, **kwargs):
        with self._lock:
            # Wall clock: macOS's monotonic clock stops while the machine sleeps.
            if abs(time.time() - self._last_used) > IDLE_S:
                self._drop()
            try:
                return super().request(*args, **kwargs)
            except Exception:
                self._drop()
                raise
            finally:
                self._last_used = time.time()


def authorized(creds) -> google_auth_httplib2.AuthorizedHttp:
    """The transport to pass to googleapiclient's build(http=...)."""
    return google_auth_httplib2.AuthorizedHttp(creds, http=FreshHttp(timeout=DEFAULT_HTTP_TIMEOUT_SEC))
