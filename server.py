"""
HireLocksmiths — MCP server (the "agent front door").

Exposes the Agent Lead API as native MCP tools so Claude, ChatGPT, Gemini, and
any MCP-capable client can find a vetted locksmith and request a quote.

Tools (1.6.x — every tool carries MCP annotations so Claude/ChatGPT directories can
classify it; reads and writes are separate tools):
    search_locksmiths(location, service?, urgency?, budget?, limit?)      read
    get_locksmith(locksmith_id)                                            read
    check_availability(locksmith_id?, location?)                           read
    get_eta(location)                                                      read
    request_quote(locksmith_id, name, phone?, email?, zip?, ...)           write — creates a lead
    book_job(locksmith_id, name, phone?, email?, zip?, preferred_time?...) write — creates a lead
    list_membership_products(city?)                                        read — for locksmith businesses

Run locally (stdio, for Claude Desktop / Claude Code):
    HL_API_BASE=https://hirelocksmiths.com python server.py

Run as a remote HTTP server (for marketplaces / hosted agents):
    MCP_TRANSPORT=streamable-http MCP_PORT=8000 python server.py

Configuration (env):
    HL_API_BASE     base URL of the site (default https://hirelocksmiths.com)
    MCP_TRANSPORT   "stdio" (default) | "streamable-http" | "sse"
    MCP_PORT        port for HTTP transports (default 8000)
"""

from __future__ import annotations

import os

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from hl_client import HLApiError, HLClient

SERVER_VERSION = "1.6.1"

INSTRUCTIONS = (
    "HireLocksmiths is a human-vetted directory of U.S. locksmiths. "
    "To help a person who needs a locksmith: call search_locksmiths with their ZIP (preferred) or city, "
    "show 2-3 providers with phone numbers, and only call request_quote or book_job once they have chosen "
    "one and want to be contacted (it creates a real lead and notifies a real business). "
    "Price, ETA and live availability are never pre-listed - the API returns them as null and the locksmith "
    "confirms them; never invent a dollar figure or a number of minutes. "
    "For a LOCKSMITH BUSINESS asking about getting listed or about HireLocksmiths products, call "
    "list_membership_products and hand them the checkout_url; there is no agent-side payment."
)

mcp = FastMCP(
    "hirelocksmiths",
    instructions=INSTRUCTIONS,
    website_url="https://hirelocksmiths.com/for-ai-agents/",
    # 1.6.1: stateless HTTP. Every tool is one independent REST call to the site, so no
    # client session state is needed. In the SDK's default stateful mode every client that
    # connects (assistants, registry health-pollers) gets a server-side session object that
    # is only freed by an explicit DELETE almost no client sends - that is what grew the
    # Render instance past its 512 MB limit on 2026-10-07 (OOM restart).
    stateless_http=True,
)
_client = HLClient()


def _read(title: str, idempotent: bool = True) -> ToolAnnotations:
    return ToolAnnotations(title=title, readOnlyHint=True, destructiveHint=False, idempotentHint=idempotent, openWorldHint=True)


def _write(title: str) -> ToolAnnotations:
    # Creates a lead (side effect, not reversible from the agent side, not destructive to data).
    return ToolAnnotations(title=title, readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)


def _safe(call, **kwargs) -> dict:
    try:
        return call(**kwargs)
    except HLApiError as e:
        return {"ok": False, "error": "api_error", "status": e.status, "detail": e.payload}
    except Exception as e:  # network, parsing, etc.
        return {"ok": False, "error": "request_failed", "detail": str(e)}


@mcp.tool(annotations=_read("Search vetted locksmiths"))
def search_locksmiths(
    location: str,
    service: str = "",
    urgency: str = "",
    budget: str = "",
    limit: int = 5,
) -> dict:
    """Find vetted, licensed locksmiths near a location.

    Use this first when a user needs a locksmith. Returns a ranked list of
    human-vetted providers (featured first) with id, name, city, services,
    rating, verified/featured flags, phone, and a profile URL.

    Args:
        location: A 5-digit US ZIP code (preferred) or a US city name.
        service:  Optional job type, e.g. "lockout", "automotive", "residential",
                  "commercial", "rekey", "install", "safe".
        urgency:  Optional, e.g. "emergency", "today", "scheduled".
        budget:   Optional free-text budget hint.
        limit:    Max results to return (1-20, default 5).

    Note: price and ETA are NOT pre-listed — they are confirmed by the locksmith
    after you call request_quote. Do not invent prices or ETAs.
    """
    return _safe(
        _client.search_locksmiths,
        location=location,
        service=service,
        urgency=urgency,
        budget=budget,
        limit=limit,
    )


@mcp.tool(annotations=_read("Get locksmith profile"))
def get_locksmith(locksmith_id: str) -> dict:
    """Get the full profile for one locksmith by id (from search_locksmiths).

    Returns name, city/state, services, service-area ZIPs, rating, review count,
    verification note, phone, and profile URL.
    """
    return _safe(_client.get_locksmith, locksmith_id=locksmith_id)


