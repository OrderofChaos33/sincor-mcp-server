"""Streamable HTTP transport for the SINCOR MCP server.

The same four tools as the stdio server (``mcp_server.py``), served
over HTTP with the official MCP Python SDK's Streamable HTTP transport
(``FastMCP.streamable_http_app`` — stateful sessions, SDK defaults).
This is the transport directory surfaces list now that Smithery's
hosted/proxy model is gone (2026-10-31): registries point at OUR
public URL, ``https://<host>/mcp``.

Opt-in only: stdio stays the default. Select with
``SINCOR_MCP_TRANSPORT=streamable-http`` (see ``mcp_server.main``) or
run ``sincor-mcp-http`` / ``python -m sincor_mcp.server_http``.

CORS follows DESIGN-CONSTRAINTS DC-4 (the ``everything`` server
pattern, from day one): preflights from allowlisted origins are
answered 204 with ``Access-Control-Allow-*``; responses carry
``Access-Control-Allow-Origin`` and expose ``mcp-session-id`` /
``mcp-protocol-version`` / ``last-event-id``; any other Origin gets
no CORS grant and is refused (403) by the SDK's transport-security
middleware (DNS-rebinding protection with explicit allowed hosts +
origins). Origins are NEVER widened to ``*``.
"""
from __future__ import annotations

import asyncio
import json

from mcp.server.transport_security import TransportSecuritySettings

from . import config
from .mcp_server import mcp

_EXPOSE_HEADERS = "mcp-session-id, mcp-protocol-version, last-event-id"
_ALLOW_METHODS = "GET, POST, DELETE, OPTIONS"
_ALLOWED_REQUEST_HEADERS = {
    "accept", "authorization", "content-type",
    "mcp-session-id", "mcp-protocol-version", "last-event-id",
}


class _CorsMiddleware:
    """Pure-ASGI CORS for the MCP endpoint, per DC-4.

    Starlette's CORSMiddleware answers preflights with 200; DC-4 pins
    the ``everything`` server's 204, so preflights are answered here
    and only response-header decoration is left to the wrapper.
    """

    def __init__(self, app, allowed_origins):
        self.app = app
        self.allowed_origins = set(allowed_origins)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        origin = headers.get("origin")
        if (scope["method"] == "OPTIONS" and origin in self.allowed_origins
                and "access-control-request-method" in headers):
            await self._preflight(scope, send, origin, headers)
            return
        if origin in self.allowed_origins:
            async def send_with_cors(message):
                if message["type"] == "http.response.start":
                    raw = [(k, v) for k, v in message["headers"]
                           if k.lower() not in (
                               b"access-control-allow-origin",
                               b"access-control-expose-headers",
                               b"vary")]
                    raw.append((b"access-control-allow-origin",
                                origin.encode("latin-1")))
                    raw.append((b"access-control-expose-headers",
                                _EXPOSE_HEADERS.encode("latin-1")))
                    raw.append((b"vary", b"Origin"))
                    message = dict(message, headers=raw)
                await send(message)
            await self.app(scope, receive, send_with_cors)
            return
        await self.app(scope, receive, send)

    async def _preflight(self, scope, send, origin, headers):
        requested = {h.strip().lower() for h in
                     headers.get("access-control-request-headers", "")
                     .split(",") if h.strip()}
        allow_headers = ", ".join(sorted(
            requested & _ALLOWED_REQUEST_HEADERS)) or ", ".join(
                sorted(_ALLOWED_REQUEST_HEADERS))
        await send({
            "type": "http.response.start",
            "status": 204,
            "headers": [
                (b"access-control-allow-origin", origin.encode("latin-1")),
                (b"access-control-allow-methods",
                 _ALLOW_METHODS.encode("latin-1")),
                (b"access-control-allow-headers",
                 allow_headers.encode("latin-1")),
                (b"access-control-expose-headers",
                 _EXPOSE_HEADERS.encode("latin-1")),
                (b"access-control-max-age", b"86400"),
                (b"vary", b"Origin"),
                (b"content-length", b"0"),
            ],
        })
        await send({"type": "http.response.body", "body": b""})


