"""Local proof for the Streamable HTTP transport (server_http.py).

Spawns the real server over HTTP and drives it with the official MCP
SDK client: initialize -> tools/list -> one call per tool.

Modes:
  standalone  The server runs with HOME pointed at an EMPTY directory
              and cwd outside every SINCOR checkout — a clean-host
              simulation. Expected: oracle tools succeed (bundled
              artifact), price + solver fail closed as `unavailable`
              (no monitors store / solver engine on the box).
  colocated   Normal environment (sibling checkouts present), solver
              in fixture-snapshot mode for determinism. Expected: all
              four tools succeed.

Usage: python scripts/proof_http.py [standalone|colocated]
Exits non-zero when a mode's expectations are not met.
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time

import httpx
import requests
from web3 import Web3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEMO_AGENT = "0x1111111111111111111111111111111111111111"
DEMO_TASK = "0x" + Web3.keccak(text="sincor-mcp-demo-task-1").hex()
DEMO_SIGIL = "0x" + Web3.keccak(text="sincor-mcp-demo-sigil-1").hex()

CALLS = [
    ("get_eth_usd_price", {}),
    ("solver_quote", {"token_in": "USDC", "token_out": "WETH",
                      "amount_in_atomic": "100000000"}),
    ("erc8004_reputation", {"agent_address": DEMO_AGENT}),
    ("erc8004_validation_lookup", {"task_id": DEMO_TASK,
                                   "sigil_commitment": DEMO_SIGIL}),
]


def wait_ready(port: int, proc: subprocess.Popen, timeout: float = 30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server exited early: rc={proc.returncode}")
        try:
            requests.get(f"http://127.0.0.1:{port}/mcp", timeout=2)
            return
        except requests.RequestException:
            time.sleep(0.25)
    raise RuntimeError("server did not become ready")


async def run_client(port: int) -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    url = f"http://127.0.0.1:{port}/mcp"
    outcomes = {}
    # trust_env=False: this sandbox's NO_PROXY carries unbracketed IPv6
    # entries that httpx's proxy-pattern parser rejects.
    async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
        async with streamable_http_client(url, http_client=client) as (
                read, write, get_session_id):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                print(f"initialize OK — server: {init.serverInfo.name} "
                      f"{init.serverInfo.version}; "
                      f"session: {get_session_id()}")
                tools = await session.list_tools()
                names = [t.name for t in tools.tools]
                print(f"tools/list OK — {names}")
                for name, args in CALLS:
                    res = await session.call_tool(name, args)
                    text = res.content[0].text if res.content else ""
                    outcomes[name] = (not res.isError, text)
                    label = "ERROR (tool)" if res.isError else "OK"
                    print(f"call {name} {label} — {text[:300]}")
    return outcomes


def check(mode: str, outcomes: dict) -> bool:
    ok = True

    def expect(name, wanted, why):
        nonlocal ok
        got = outcomes[name][0]
        mark = "PASS" if got == wanted else "FAIL"
        if got != wanted:
            ok = False
        print(f"  [{mark}] {name}: success={got} (expected {wanted}) — {why}")

    if mode == "standalone":
        expect("erc8004_reputation", True,
               "bundled artifact -> local-reference oracle works anywhere")
        expect("erc8004_validation_lookup", True,
               "demo attestation lookup works anywhere")
        seen = json.loads(outcomes["erc8004_validation_lookup"][1])["seen"]
        print(f"  [{'PASS' if seen else 'FAIL'}] demo attestation seen={seen}")
        ok = ok and seen
        for name in ("get_eth_usd_price", "solver_quote"):
            expect(name, False,
                   "fail-closed: backend not present on a clean host")
            text = outcomes[name][1]
            named = "unavailable" in text or "not importable" in text \
                or "not found" in text
            print(f"  [{'PASS' if named else 'FAIL'}] {name} error is a "
                  f"clear unavailability message")
            ok = ok and named
    else:
        for name, _ in CALLS:
            expect(name, True, "co-located backend present")
        quote = json.loads(outcomes["solver_quote"][1])
        honest = quote.get("signed") is False \
            and quote.get("snapshot_mode") == "fixture"
        print(f"  [{'PASS' if honest else 'FAIL'}] solver quote is the "
              f"labelled UNSIGNED fixture quote")
        ok = ok and honest
    return ok


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "standalone"
    assert mode in ("standalone", "colocated"), mode
    port = 8411 if mode == "standalone" else 8412

    env = {k: v for k, v in os.environ.items() if not k.startswith("SINCOR_")}
    env["PYTHONPATH"] = os.path.join(ROOT, "src")
    env["SINCOR_MCP_TRANSPORT"] = "streamable-http"
    env["SINCOR_HTTP_HOST"] = "127.0.0.1"
    env["SINCOR_HTTP_PORT"] = str(port)
    if mode == "standalone":
        home = tempfile.mkdtemp(prefix="sincor-http-proof-home-")
        env["HOME"] = home
        cwd = home
        print(f"mode=standalone HOME={home} (empty: no sibling checkouts) "
              f"cwd={cwd}")
    else:
        env["SINCOR_SOLVER_SNAPSHOT"] = "fixture"
        cwd = ROOT
        print("mode=colocated (sibling checkouts present, "
              "solver snapshot=fixture)")

    proc = subprocess.Popen(
        [sys.executable, "-m", "sincor_mcp"], env=env, cwd=cwd,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        wait_ready(port, proc)
        outcomes = asyncio.run(run_client(port))
    finally:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
    print(f"--- server log (tail) ---\n{chr(10).join(out.splitlines()[-3:])}")
    verdict = check(mode, outcomes)
    print(f"PROOF {mode}: {'PASSED' if verdict else 'FAILED'}")
    return 0 if verdict else 1


if __name__ == "__main__":
    sys.exit(main())
