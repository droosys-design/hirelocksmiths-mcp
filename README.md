# HireLocksmiths — MCP Server

Makes the HireLocksmiths directory callable by AI assistants. Wraps the
**Agent Lead API** (the `hl-directory` WordPress plugin, `agent-api.php`) so
Claude, ChatGPT, Gemini, and any MCP-capable client can find a listed locksmith
and request a quote.

## Tools

| Tool | What it does |
|---|---|
| `search_locksmiths(location, service?, urgency?, budget?, limit?)` | Ranked list of listed locksmiths near a ZIP or city. |
| `get_locksmith(locksmith_id)` | Full profile for one provider. |
| `request_quote(locksmith_id, name, phone?, email?, zip?, service?, details?, urgency?)` | Creates a **lead** and notifies the locksmith (destructiveHint true since 1.6.3). |
| `book_job(locksmith_id, name, phone?, email?, zip?, service?, preferred_time?, details?, urgency?)` | Booking-intent lead (firmer than a quote). Confirmed by the locksmith — not a guaranteed appointment. |
| `check_availability(locksmith_id? , location?)` | Coverage signal: area served, provider count, 24/7 emergency depth. |
| `get_eta(location)` | Coverage/emergency proxy. `eta_minutes` is null — a live ETA comes from the locksmith at quote time. |
| `list_membership_products(city?)` | Served on `/mcp` only, not on `/consumer/mcp` (1.6.3). **1.6.0** — for locksmith businesses: the live catalog (listing + add-ons, prices, billing, `checkout_url`) from `/agent/products` (served by the `hl-agent-layer` plugin); with a city slug, that city's listing count + whether the Own-Your-City slot is open. No agent-side payment — hand over the link. |

**1.6.6 (2026-12-17):** no paid placement in tool results, to meet the Anthropic directory policy (the 2026-12-10 submission was not approved for "paid placements in results"). `search_locksmiths` asks the site for 20 matches, removes `featured`, orders by newest `checked_date`, then rating, then review count, and returns the caller's limit; `get_locksmith` removes `featured`. The search tool description no longer says paid listings come first. Site pages and the site API are unchanged. Includes 1.6.5.