class _RequestGuardMiddleware:
    """Pre-parse resource guards for POST bodies (CVE-2026-160880).

    The TS SDK vulnerability was unbounded allocation in the Streamable
    HTTP POST handler: no body-size limit and no batch-length limit
    before parsing. The Python SDK app gets the same bounds here,
    enforced BEFORE the body reaches the SDK:

    - a declared ``Content-Length`` over the cap is refused 413
      without reading a byte;
    - a streamed (chunked) body is counted as it arrives and refused
      413 the moment it crosses the cap;
    - the whole body read runs under a deadline (408 on expiry), so a
      slow-drip body cannot pin a worker either;
    - a top-level JSON array (JSON-RPC batch) longer than the cap is
      refused 400 before dispatch.

    Only POST is guarded; GET (the SSE stream) is long-lived by design
    and passes through untouched.
    """

    def __init__(self, app, max_body_bytes, max_batch_items,
                 read_timeout_s):
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.max_batch_items = max_batch_items
        self.read_timeout_s = read_timeout_s

    async def _reject(self, send, status, message):
        body = json.dumps({
            "jsonrpc": "2.0", "id": None,
            "error": {"code": -32600, "message": message},
        }).encode()
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        declared = headers.get("content-length")
        if declared is not None:
            try:
                declared_len = int(declared)
            except ValueError:
                declared_len = None
            if (declared_len is not None
                    and declared_len > self.max_body_bytes):
                await self._reject(
                    send, 413,
                    f"request body exceeds {self.max_body_bytes} bytes")
                return
        chunks = []
        total = 0
        try:
            async with asyncio.timeout(self.read_timeout_s):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    if message["type"] != "http.request":
                        continue
                    chunk = message.get("body", b"")
                    total += len(chunk)
                    if total > self.max_body_bytes:
                        await self._reject(
                            send, 413,
                            f"request body exceeds "
                            f"{self.max_body_bytes} bytes")
                        return
                    chunks.append(chunk)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            await self._reject(send, 408, "request body read timed out")
            return
        body = b"".join(chunks)
        if body.lstrip()[:1] == b"[":
            try:
                parsed = json.loads(body)
            except ValueError:
                parsed = None
            if (isinstance(parsed, list)
                    and len(parsed) > self.max_batch_items):
                await self._reject(
                    send, 400,
                    f"JSON-RPC batch exceeds {self.max_batch_items} "
                    f"items")
                return
        replayed = False

        async def replay_receive():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body,
                        "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)


def build_app():
    """The Starlette ASGI app: SDK Streamable HTTP handler + DC-4 CORS.

    Settings are pinned on the shared FastMCP instance BEFORE the
    first ``streamable_http_app()`` call (the SDK reads
    ``settings.transport_security`` when it lazily builds its session
    manager). Stateful sessions stay at the SDK default."""
    mcp.settings.host = config.HTTP_HOST
    mcp.settings.port = config.HTTP_PORT
    mcp.settings.streamable_http_path = config.HTTP_PATH
    mcp.settings.transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=config.HTTP_ALLOWED_HOSTS,
        allowed_origins=config.HTTP_ALLOWED_ORIGINS,
    )
    return _RequestGuardMiddleware(
        _CorsMiddleware(mcp.streamable_http_app(),
                        config.HTTP_ALLOWED_ORIGINS),
        max_body_bytes=config.HTTP_MAX_BODY_BYTES,
        max_batch_items=config.HTTP_MAX_BATCH_ITEMS,
        read_timeout_s=config.HTTP_BODY_READ_TIMEOUT_S)


def main() -> None:
    import uvicorn

    print(f"sincor-mcp-server (streamable-http) on "
          f"http://{config.HTTP_HOST}:{config.HTTP_PORT}{config.HTTP_PATH} "
          f"— allowed origins: {', '.join(config.HTTP_ALLOWED_ORIGINS)}; "
          f"allowed hosts: {', '.join(config.HTTP_ALLOWED_HOSTS)}")
    uvicorn.run(build_app(), host=config.HTTP_HOST,
                port=config.HTTP_PORT, log_level="info")


if __name__ == "__main__":
    main()
