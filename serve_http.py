#!/usr/bin/env python3
"""Serve the Gmail MCP over HTTP: one copy per machine, shared by every Claude session on it.

Over stdio each session started its own copy (about 55 MB each, times every open session). Here
one long-running process under launchd (Mac) or systemd (Pi) serves them all, and each session's
`~/.claude.json` entry points at it:

    {"type": "http", "url": "http://127.0.0.1:27194/mcp",
     "headers": {"Authorization": "Bearer <GMAIL_MCP_TOKEN from .env>",
                 "X-Hub-Session-Id": "${HUB_SESSION_ID:-}"}}

Claude Code fills `${HUB_SESSION_ID}` from each session's own environment, which is how a mail sent
from a session is still watched for its reply into that session (README § A sent mail is watched).

It listens on 127.0.0.1 only, since every caller is a session on the same machine, and still
requires the bearer token, so nothing else on the machine reads or sends mail.

A restart forgets every MCP session; Claude Code answers the 404 by initializing again and
retrying the call, so restarting this (a deploy, a crash) never breaks an open session.

    GMAIL_MCP_TOKEN=<token> python serve_http.py
"""

import os
import secrets
import sys
import threading
import time
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

try:
    import ops_report as ops
    ops.install(machine=os.environ.get("OPS_MACHINE") or ("fly" if os.environ.get("FLY_APP_NAME")
                else "mac" if sys.platform == "darwin" else "pi"), service="gmail-mcp")
except ImportError:
    ops = None
    sys.stderr.write("[ops] ops_report is not installed in this interpreter: gmail-mcp is not reporting\n")

import gmail_mcp  # noqa: E402
import uvicorn  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402
from starlette.middleware.base import BaseHTTPMiddleware  # noqa: E402
from starlette.responses import JSONResponse, PlainTextResponse  # noqa: E402
from starlette.routing import Route  # noqa: E402

PORT = int(os.environ.get("GMAIL_MCP_PORT", 27194))
TOKEN = os.environ.get("GMAIL_MCP_TOKEN", "")
BEAT_S = 60



class BearerAuth(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        header = request.headers.get("authorization", "")
        offered = header[7:] if header.lower().startswith("bearer ") else ""
        if not secrets.compare_digest(offered, TOKEN):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


async def healthz(_request):
    return PlainTextResponse("ok")


def beat_loop() -> None:
    """Beats only while the server answers on its port, so a process that is up but not serving is
    silent at the responder rather than reported healthy."""
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/healthz",
                                 headers={"Authorization": f"Bearer {TOKEN}"})
    time.sleep(5)
    while True:
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                if r.status == 200 and ops:
                    ops.beat(BEAT_S)
        except Exception as e:  # noqa: BLE001
            gmail_mcp.log.error("gmail-mcp is not answering on its own port %s: %s", PORT, e)
        time.sleep(BEAT_S)


def build_app():
    """The ASGI app: the MCP endpoint at /mcp and /healthz, both behind the bearer token."""
    app = gmail_mcp.mcp.streamable_http_app(
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[f"127.0.0.1:{PORT}", f"localhost:{PORT}"],
            allowed_origins=["*"]),
        host="127.0.0.1")
    app.router.routes.append(Route("/healthz", healthz, methods=["GET"]))
    app.add_middleware(BearerAuth)
    return app


def main() -> int:
    if not TOKEN:
        print("GMAIL_MCP_TOKEN is unset: refusing to serve unauthenticated", file=sys.stderr)
        return 2
    app = build_app()
    threading.Thread(target=beat_loop, name="ops-beat", daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
