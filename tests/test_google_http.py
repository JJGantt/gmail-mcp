import errno
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import google_http


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    peers: list = []

    def do_GET(self):
        Handler.peers.append(self.client_address)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *_):
        pass


class DeadSocket:
    """What a socket bound to an address the machine no longer has does on every use."""

    def sendall(self, *_):
        raise OSError(errno.EADDRNOTAVAIL, "Can't assign requested address")

    def close(self):
        pass


class FreshHttp(unittest.TestCase):
    def setUp(self):
        Handler.peers = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/"
        self.now = 1000.0
        patch = mock.patch.object(google_http.time, "time", lambda: self.now)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.http = google_http.FreshHttp(timeout=5)
        self.addCleanup(self.http._drop)

    def get(self):
        return self.http.request(self.url)[1]

    def kill_socket(self):
        for conn in self.http.connections.values():
            conn.sock.close()
            conn.sock = DeadSocket()

    def test_calls_close_together_share_a_connection(self):
        self.get()
        self.now += 5
        self.get()
        self.assertEqual(len(set(Handler.peers)), 1)

    def test_a_socket_that_died_while_idle_is_never_used(self):
        self.get()
        self.kill_socket()
        self.now += google_http.IDLE_S + 1
        self.assertEqual(self.get(), b"ok")

    def test_a_socket_that_dies_in_use_fails_one_call_only(self):
        self.get()
        self.kill_socket()
        with self.assertRaises(OSError):
            self.get()
        self.assertEqual(self.get(), b"ok")


if __name__ == "__main__":
    unittest.main()
