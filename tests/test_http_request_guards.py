"""Request-guard tests (CVE-2026-160880 defense-in-depth, 2026-12-28).

The TS SDK flaw was unbounded allocation in the Streamable HTTP POST
handler: no body-size cap, no batch-length cap, before parsing. These
tests pin the equivalent explicit bounds on this Python stack:

- Streamable HTTP (server_http.py guard middleware): declared or
  streamed body over 1 MiB -> 413; JSON-RPC batch over 20 items ->
  400; a normal initialize still succeeds; GET is not guarded.
- x402 gateway (gateway.py): declared body over 1 MiB -> 413 before
  any body byte is read; a small malformed body is still a plain 400.
"""
from __future__ import annotations

import time

import pytest
import requests

from sincor_mcp import config

INIT_BODY = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-03-26", "capabilities": {},
               "clientInfo": {"name": "pytest", "version": "0"}},
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream",
               "Content-Type": "application/json"}
OVERSIZED = b"x" * (config.HTTP_MAX_BODY_BYTES + 1)


@pytest.fixture(scope="module")
def http_url():
    """The real Streamable HTTP server as a subprocess.

    A subprocess (not an in-process uvicorn) because the shared FastMCP
    instance's session manager can only be built once per process, and
    tests/test_http_transport.py already builds it in-process.
    """
    import os
    import socket
    import subprocess
    import sys

    port = 18437
    src = os.path.join(os.path.dirname(__file__), "..", "src")
    env = dict(os.environ, PYTHONPATH=os.path.abspath(src),
               SINCOR_HTTP_PORT=str(port),
               SINCOR_SOLVER_SNAPSHOT="fixture")
    proc = subprocess.Popen(
        [sys.executable, "-m", "sincor_mcp.server_http"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 20
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                break
        except OSError:
            assert time.time() < deadline, "http server did not start"
            assert proc.poll() is None, "http server exited early"
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}/mcp"
    proc.terminate()
    proc.wait(timeout=10)


def test_oversized_declared_body_refused_413(http_url):
    resp = requests.post(http_url, data=OVERSIZED, headers=MCP_HEADERS,
                         timeout=30)
    assert resp.status_code == 413
    assert "exceeds" in resp.json()["error"]["message"]


def test_oversized_chunked_body_refused_413(http_url):
    def gen():
        yield b"x" * (config.HTTP_MAX_BODY_BYTES // 2)
        yield b"x" * (config.HTTP_MAX_BODY_BYTES // 2 + 2)

    resp = requests.post(http_url, data=gen(), headers=MCP_HEADERS,
                         timeout=30)
    assert resp.status_code == 413


def test_oversized_batch_refused_400(http_url):
    batch = [dict(INIT_BODY, id=i)
             for i in range(config.HTTP_MAX_BATCH_ITEMS + 1)]
    resp = requests.post(http_url, json=batch, headers=MCP_HEADERS,
                         timeout=30)
    assert resp.status_code == 400
    assert "batch" in resp.json()["error"]["message"]


def test_small_batch_not_refused_by_guard(http_url):
    # A within-cap batch passes the guard; whatever the SDK itself
    # answers, it must not be the guard's batch refusal.
    batch = [dict(INIT_BODY, id=i) for i in range(2)]
    resp = requests.post(http_url, json=batch, headers=MCP_HEADERS,
                         timeout=30)
    if resp.status_code in (400, 413):
        assert "batch exceeds" not in resp.text


def test_normal_initialize_still_works(http_url):
    resp = requests.post(http_url, json=INIT_BODY, headers=MCP_HEADERS,
                         timeout=30)
    assert resp.status_code == 200


def test_gateway_oversized_body_refused_413(gateway):
    resp = requests.post(f"{gateway}/v1/solver/quote", data=OVERSIZED,
                         headers={"Content-Type": "application/json"},
                         timeout=30)
    assert resp.status_code == 413
    assert resp.json()["error"] == "payload_too_large"


def test_gateway_small_malformed_body_still_400(gateway):
    resp = requests.post(f"{gateway}/v1/solver/quote", data=b"{not json",
                         headers={"Content-Type": "application/json"},
                         timeout=30)
    assert resp.status_code == 400
    assert resp.json()["error"] == "bad_request"
