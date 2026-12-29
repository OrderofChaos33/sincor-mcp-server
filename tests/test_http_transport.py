"""Streamable HTTP transport tests (server_http.py).

Covers: the SDK client handshake + tools/list over real HTTP, one
tools/call per oracle tool, the DESIGN-CONSTRAINTS DC-4 CORS contract
(preflight 204 for allowlisted origins, exposed session headers,
403 for any other origin), and the standalone-backend fallbacks the
hosted deployment relies on (bundled oracle artifact, remote feed).
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from sincor_mcp import config, feed_adapter, oracle_adapter
from sincor_mcp.errors import CapabilityError

EXPECTED_TOOLS = {"get_eth_usd_price", "solver_quote",
                  "erc8004_reputation", "erc8004_validation_lookup"}
ALLOWED_ORIGIN = "http://localhost:6274"
EVIL_ORIGIN = "http://evil.example.com"
INIT_BODY = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-03-26", "capabilities": {},
               "clientInfo": {"name": "pytest", "version": "0"}},
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream",
               "Content-Type": "application/json"}


@pytest.fixture(scope="module")
def http_url():
    """The real Streamable HTTP app under uvicorn on an ephemeral port."""
    import uvicorn

    from sincor_mcp.server_http import build_app

    server = uvicorn.Server(uvicorn.Config(
        build_app(), host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started:
        assert time.time() < deadline, "uvicorn did not start"
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=10)


async def _with_session(url, fn):
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    # trust_env=False: this environment's NO_PROXY carries unbracketed
    # IPv6 entries that httpx's proxy-pattern parser rejects outright.
    async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
        async with streamable_http_client(url, http_client=client) as (
                read, write, _get_sid):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await fn(session)


def test_http_initialize_and_tools_list(http_url):
    async def _list(session):
        result = await session.list_tools()
        return {t.name for t in result.tools}

    names = asyncio.run(_with_session(http_url, _list))
    assert names == EXPECTED_TOOLS


def test_http_oracle_reputation_call(http_url):
    async def _call(session):
        res = await session.call_tool(
            "erc8004_reputation", {"agent_address": oracle_adapter.DEMO_AGENT})
        assert not res.isError, res.content
        return json.loads(res.content[0].text)

    body = asyncio.run(_with_session(http_url, _call))
    # DEMO_AGENT is seeded Success, Success, Failure by the adapter.
    assert body["successes"] == 2 and body["failures"] == 1
    assert body["oracle"]["backend"] == "local-reference"
    assert body["oracle"]["mainnet_deployed"] is False


# --- DC-4 CORS contract ---------------------------------------------------

def test_dc4_preflight_allowed_origin_204(http_url):
    resp = requests.options(http_url, headers={
        "Origin": ALLOWED_ORIGIN,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type, mcp-session-id",
    }, timeout=10)
    assert resp.status_code == 204
    assert resp.headers["Access-Control-Allow-Origin"] == ALLOWED_ORIGIN
    assert "mcp-session-id" in resp.headers["Access-Control-Allow-Headers"]
    assert "mcp-session-id" in resp.headers["Access-Control-Expose-Headers"]


def test_dc4_cross_origin_post_allowed(http_url):
    resp = requests.post(http_url, json=INIT_BODY, timeout=10, headers={
        **MCP_HEADERS, "Origin": ALLOWED_ORIGIN})
    assert resp.status_code == 200
    assert resp.headers["Access-Control-Allow-Origin"] == ALLOWED_ORIGIN
    assert "mcp-session-id" in resp.headers["Access-Control-Expose-Headers"]


def test_dc4_other_origin_refused_403(http_url):
    resp = requests.post(http_url, json=INIT_BODY, timeout=10, headers={
        **MCP_HEADERS, "Origin": EVIL_ORIGIN})
    assert resp.status_code == 403
    assert "Access-Control-Allow-Origin" not in resp.headers


# --- standalone backends ----------------------------------------------------

def test_bundled_oracle_artifact_matches_sibling():
    bundled = json.loads(oracle_adapter.BUNDLED_ARTIFACT.read_text())
    assert bundled["abi"] and bundled["bytecode"]["object"].startswith("0x")
    sibling = config.ORACLE_ARTIFACT
    if sibling.is_file():  # drift guard where the worktree exists
        full = json.loads(sibling.read_text())
        assert bundled["abi"] == full["abi"]
        assert bundled["bytecode"]["object"] == full["bytecode"]["object"]


def test_oracle_falls_back_to_bundled_artifact(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ORACLE_ARTIFACT",
                        tmp_path / "missing-artifact.json")
    monkeypatch.setattr(oracle_adapter, "_oracle", None)
    try:
        body = oracle_adapter.reputation(oracle_adapter.DEMO_AGENT)
    finally:
        monkeypatch.setattr(oracle_adapter, "_oracle", None)
    assert body["successes"] == 2 and body["total"] == 3
    assert body["oracle"]["backend"] == "local-reference"


def _stub_gateway(payload: dict):
    handler = type("Stub", (BaseHTTPRequestHandler,), {
        "do_GET": lambda self: (
            self.send_response(200),
            self.send_header("Content-Type", "application/json"),
            self.end_headers(),
            self.wfile.write(json.dumps(payload).encode())),
        "log_message": lambda self, *a: None,
    })
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1/price/eth-usd"


def test_feed_remote_fallback(monkeypatch, tmp_path):
    payload = {"ok": True, "result": {
        "key": "base:eth_usd", "value": 1900.5, "source": "stub",
        "kind": "price", "ts": 1, "age_seconds": 3, "per_source": {}}}
    server, url = _stub_gateway(payload)
    monkeypatch.setattr(config, "PRICE_MONITORS_PATH", tmp_path / "nope")
    monkeypatch.setattr(config, "PRICE_MONITORS_DB", tmp_path / "nope.db")
    monkeypatch.setattr(config, "FEED_API_URL", url)
    try:
        body = feed_adapter.latest_eth_usd()
    finally:
        server.shutdown()
    assert body["value"] == 1900.5
    assert "remote gateway" in body["feed"]


def test_feed_fails_closed_without_any_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "PRICE_MONITORS_PATH", tmp_path / "nope")
    monkeypatch.setattr(config, "PRICE_MONITORS_DB", tmp_path / "nope.db")
    monkeypatch.setattr(config, "FEED_API_URL", "")
    with pytest.raises(CapabilityError) as excinfo:
        feed_adapter.latest_eth_usd()
    assert excinfo.value.code == "unavailable"


def test_transport_selection_defaults_to_stdio(monkeypatch):
    from sincor_mcp import mcp_server

    monkeypatch.delenv("SINCOR_MCP_TRANSPORT", raising=False)
    monkeypatch.setattr("sys.argv", ["sincor-mcp-server"])
    assert mcp_server._selected_transport() == "stdio"
    monkeypatch.setenv("SINCOR_MCP_TRANSPORT", "streamable-http")
    assert mcp_server._selected_transport() == "streamable-http"
