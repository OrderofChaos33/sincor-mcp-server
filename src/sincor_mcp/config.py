"""Environment-driven configuration. Every path has a default pointing
at the component's real location on this machine; every value can be
overridden by env var (the registry listings use these same vars)."""
from __future__ import annotations

import os
from pathlib import Path

HOME = Path.home()


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


# --- capability 1: price monitors -------------------------------------
PRICE_MONITORS_PATH = Path(_env(
    "SINCOR_PRICE_MONITORS_PATH", str(HOME / "workspace" / "price-monitors")))
PRICE_MONITORS_DB = Path(_env(
    "SINCOR_PRICE_MONITORS_DB", str(PRICE_MONITORS_PATH / "state" / "price_monitors.db")))
ETH_USD_KEY = "base:eth_usd"
# Optional remote feed backend: full URL of a deployed sincor-mcp-gateway
# price route (e.g. "https://gateway.example.com/v1/price/eth-usd").
# Used ONLY when the local monitors store is unavailable — the hosted
# MCP service can then read the feed from a gateway co-located with the
# monitors instead of a local file. Operator-configured, never
# caller-supplied (see DESIGN-CONSTRAINTS DC-3).
FEED_API_URL = _env("SINCOR_FEED_API_URL", "")

# --- capability 2: solver quoting engine -------------------------------
SOLVER_SRC = Path(_env(
    "SINCOR_SOLVER_SRC", str(HOME / "workspace" / "sincor2-solver-wt" / "src")))
# "live" (default: read Base mainnet pool state via public RPC),
# "fixture" (deterministic local fixture snapshot — tests/demos only).
SOLVER_SNAPSHOT_MODE = _env("SINCOR_SOLVER_SNAPSHOT", "live").strip().lower()
SNAPSHOT_CACHE_SECONDS = int(_env("SINCOR_SNAPSHOT_CACHE_SECONDS", "30"))

# --- capability 3: ERC-8004 oracle --------------------------------------
ORACLE_ARTIFACT = Path(_env(
    "SINCOR_ORACLE_ARTIFACT",
    str(HOME / "workspace" / "sincor2-erc8004" / "out"
        / "SincorValidationReputationOracle.sol"
        / "SincorValidationReputationOracle.json")))
# Optional configured mode: if BOTH are set, reputation/validation reads
# go to this deployed instance instead of the local-reference deployment.
ORACLE_RPC_URL = _env("SINCOR_ORACLE_RPC_URL", "")
ORACLE_ADDRESS = _env("SINCOR_ORACLE_ADDRESS", "")

# --- paywall -------------------------------------------------------------
# SINCOR Treasury (receives the platform-fee split; also the payTo).
PAY_TO = _env("SINCOR_PAY_TO", "0x09E2891432827D8835d2E9b83B25e2a5ba9612Ac")
PRICE_ATOMIC = int(_env("SINCOR_PRICE_ATOMIC", "10000"))        # 0.01 USDC (6 dp)
FEE_BPS = int(_env("SINCOR_FEE_BPS", "500"))                    # 5% platform fee (canon)
FREE_CALLS_PER_DAY = int(_env("SINCOR_FREE_CALLS_PER_DAY", "10"))
USDC_BASE = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"

STATE_DIR = Path(_env(
    "SINCOR_MCP_STATE_DIR",
    str(Path(__file__).resolve().parents[2] / "state")))

GATEWAY_HOST = _env("SINCOR_GATEWAY_HOST", "127.0.0.1")
GATEWAY_PORT = int(_env("SINCOR_GATEWAY_PORT", "8402"))

# --- MCP Streamable HTTP transport (server_http.py) ----------------------
# Opt-in via SINCOR_MCP_TRANSPORT=streamable-http; stdio stays the
# default. The allowlists implement DESIGN-CONSTRAINTS DC-4: only listed
# origins get CORS answers, any other Origin is refused (403) by the
# SDK's transport-security middleware — never widen these to "*".
HTTP_HOST = _env("SINCOR_HTTP_HOST", "127.0.0.1")
HTTP_PORT = int(_env("SINCOR_HTTP_PORT", "8403"))
HTTP_PATH = _env("SINCOR_HTTP_PATH", "/mcp")


def _csv(name: str, default: str) -> list:
    return [v.strip() for v in _env(name, default).split(",") if v.strip()]


# Browser origins allowed to call the endpoint (MCP Inspector defaults
# + local dev). Deployed instances add their inspector/registry origins.
HTTP_ALLOWED_ORIGINS = _csv(
    "SINCOR_HTTP_ALLOWED_ORIGINS",
    "http://localhost:6274,http://127.0.0.1:6274,"
    "http://localhost:3000,http://127.0.0.1:3000")
# Hosts the endpoint may be addressed by (DNS-rebinding protection).
# Deployed instances MUST add their public host here.
HTTP_ALLOWED_HOSTS = _csv(
    "SINCOR_HTTP_ALLOWED_HOSTS", "127.0.0.1:*,localhost:*,[::1]:*")

# --- HTTP request guards (CVE-2026-160880 defense-in-depth) --------------
# The TS SDK fix (1.30.1 / 2.1.0) bounds the Streamable HTTP POST body
# and the JSON-RPC batch length BEFORE parsing. This Python stack gets
# the same explicit bounds in server_http.py's guard middleware: an
# oversized declared or streamed body is refused 413, a batch array
# longer than the cap is refused 400, and the body read itself runs
# under a deadline (408) so a slow drip cannot pin the parser either.
HTTP_MAX_BODY_BYTES = int(_env("SINCOR_HTTP_MAX_BODY_BYTES",
                               str(1024 * 1024)))          # 1 MiB
HTTP_MAX_BATCH_ITEMS = int(_env("SINCOR_HTTP_MAX_BATCH_ITEMS", "20"))
HTTP_BODY_READ_TIMEOUT_S = float(_env("SINCOR_HTTP_BODY_READ_TIMEOUT_S",
                                      "30"))
# The stdlib x402 gateway (gateway.py) reads POST bodies by the
# client-declared Content-Length; cap it the same way (413) and bound
# the socket read so a stalled body cannot hold a handler thread.
GATEWAY_MAX_BODY_BYTES = int(_env("SINCOR_GATEWAY_MAX_BODY_BYTES",
                                  str(1024 * 1024)))       # 1 MiB
GATEWAY_REQUEST_TIMEOUT_S = float(_env("SINCOR_GATEWAY_REQUEST_TIMEOUT_S",
                                       "30"))
