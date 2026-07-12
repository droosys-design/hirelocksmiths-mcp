# HireLocksmiths — MCP Server

Makes the HireLocksmiths directory callable by AI assistants. Wraps the
**Agent Lead API** (the `hl-directory` WordPress plugin, `agent-api.php`) so
Claude, ChatGPT, Gemini, and any MCP-capable client can find a vetted locksmith
and request a quote.

## Tools

| Tool | What it does |
|---|---|
| `search_locksmiths(location, service?, urgency?, budget?, limit?)` | Ranked list of vetted locksmiths near a ZIP or city. |
| `get_locksmith(locksmith_id)` | Full profile for one provider. |
| `request_quote(locksmith_id, name, phone?, email?, zip?, service?, details?, urgency?)` | Creates a **lead** and notifies the locksmith. The billable event. |
| `book_job(locksmith_id, name, phone?, email?, zip?, service?, preferred_time?, details?, urgency?)` | Booking-intent lead (firmer than a quote). Confirmed by the locksmith — not a guaranteed appointment. |
| `check_availability(locksmith_id? , location?)` | Coverage signal: area served, provider count, 24/7 emergency depth. |
| `get_eta(location)` | Coverage/emergency proxy. `eta_minutes` is null — a live ETA comes from the locksmith at quote time. |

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
the locksmith after `request_quote`. The tools never fabricate them. Every listed
provider is human-vetted (`verified: true`); `featured` is the priority signal.
