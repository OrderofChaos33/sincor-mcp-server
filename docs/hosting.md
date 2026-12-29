# Hosting the MCP server (Streamable HTTP)

The MCP server ships two transports over the same four tools:

| Transport | Entry | Audience |
|---|---|---|
| stdio (default) | `sincor-mcp-server` / `python -m sincor_mcp` | local clients (Claude Desktop, Cursor, Claude Code) |
| **Streamable HTTP** | `sincor-mcp-http`, or `SINCOR_MCP_TRANSPORT=streamable-http` | directory listings + remote clients |

Why HTTP exists: Smithery shut down its hosted/proxy model on
2026-10-31. Directories (Smithery, Glama, mcp.so, the official MCP
Registry) now list remote servers by their **own public MCP URL**.
This transport gives SINCOR one: `https://<host>/mcp`.

Implementation: the official MCP Python SDK's Streamable HTTP
transport (`FastMCP.streamable_http_app`, stateful sessions, SDK
defaults) in `src/sincor_mcp/server_http.py`. CORS follows
DESIGN-CONSTRAINTS **DC-4** from day one (allowlisted origins get
204 preflights + exposed `mcp-session-id` / `mcp-protocol-version` /
`last-event-id`; any other origin is refused 403 by the SDK's
transport-security middleware; origins are never `*`).

Local proof (no deploy): `python scripts/proof_http.py standalone`
and `python scripts/proof_http.py colocated` — transcript in
`docs/http-proof-transcript.txt`.

## What a deploy needs

A small always-on Python service. No database of its own, no keys,
no wallet — the server holds **no secrets and signs nothing**.

Pick one:

- **Railway**: a second service in the existing project (beside the
  site), start command below, public domain attached. (Railway cost
  is the known founder concern; the service is tiny — one uvicorn
  worker, ~100 MB RAM class.)
- **A small VPS** ($5–10/mo class): Python 3.11+, a systemd unit or
  tmux/supervisor running the start command, and Caddy or nginx in
  front for TLS + rate limiting.

Install (from a checkout of this repo):

```bash
pip install .            # core server (stdio + HTTP transports)
pip install "eth-tester>=0.11" "py-evm>=0.10"   # oracle local-reference backend
```

Start (behind the TLS proxy, bound to localhost):

```bash
SINCOR_MCP_TRANSPORT=streamable-http \
SINCOR_HTTP_HOST=127.0.0.1 \
SINCOR_HTTP_PORT=8403 \
SINCOR_HTTP_ALLOWED_HOSTS="127.0.0.1:*,localhost:*,mcp.example.com" \
SINCOR_HTTP_ALLOWED_ORIGINS="https://smithery.ai,http://localhost:6274" \
python -m sincor_mcp
```

Public URL shape: **`https://<host>/mcp`** (path is
`SINCOR_HTTP_PATH`, default `/mcp`). `SINCOR_HTTP_ALLOWED_HOSTS`
**must** include the public host or every request 403s — that refusal
is the DNS-rebinding protection working as designed.

## Environment variables

| Var | Default | Meaning |
|---|---|---|
| `SINCOR_MCP_TRANSPORT` | `stdio` | `stdio` or `streamable-http` |
| `SINCOR_HTTP_HOST` / `SINCOR_HTTP_PORT` | `127.0.0.1` / `8403` | bind address |
| `SINCOR_HTTP_PATH` | `/mcp` | endpoint path |
| `SINCOR_HTTP_ALLOWED_HOSTS` | localhost set | Host allowlist (DC-4) — add the public host |
| `SINCOR_HTTP_ALLOWED_ORIGINS` | MCP Inspector set | browser-origin allowlist (DC-4) |
| `SINCOR_PRICE_MONITORS_PATH` / `SINCOR_PRICE_MONITORS_DB` | sibling checkout | price tool, local-store backend |
| `SINCOR_FEED_API_URL` | unset | price tool, remote backend (see matrix) |
| `SINCOR_SOLVER_SRC` | sibling checkout | solver engine source dir |
| `SINCOR_SOLVER_SNAPSHOT` | `live` | `live` = public Base RPC reads; `fixture` = labelled demo data |
| `SINCOR_ORACLE_ARTIFACT` | sibling artifact, else bundled copy | oracle artifact override |
| `SINCOR_ORACLE_RPC_URL` + `SINCOR_ORACLE_ADDRESS` | unset | oracle configured-RPC backend (read-only) |

