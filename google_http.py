"""An httplib2 transport that does not reuse a connection that may have died while idle.

httplib2 keeps one socket per host open for the life of the process. A process that calls Google a few
times a day finds that socket dead after the machine slept or changed networks, and httplib2 leaves a
socket whose send failed in place, so one dead socket fails two calls. gmail-mcp and gmail-watcher
each carry this file.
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
