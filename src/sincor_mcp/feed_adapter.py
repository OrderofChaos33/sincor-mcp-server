"""Price-feed adapter — wraps the price-monitors read-only Feed API.

The Feed opens the monitors' SQLite store with ``mode=ro``; this adapter
never writes to that DB (a fresh Feed per call also means callers always
see the freshest observation the monitor runner has written).

Standalone/hosted mode: when the local store cannot serve (no sibling
price-monitors checkout — e.g. the hosted Streamable HTTP deployment),
the adapter falls back to ``SINCOR_FEED_API_URL`` if the operator set
it: the price route of a sincor-mcp-gateway instance co-located with
the monitors. Same monitor data, fetched over HTTP instead of from a
local file. With neither backend available the tool fails closed with
a clear ``unavailable`` error — it never invents a price.
"""
from __future__ import annotations

import sys

from . import config
from .errors import CapabilityError


def _load_feed_class():
    path = str(config.PRICE_MONITORS_PATH)
    if path not in sys.path:
        sys.path.insert(0, path)
    try:
        from price_monitors.feed import Feed
    except ImportError as exc:
        raise CapabilityError(
            "unavailable",
            f"price_monitors package not importable from {path}: {exc}")
    return Feed


def latest_eth_usd() -> dict:
    """Freshest Base ETH/USD observation across all monitor sources."""
    try:
        return _latest_from_local_store()
    except CapabilityError as local_err:
        remote = _latest_from_remote(local_err)
        if remote is not None:
            return remote
        raise


def _latest_from_remote(local_err: CapabilityError):
    """Fetch the feed from a deployed gateway's price route.

    Returns None when SINCOR_FEED_API_URL is unset (caller re-raises the
    local error). When set but failing, raises an ``unavailable`` error
    naming both backends — fail closed, never a fabricated price."""
    url = config.FEED_API_URL.strip()
    if not url:
        return None
    try:
        import requests
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        body = resp.json()
    except Exception as exc:
        raise CapabilityError(
            "unavailable",
            f"price feed unavailable: local store failed ({local_err.message}); "
            f"remote feed {url} failed: {exc}")
    result = body.get("result") if isinstance(body, dict) else None
    if not isinstance(result, dict) or "value" not in result:
        raise CapabilityError(
            "unavailable",
            f"remote feed {url} returned an unexpected payload shape")
    result = dict(result)
    result["feed"] = (f"sincor price-monitors via remote gateway "
                      f"({url}), read-only")
    return result


def _latest_from_local_store() -> dict:
    Feed = _load_feed_class()
    feed = Feed(config.PRICE_MONITORS_DB)
    try:
        if not feed.available:
            raise CapabilityError(
                "unavailable",
                f"price monitor store not found at {config.PRICE_MONITORS_DB}")
        latest = feed.latest(config.ETH_USD_KEY)
        if latest is None:
            raise CapabilityError(
                "not_found",
                f"no observations recorded for {config.ETH_USD_KEY} yet")
        per_source = feed.latest_per_source(config.ETH_USD_KEY)
        return {
            "key": latest["key"],
            "value": latest["value"],
            "source": latest["source"],
            "kind": latest["kind"],
            "ts": latest["ts"],
            "age_seconds": latest["age_seconds"],
            "per_source": {
                src: {"value": obs["value"], "age_seconds": obs["age_seconds"],
                      "ts": obs["ts"]}
                for src, obs in per_source.items() if obs
            },
            "feed": "sincor price-monitors (Uniswap V3 pool state x2 RPC + "
                    "Chainlink cross-check), read-only",
        }
    finally:
        feed.close()