## Per-tool backend matrix (hosted)

| Tool | Standalone (clean host) | What makes it fully live |
|---|---|---|
| `erc8004_reputation` | ✅ works — bundled artifact + in-process local-reference chain (demo-seeded, labelled) | set `SINCOR_ORACLE_RPC_URL` + `SINCOR_ORACLE_ADDRESS` if/when a real instance is deployed |
| `erc8004_validation_lookup` | ✅ works — same backend | same |
| `get_eth_usd_price` | ❌ fails closed (`unavailable`, names the missing store) | co-locate the price-monitors store (same host/volume, read-only) **or** set `SINCOR_FEED_API_URL` to the price route of a `sincor-mcp-gateway` instance that sits beside the monitors. getsincor.com does **not** currently expose this feed publicly — the remote option is your own gateway, not the marketing site |
| `solver_quote` | ❌ fails closed (`unavailable`, names the missing package) | co-locate the solver engine source (`SINCOR_SOLVER_SRC`). The engine itself reads live Base pool state via public RPCs; only its code is not yet a published package |

Fail-closed is deliberate: a hosted tool whose backend is absent
returns a clear error — it never serves stale, fixture, or invented
data. (`SINCOR_SOLVER_SNAPSHOT=fixture` exists for demos and labels
every quote it produces.)

## Listing on Smithery (once the URL exists)

Smithery's post-2026-10-31 directory indexes remote servers by URL;
there is no hosted deploy and no `smithery.yaml` start command
involved for a remote listing (that file remains for the stdio
listing). Founder steps:

1. Deploy above; confirm `https://<host>/mcp` answers an MCP
   `initialize` (e.g. from MCP Inspector: transport = Streamable
   HTTP, URL = the public URL).
2. Sign in at smithery.ai → **Servers → Add Server** (remote/URL
   option) → paste `https://<host>/mcp`.
3. Name/description/tools text: copy from `server-extras.json`
   (already in this repo; keep tool descriptions plain text — DC-1).
4. Publish. Smithery crawls the endpoint for the tool list; the four
   tools appear as served.

Same URL works for the other surfaces: Glama and mcp.so accept a
remote server URL in their add-server flows, and the official MCP
Registry's `server.json` gains a remotes entry:

```json
{"type": "streamable-http", "url": "https://<host>/mcp"}
```

(Adding `remotes` to `server.json` needs the newer registry schema;
the repo's pinned 2025-07-09 schema predates it — do it as part of
the listing pass, not before.)

## Security posture

The endpoint is **public and unauthenticated by design** — that is
what a directory listing means. It is safe to expose because:

- All four tools are **read-only**. Quotes are unsigned measurements
  (`signed: false` — nothing submittable), the price feed is public
  market data, the oracle backend is read-only (local-reference chain
  or `eth_call`s).
- The server holds **no private keys, no wallet, no payment
  credentials** and needs none in its environment. Never add any:
  there is no code path that could use them, and their presence
  would only create something to steal.
- The paid surface stays where it already is: the **gateway**
  (`sincor-mcp-gateway`, x402 paywall, free-tier ledger). The MCP
  HTTP endpoint does not take payments and does not serve the
  gateway's state. Paid MCP access, if wanted later, belongs behind
  the sincor-x402 MCP adapter — separate work, not this endpoint.
- Do **not** expose: the gateway process/port, `SINCOR_MCP_STATE_DIR`
  (free-tier ledger), the price-monitors DB file itself, or any
  other SINCOR service through the same proxy host. One host, one
  path (`/mcp`), one process.
- Abuse surface = request volume (each solver call can trigger a
  public-RPC snapshot read, cached 30 s; the snapshot cache holds
  only public pool state, shared by construction — DC-7). Put the
  proxy's rate limiting in front (e.g. ~60 req/min/IP at Caddy/nginx)
  and keep uvicorn bound to localhost behind it.
- Origin/host allowlists stay explicit (DC-4). A 403 for an unknown
  browser origin or an unlisted Host is the protection working, not
  an outage.