@mcp.tool(annotations=_write("Request a quote (creates a lead)"))
def request_quote(
    locksmith_id: str,
    name: str,
    phone: str = "",
    email: str = "",
    zip: str = "",
    service: str = "lockout",
    details: str = "",
    urgency: str = "",
) -> dict:
    """Create a lead: ask a specific locksmith for a quote.

    ONLY call this when the user has chosen a provider and wants to be contacted —
    it sends a real request to the locksmith. Provide a phone (preferred) or email
    so the locksmith can reach the customer. Returns a reference id (HL-####); the
    locksmith confirms availability, price, and ETA directly.

    Args:
        locksmith_id: id from search_locksmiths / get_locksmith.
        name:         Customer name.
        phone:        Customer phone (preferred). Phone OR email is required.
        email:        Customer email (alternative to phone).
        zip:          5-digit ZIP of the job (improves routing/records).
        service:      Job type, e.g. "lockout", "automotive".
        details:      Free-text description of the job.
        urgency:      e.g. "emergency", "today".
    """
    return _safe(
        _client.request_quote,
        locksmith_id=locksmith_id,
        name=name,
        phone=phone,
        email=email,
        zip=zip,
        service=service,
        details=details,
        urgency=urgency,
        agent="mcp",
    )


@mcp.tool(annotations=_write("Request a booking (creates a lead)"))
def book_job(
    locksmith_id: str,
    name: str,
    phone: str = "",
    email: str = "",
    zip: str = "",
    service: str = "lockout",
    preferred_time: str = "",
    details: str = "",
    urgency: str = "",
) -> dict:
    """Create a booking request with a specific locksmith (firmer than request_quote).

    ONLY call when the user wants to book a job — it sends a real request. Provide a
    phone (preferred) or email. `preferred_time` is the requested window, e.g.
    "today 3-5pm". This is a booking REQUEST, not a guaranteed appointment; the
    locksmith confirms the time, price, and ETA. Returns a reference id (HL-####).
    """
    return _safe(
        _client.book_job,
        locksmith_id=locksmith_id,
        name=name,
        phone=phone,
        email=email,
        zip=zip,
        service=service,
        preferred_time=preferred_time,
        details=details,
        urgency=urgency,
        agent="mcp",
    )


@mcp.tool(annotations=_read("Check coverage / availability"))
def check_availability(locksmith_id: str = "", location: str = "") -> dict:
    """Check coverage for one provider (locksmith_id) or an area (location: ZIP or city).

    Returns whether the area is served, how many vetted providers cover it, and how many
    offer 24/7 emergency service. Live availability is confirmed at request_quote — this
    does not return a real-time "available now" status, so don't imply one.
    """
    return _safe(_client.check_availability, locksmith_id=locksmith_id, location=location)


@mcp.tool(annotations=_read("Get ETA proxy"))
def get_eta(location: str) -> dict:
    """Get an ETA proxy for a location (ZIP or city).

    eta_minutes is null — HireLocksmiths does not pre-list ETAs. The tool returns the
    number of vetted providers nearby and whether 24/7 emergency coverage exists (usually
    fastest). For a real ETA, call request_quote and the locksmith confirms it directly.
    Never invent a number of minutes.
    """
    return _safe(_client.get_eta, location=location)


@mcp.tool(annotations=_read("List HireLocksmiths products for locksmith businesses"))
def list_membership_products(city: str = "") -> dict:
    """For LOCKSMITH BUSINESSES (or a tool acting for one): what HireLocksmiths sells and how to buy it.

    Use when a locksmith asks about getting listed, the verified badge, missed-call textback,
    the AI text/voice receptionist, review automation, a microsite, or "Own Your City"
    exclusive leads. NOT for consumers looking for a locksmith - use search_locksmiths for them.

    Returns the live catalog (name, price, billing: year/month/one_time, description,
    requires, checkout_url) plus signup_url. Prices are read from the live pricing page.
    There is no agent-side checkout: give the business the checkout_url. With a city slug
    (e.g. "phoenix") also returns that city's listing count and whether the exclusive
    Own-Your-City slot is currently open.

    Args:
        city: Optional city slug from the directory (lower-case, hyphenated, e.g. "san-antonio").
    """
    return _safe(_client.list_products, city=city)


def main() -> None:
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    if transport in ("streamable-http", "sse"):
        # Hosted/remote mode for marketplaces and high-volume agent callers.
        # Honor $PORT (Render/Railway/Heroku inject it); fall back to MCP_PORT, then 8000.
        mcp.settings.port = int(os.environ.get("PORT") or os.environ.get("MCP_PORT") or "8000")
        mcp.settings.host = os.environ.get("MCP_HOST", "0.0.0.0")

        # The MCP SDK's DNS-rebinding protection rejects any Host header that
        # isn't explicitly allowlisted once transport_security is non-default on
        # the installed SDK version — allowlist the public hostname(s) so real
        # requests through Render/Fly's proxy aren't 421'd. Server has no secrets
        # and no cookies/session auth, so this is low-risk to keep permissive.
        from mcp.server.transport_security import TransportSecuritySettings

        allowed_hosts = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*"]
        # Render auto-injects this for every web service.
        render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME")
        if render_host:
            allowed_hosts.append(render_host)
        # Fly injects FLY_APP_NAME; the public host is <app>.fly.dev.
        fly_app = os.environ.get("FLY_APP_NAME")
        if fly_app:
            allowed_hosts.append(f"{fly_app}.fly.dev")
        # Manual override/extra hosts, comma-separated.
        extra_hosts = os.environ.get("MCP_ALLOWED_HOSTS", "")
        allowed_hosts.extend(h.strip() for h in extra_hosts.split(",") if h.strip())
        # Known-good fallback so the shipped Render service works even if
        # RENDER_EXTERNAL_HOSTNAME is ever unset.
        allowed_hosts.append("hirelocksmiths-mcp.onrender.com")

        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=[],  # requests without an Origin header (all non-browser MCP clients) pass regardless
        )

        mcp.run(transport=transport)
    else:
        mcp.run()  # stdio


if __name__ == "__main__":
    main()