**1.6.5 (2026-12-17):** one log line per failed write call. When `request_quote`, `book_job` or `start_checkout` fails (site error, network error, or a 200 with `ok:false`), stdout gets one `hl-mcp-wp {json}` line: `tool`, `locksmith_id` (as sent; shown as `withheld` if it looks like a phone, email or free text), `wp_status`, `wp_error` (the site's error code only, e.g. `unknown_locksmith`, `contact_required`, `rate_limited`; never its message), `client_name`, `client_version`, `probe` (true for scripted testers and directory probes: clientInfo `mcp` 0.1.0, User-Agent `python-httpx`, patchbay, glimind, mcpize, jishie and the directory names in `PROBE_CLIENT_NAMES`), plus `client_source`, `t`, `v` and, for checkout, `product`. Stateless HTTP sends clientInfo only on `initialize`, so the server remembers the last initialize per User-Agent for 15 minutes (max 256, no IP) to name the client of a later tools/call. No customer name, phone or email is ever logged. Tools, schemas and wording are unchanged. Tests: 23 client tests + 10 write-log tests; HTTP test adds a local fake WordPress for 4 failed write calls (57 checks with the live read, 55 with HL_SKIP_LIVE=1).

**1.6.4 (2026-12-06):** two tools for locksmith businesses, on `/mcp` only (now nine tools; `/consumer/mcp` keeps six). `get_product(product)` returns one product in full from `/agent/products/{key}`. `start_checkout(product, email)` posts to `/agent/checkout`: the site emails the owner a one-time checkout link when that email has a member account; it charges nothing, never returns the link, and answers the same either way (`destructiveHint: true`, because an email cannot be unsent). Both need the site plugin `hl-agent-layer` 1.0.8; before that they return `api_error` 404. Instructions and `list_membership_products` no longer say there is no agent-side checkout. Tests: 23 client tests, 48 HTTP checks.

**1.6.3 (2026-12-04):** directory-review fixes (seo/CONNECTOR_PACKETS_2026-12-04.md §7). `request_quote` and `book_job` are now `destructiveHint: true` (a lead text to a business cannot be unsent). New HTTP endpoints: `/consumer/mcp` serves the six consumer tools without `list_membership_products` (for the ChatGPT app; `/mcp` is unchanged with all seven), and `GET /.well-known/openai-apps-challenge` returns env `OPENAI_APPS_CHALLENGE` as plain text (404 when unset). `initialize` now reports serverInfo version 1.6.3 instead of the SDK's number. Tool descriptions state facts instead of "do not / never" lines. Every HTTP request prints one `hl-mcp-req {json}` line to stdout (path, status, User-Agent, JSON-RPC method, clientInfo on initialize, tool name on tools/call; no IP, no arguments, no customer data); uvicorn's own access log (which includes IPs) is off. `requirements.txt` floor raised to `mcp>=1.30` (tested on 1.30.0). Tests: `tests/test_server_http.py`.

**1.6.2 (2026-11-25):** wording per owner decision D1 A: the instructions and tool text say a listing is *checked*, with the check date (`checked_date`, shown on the site as "Checked <Month YYYY>"; null = not checked yet), and never describe providers as licensed, insured or endorsed. `get_locksmith` documents `claim_url` + `claim_steps` (added to every `/agent/locksmith/{id}` record by hl-agent-layer 1.0.6) and the instructions tell agents to hand them to a business that is already listed; `list_membership_products` documents `claim` and `refund_summary` (copied word for word from /refunds/). server.json 1.6.2. The site's OpenAPI spec lists `/agent/businesses`, `/agent/cities` and `/agent/products` once hl-agent-layer 1.0.6 is live. Push + registry steps: `release/AGENT_RELEASE_2026-11-26.md`.

**1.6.1 (2026-11-17 addendum):** the server no longer relays `verified`; it passes `phone_verified` and `checked_date` (defaults false/null) and drops the old flag. Tool text no longer uses the retired trust words (licensed, the old verified badge).

**1.6.1 (2026-10-07):** `requirements.txt` pins `mcp>=1.10,<2` — mcp 2.x removed `mcp.server.fastmcp`, so an unpinned rebuild (Render rebuilds on every push) fails to import. Also `stateless_http=True` — no server-side session per client. Fixes the memory growth that OOM-restarted the Render instance (512 MB) on 2026-10-07; nothing in the tools needs a session.

**1.6.0 (2026-09-21):** every tool now carries MCP `annotations` (`title`, `readOnlyHint`,
`destructiveHint`, `idempotentHint`, `openWorldHint`) — required by the Claude Connectors
Directory and the ChatGPT Plugins review; the server publishes `instructions` (the
honest-data rules) and `website_url` (https://hirelocksmiths.com/for-ai-agents/). Reads and
writes are separate tools by design; the two write tools create a lead and nothing else.

**Redeploy:** commit + push this folder to `github.com/droosys-design/hirelocksmiths-mcp`
(Render's GitHub App auto-deploys `hirelocksmiths-mcp`). Then re-publish to the registry:
`mcp-publisher login dns --domain hirelocksmiths.com --private-key <hex from ../MCP_PUBLISHER_KEYS.txt>`
→ `mcp-publisher publish server.json` (version is 1.6.2; versions are immutable, bump to
re-publish). Then tick **Tools → AI Agents → "MCP server 1.6 deployed"** in wp-admin so
/for-ai-agents/ and llms.txt list the seventh tool.

To list this server on the official MCP registry, Apify, and MCPize, see
[`../PUBLISHING.md`](../PUBLISHING.md) and the manifest [`server.json`](./server.json).

The server only talks to the public REST API — it holds no secrets and stores
no data. WordPress remains the system of record (leads land in WP Admin → Leads
and are claimed via the existing `ACCEPT-{id}` SMS flow).

## Run locally (Claude Desktop / Claude Code, stdio)

```bash
cd agent-api/mcp-server
pip install -r requirements.txt
HL_API_BASE=https://hirelocksmiths.com python3 server.py
```

Then add it to Claude Desktop (`claude_desktop_config.example.json`):

```json
{
  "mcpServers": {
    "hirelocksmiths": {
      "command": "python3",
      "args": ["/ABSOLUTE/PATH/TO/agent-api/mcp-server/server.py"],
      "env": { "HL_API_BASE": "https://hirelocksmiths.com" }
    }
  }
}
```

## Run as a remote/hosted server (marketplaces, high-volume agents)

```bash
MCP_TRANSPORT=streamable-http MCP_PORT=8000 python3 server.py
# or
docker build -t hirelocksmiths-mcp . && docker run -p 8000:8000 hirelocksmiths-mcp
```

This exposes the MCP server over streamable HTTP, ready to list on MCP
registries (e.g. the official registry, Apify, MCPize).

## Configuration

| Env | Default | Purpose |
|---|---|---|
| `HL_API_BASE` | `https://hirelocksmiths.com` | Site base URL. Point at a staging site to test. |
| `HL_API_TIMEOUT` | `15` | HTTP timeout (seconds). |
| `MCP_TRANSPORT` | `stdio` | `stdio` \| `streamable-http` \| `sse`. |
| `MCP_PORT` / `MCP_HOST` | `8000` / `0.0.0.0` | For HTTP transports. |

## Tests (offline, no network)

```bash
cd agent-api/mcp-server
python3 tests/test_client.py        # or: python -m pytest -q
```

Uses `httpx.MockTransport` to verify URL building, parameter mapping, ranking,
and error handling against the API's real response shapes.

## Honest-data contract

Price, ETA, and live availability are **not** pre-listed — they are confirmed by
the locksmith after `request_quote`. The tools never fabricate them. The old
`verified` flag is retired and is stripped if an older site response still carries it.
`phone_verified` is true only after the owner confirmed a code sent to the listed phone,
`checked_date` is our last directory check (null = not checked); from 1.6.6 the `featured` (paid) flag is removed from tool results and results are ordered on relevance alone, and `featured` on the site API means paid
placement. Licensing and insurance are not checked.
