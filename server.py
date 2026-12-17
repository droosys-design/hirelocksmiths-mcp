"""
HireLocksmiths — MCP server (the "agent front door").

Exposes the Agent Lead API as native MCP tools so Claude, ChatGPT, Gemini, and
any MCP-capable client can find a listed locksmith and request a quote.

Tools (every tool carries MCP annotations; reads and writes are separate tools):
    search_locksmiths(location, service?, urgency?, budget?, limit?)      read
    get_locksmith(locksmith_id)                                            read
    check_availability(locksmith_id?, location?)                           read
    get_eta(location)                                                      read
    request_quote(locksmith_id, name, phone?, email?, zip?, ...)           write — creates a lead (destructiveHint)
    book_job(locksmith_id, name, phone?, email?, zip?, preferred_time?...) write — creates a lead (destructiveHint)
    list_membership_products(city?)                                        read — for locksmith businesses (/mcp only)
    get_product(product)                                                   read — one product in full (/mcp only, 1.6.4)
    start_checkout(product, email)                                         write — emails the business owner a checkout link (/mcp only, 1.6.4)

HTTP endpoints (MCP_TRANSPORT=streamable-http), since 1.6.3:
    /mcp                                  all nine tools (Claude directory, registry, other clients)
    /consumer/mcp                         the six consumer tools, no product or checkout tools (ChatGPT app)
    GET /.well-known/openai-apps-challenge  plain text = env OPENAI_APPS_CHALLENGE; 404 when unset
    Every HTTP request prints one JSON line to stdout (prefix "hl-mcp-req"): path, HTTP method,
    status, User-Agent, JSON-RPC method(s), clientInfo name/version on initialize and the tool name
    on tools/call. No IP address, no tool arguments, no customer data.
    1.6.6: no paid placement in tool results (Anthropic directory policy, review of 2026-12-10).
    search_locksmiths asks the site for up to 20 matches, drops the 'featured' (paid) flag and
    orders by relevance only (newest directory check, then rating, then review count) before
    cutting to the caller's limit; get_locksmith drops 'featured' too. Site pages are unchanged.
    1.6.5: every FAILED write call (request_quote, book_job, start_checkout) prints one more JSON
    line (prefix "hl-mcp-wp"): tool, locksmith_id, wp_status, wp_error (the site's error code
    only, never its message), client_name, client_version, probe (true when the client matches a
    known scripted tester or directory probe). No customer name, phone or email.

Run locally (stdio, for Claude Desktop / Claude Code):
    HL_API_BASE=https://hirelocksmiths.com python server.py

Run as a remote HTTP server (for marketplaces / hosted agents):
    MCP_TRANSPORT=streamable-http MCP_PORT=8000 python server.py

Configuration (env):
    HL_API_BASE            base URL of the site (default https://hirelocksmiths.com)
    MCP_TRANSPORT          "stdio" (default) | "streamable-http" | "sse"
    MCP_PORT / PORT        port for HTTP transports (default 8000)
    OPENAI_APPS_CHALLENGE  domain-verification token from the OpenAI apps portal (optional)
"""

from __future__ import annotations

import contextvars
import json
import os
import re
import sys
import time
from collections import OrderedDict
from contextlib import AsyncExitStack, asynccontextmanager

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from hl_client import HLApiError, HLClient

SERVER_VERSION = "1.6.6"
SERVER_NAME = "hirelocksmiths"
WEBSITE_URL = "https://hirelocksmiths.com/for-ai-agents/"
CHALLENGE_PATH = "/.well-known/openai-apps-challenge"
CONSUMER_PATH = "/consumer/mcp"

_CORE_INSTRUCTIONS = (
    "HireLocksmiths is a directory of U.S. locksmiths. Listings come from public records; each listing shows checked_date, "
    "the date HireLocksmiths last checked it (the site shows it as 'Checked <Month YYYY>'; null = not checked yet). "
    "HireLocksmiths does not check licensing or insurance and does not endorse providers; the data carries no licence "
    "or insurance status. "
    "phone_verified is true only after the listing owner confirmed a code sent to the listed phone. "
    "To help a person who needs a locksmith: call search_locksmiths with their ZIP (preferred) or city, "
    "show 2-3 providers with phone numbers, and call request_quote or book_job only once they have chosen "
    "one and want to be contacted (it creates a real lead and notifies a real business). "
    "Price, ETA and live availability are not pre-listed: the API returns them as null and the locksmith "
    "confirms them directly."
)

INSTRUCTIONS = _CORE_INSTRUCTIONS + (
    " For a LOCKSMITH BUSINESS asking about getting listed or about HireLocksmiths products (the listing, missed-call "
    "textback, the AI text assistant, the AI voice receptionist), call list_membership_products, or get_product for "
    "one product in full. To buy: hand them the checkout_url, or, when they ask you to start the purchase and give the "
    "email they log in to HireLocksmiths with, call start_checkout: the site emails the owner a one-time checkout link "
    "and the owner confirms the card on Stripe. An assistant cannot pay and never receives the link. "
    "If their business is already listed, hand them the claim_url and claim_steps from get_locksmith; only the business "
    "can finish a claim, because the code goes to the listed phone."
)

CONSUMER_INSTRUCTIONS = _CORE_INSTRUCTIONS + (
    " If a locksmith business wants to claim its listing, get_locksmith returns claim_url and claim_steps; only the "
    "business can finish a claim, because the code goes to the listed phone."
)


def _make_server(instructions: str, streamable_http_path: str) -> FastMCP:
    server = FastMCP(
        SERVER_NAME,
        instructions=instructions,
        website_url=WEBSITE_URL,
        # 1.6.1: stateless HTTP. Every tool is one independent REST call to the site, so no
        # client session state is needed. In the SDK's default stateful mode every client that
        # connects gets a server-side session object that is only freed by an explicit DELETE
        # almost no client sends - that grew the Render instance past 512 MB on 2026-10-07.
        stateless_http=True,
        streamable_http_path=streamable_http_path,
    )
    # 1.6.3 (G9): FastMCP takes no version argument, so serverInfo showed the SDK's own
    # version (1.30.0). Set our release on the low-level server.
    server._mcp_server.version = SERVER_VERSION
    return server


mcp = _make_server(INSTRUCTIONS, "/mcp")                       # full server: 9 tools
consumer_mcp = _make_server(CONSUMER_INSTRUCTIONS, CONSUMER_PATH)  # consumer server: 6 tools
_client = HLClient()


def _read(title: str, idempotent: bool = True) -> ToolAnnotations:
    return ToolAnnotations(title=title, readOnlyHint=True, destructiveHint=False, idempotentHint=idempotent, openWorldHint=True)


def _write(title: str) -> ToolAnnotations:
    # 1.6.3 (G2): creates a lead and texts/emails a real business. The send cannot be taken back,
    # so the tool is marked destructive (OpenAI: true for irreversible sends; Claude may then ask
    # the user to confirm, which is what we want).
    return ToolAnnotations(title=title, readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)


def _safe(call, **kwargs) -> dict:
    try:
        return call(**kwargs)
    except HLApiError as e:
        return {"ok": False, "error": "api_error", "status": e.status, "detail": e.payload}
    except Exception as e:  # network, parsing, etc.
        return {"ok": False, "error": "request_failed", "detail": str(e)}


# ---------------------------------------------------------------------------
# 1.6.5: one log line per failed write call
# ---------------------------------------------------------------------------

WRITE_LOG_PREFIX = "hl-mcp-wp"
_log_stream = None  # None = sys.stdout at call time (tests may set a stream)

# Per-HTTP-request facts set by RequestLogMiddleware (User-Agent, clientInfo if the same body
# carried an initialize). Tool functions run inside the request's task, so they can read it.
_REQUEST_INFO: contextvars.ContextVar = contextvars.ContextVar("hl_request_info", default=None)

# Stateless HTTP: a tools/call request carries no clientInfo (only initialize does, in an
# earlier request). Remember the last initialize per User-Agent for 15 minutes so a failed
# write can name the client. Keyed on the User-Agent only (no IP); at most 256 entries.
_RECENT_INIT: "OrderedDict[str, tuple[str | None, str | None, float]]" = OrderedDict()
_RECENT_INIT_TTL = 900.0
_RECENT_INIT_MAX = 256

# Scripted testers and directory probes. Sources: autopilot/runs/2026-12-16_0152_fix-agent-quote-404
# /RESULT.md (python-httpx with clientInfo "mcp" 0.1.0 = bare Python MCP SDK, patchbay-audit, glimind,
# mcpize, jishie) and seo/MCP_CLIENT_FILTER_2026-12-15.md rule 3 (directory / tester names).
PROBE_CLIENT_NAMES = (
    "patchbay", "glimind", "mcpize", "jishie",
    "brickblue", "brick.blue", "kitscout", "mcpcheckup", "verifymcp", "rokmcp", "prong", "supermarket",
    "mcp-index", "mcpyp", "faceabot", "pippdiscovery", "mcpbeat", "hostedmcp", "alalanet", "contextdog", "glama",
)
PROBE_UA_PREFIXES = ("python-httpx",)
_SDK_DEFAULT_CLIENT = ("mcp", "0.1.0")  # the Python MCP SDK's default clientInfo


def is_probe(client_name, client_version, ua) -> bool:
    """True when the caller looks like a scripted tester or directory probe, not an assistant."""
    name = (client_name or "").strip().lower()
    ver = (client_version or "").strip()
    agent = (ua or "").strip().lower()
    if (name, ver) == _SDK_DEFAULT_CLIENT:
        return True
    if name and any(p in name for p in PROBE_CLIENT_NAMES):
        return True
    if agent and any(agent.startswith(p) for p in PROBE_UA_PREFIXES):
        return True
    if agent and any(p in agent for p in PROBE_CLIENT_NAMES):
        return True
    return False


def _remember_init(ua, client, version) -> None:
    key = (ua or "")[:200]
    _RECENT_INIT[key] = (client, version, time.monotonic())
    _RECENT_INIT.move_to_end(key)
    while len(_RECENT_INIT) > _RECENT_INIT_MAX:
        _RECENT_INIT.popitem(last=False)


def _recent_init(ua):
    hit = _RECENT_INIT.get((ua or "")[:200])
    if hit and time.monotonic() - hit[2] <= _RECENT_INIT_TTL:
        return hit[0], hit[1]
    return None, None


def _client_facts() -> dict:
    """Who is calling: clientInfo from the MCP session (stdio), the same HTTP body, or the last
    initialize with the same User-Agent (stateless HTTP); plus the User-Agent for the probe test."""
    name = version = None
    source = "none"
    try:
        cp = mcp.get_context().session.client_params
        if cp is not None and getattr(cp, "clientInfo", None) is not None:
            name, version, source = cp.clientInfo.name, cp.clientInfo.version, "session"
    except Exception:
        pass
    info = _REQUEST_INFO.get() or {}
    ua = info.get("ua")
    if name is None and info.get("client"):
        name, version, source = info.get("client"), info.get("client_version"), "request"
    if name is None and ua is not None:
        n, v = _recent_init(ua)
        if n is not None:
            name, version, source = n, v, "recent_initialize_same_ua"
    return {"client_name": _clip(name, 80), "client_version": _clip(version, 40), "ua": ua, "client_source": source}


_ID_OK = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
_CODE_OK = re.compile(r"^[A-Za-z0-9_.:-]{1,60}$")
_DIGITS7 = re.compile(r"\d{7,}")


def _safe_id(v):
    """A listing id as sent by the caller; anything that could be contact data is withheld."""
    if v is None or v == "":
        return None
    s = str(v).strip()
    if "@" in s or _DIGITS7.search(re.sub(r"[\s().+-]", "", s)) or not _ID_OK.match(s):
        return "withheld"
    return s


def _wp_error_code(payload, status) -> str:
    """The site's error code only (e.g. unknown_locksmith, contact_required), never its message."""
    code = None
    if isinstance(payload, dict):
        code = payload.get("error") or payload.get("code")
    if isinstance(code, str) and _CODE_OK.match(code):
        return code
    return f"http_{status}" if status else "unknown"


def _log_write_failure(tool: str, locksmith_id, wp_status, wp_error: str, product=None) -> None:
    facts = _client_facts()
    line = {
        "t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "v": SERVER_VERSION,
        "tool": tool,
        "locksmith_id": _safe_id(locksmith_id),
        "wp_status": wp_status,
        "wp_error": wp_error,
        "client_name": facts["client_name"],
        "client_version": facts["client_version"],
        "probe": is_probe(facts["client_name"], facts["client_version"], facts["ua"]),
        "client_source": facts["client_source"],
    }
    if product is not None:
        line["product"] = _safe_id(product)
    try:
        print(WRITE_LOG_PREFIX + " " + json.dumps(line, separators=(",", ":")), file=_log_stream or sys.stdout, flush=True)
    except Exception:
        pass


def _safe_write(tool: str, call, **kwargs) -> dict:
    """_safe() for the three write tools, plus one stdout line when the call fails."""
    locksmith_id = kwargs.get("locksmith_id")
    product = kwargs.get("product")
    try:
        out = call(**kwargs)
    except HLApiError as e:
        _log_write_failure(tool, locksmith_id, e.status, _wp_error_code(e.payload, e.status), product)
        return {"ok": False, "error": "api_error", "status": e.status, "detail": e.payload}
    except Exception as e:  # network, parsing, etc.
        _log_write_failure(tool, locksmith_id, None, "request_failed:" + type(e).__name__, product)
        return {"ok": False, "error": "request_failed", "detail": str(e)}
    if isinstance(out, dict) and out.get("ok") is False:
        _log_write_failure(tool, locksmith_id, 200, _wp_error_code(out, 200), product)
    return out


# ---------------------------------------------------------------------------
# 1.6.6: relevance-only ordering (no paid placement in tool results)
# ---------------------------------------------------------------------------

def _relevance_key(row: dict):
    checked = row.get("checked_date") or ""
    try:
        rating = float(row.get("rating") or 0)
    except (TypeError, ValueError):
        rating = 0.0
    try:
        reviews = int(row.get("review_count") or 0)
    except (TypeError, ValueError):
        reviews = 0
    return (str(checked), rating, reviews)


def _relevance_only(out, limit: int):
    """Drop the paid 'featured' flag and order results on relevance alone."""
    if not isinstance(out, dict) or not isinstance(out.get("results"), list):
        return out
    rows = [r for r in out["results"] if isinstance(r, dict)]
    for r in rows:
        r.pop("featured", None)
    rows.sort(key=_relevance_key, reverse=True)  # stable: ties keep the site's order
    out["results"] = rows[:limit]
    if "count" in out:
        out["count"] = len(out["results"])
    out["order"] = "relevance: most recently checked, then rating, then review count; no paid positions"
    return out


# ---------------------------------------------------------------------------
# Tool functions (registered on one or both servers below)
# ---------------------------------------------------------------------------

def search_locksmiths(
    location: str,
    service: str = "",
    urgency: str = "",
    budget: str = "",
    limit: int = 5,
) -> dict:
    """Find listed locksmiths near a U.S. ZIP code or city; each result shows the date HireLocksmiths last checked the listing.

    Returns up to 20 (default 5) listed providers with id, name, city, services, rating,
    phone, profile URL and the flags phone_verified and checked_date. Results are ordered
    by relevance only (most recently checked first, then rating, then number of reviews);
    no position is paid for. phone_verified is true only if the owner confirmed a code
    sent to the listed phone; checked_date is YYYY-MM-DD or null (not checked yet).
    Licensing and insurance are not checked. rating 0 means no reviews on file.
    The order is not a recommendation.

    Args:
        location: A 5-digit US ZIP code (preferred) or a US city name.
        service:  Optional job type, e.g. "lockout", "automotive", "residential",
                  "commercial", "rekey", "install", "safe".
        urgency:  Optional, e.g. "emergency", "today", "scheduled".
        budget:   Optional free-text budget hint.
        limit:    Max results to return (1-20, default 5).

    price_range and eta_minutes are always null: the locksmith sets the price and
    arrival time after a request_quote.
    """
    try:
        want = max(1, min(20, int(limit or 5)))
    except (TypeError, ValueError):
        want = 5
    out = _safe(
        _client.search_locksmiths,
        location=location,
        service=service,
        urgency=urgency,
        budget=budget,
        limit=20,
    )
    return _relevance_only(out, want)


def get_locksmith(locksmith_id: str) -> dict:
    """Get the full profile for one listed locksmith by id (from search_locksmiths).

    Returns name, city/state, services, service-area ZIPs, rating, review count,
    phone, phone_verified, checked_date (the date HireLocksmiths last checked the listing,
    or null if not checked yet), profile URL, and claim_url + claim_steps for a business
    owner who wants to claim the listing. A claim can only be finished by the business,
    because the code goes to the listed phone. The licence field is null: licensing and
    insurance are not checked.
    """
    out = _safe(_client.get_locksmith, locksmith_id=locksmith_id)
    if isinstance(out, dict):
        out.pop("featured", None)
    return out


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
    """Create a lead: send one quote request to a specific listed locksmith.

    Side effect: the request goes to that business by SMS and/or email and cannot be
    unsent. It is meant for a user who has chosen a provider and wants to be contacted.
    A real customer phone (preferred) or email is required; placeholder contacts are
    rejected. The site accepts up to 8 quote or booking requests per hour from
    this server (shared by all assistant users); more return a rate-limit error. Returns a reference id
    (HL-####); the locksmith confirms availability, price and ETA directly.

    Args:
        locksmith_id: id from search_locksmiths / get_locksmith.
        name:         Customer name.
        phone:        Customer phone (preferred). Phone OR email is required.
        email:        Customer email (alternative to phone).
        zip:          5-digit ZIP of the job.
        service:      Job type, e.g. "lockout", "automotive".
        details:      Free-text description of the job.
        urgency:      e.g. "emergency", "today".
    """
    return _safe_write(
        "request_quote",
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
    """Create a lead marked as a booking request with a specific listed locksmith, with a preferred time.

    Side effect: the request goes to that business by SMS and/or email and cannot be
    unsent. It is a booking request, not a confirmed appointment; the locksmith confirms
    time, price and ETA. A real customer phone (preferred) or email is required.
    preferred_time is the requested window, e.g. "today 3-5pm". Returns a reference id
    (HL-####).
    """
    return _safe_write(
        "book_job",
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


def check_availability(locksmith_id: str = "", location: str = "") -> dict:
    """Check listed coverage for one provider (locksmith_id) or an area (location: ZIP or city).

    Returns whether the area is served, how many listed providers cover it, and how many
    list 24/7 emergency service. This is listing coverage, not a real-time "available now"
    status; live availability is confirmed by the locksmith after request_quote.
    """
    return _safe(_client.check_availability, locksmith_id=locksmith_id, location=location)


def get_eta(location: str) -> dict:
    """Get arrival-time context for a location (ZIP or city): nearby listed providers and 24/7 coverage.

    eta_minutes is always null: HireLocksmiths does not hold arrival times. The tool
    returns the number of listed providers nearby and whether 24/7 emergency coverage is
    listed. A real ETA comes from the locksmith after request_quote.
    """
    return _safe(_client.get_eta, location=location)


def list_membership_products(city: str = "") -> dict:
    """For LOCKSMITH BUSINESSES: what HireLocksmiths sells to locksmiths and where to buy it.

    For a locksmith asking about getting listed, the phone-confirmed listing, missed-call
    textback, the AI text/voice receptionist, review automation, a microsite, or "Own Your
    City" exclusive leads. Consumers looking for a locksmith are served by search_locksmiths.

    Returns the live catalog (name, price, billing: year/month/one_time, description,
    requires, checkout_url) plus signup_url, how_it_works, the claim steps for a business
    that is already listed (claim.claim_url_template, claim.claim_steps) and refund_summary
    (copied word for word from the /refunds/ page). Prices are read from the live pricing
    page. Each product also has product_url (its own page). Payment happens on checkout_url,
    on Stripe; start_checkout can email the owner that link. With a city slug
    (e.g. "phoenix") also returns that city's listing count and whether the exclusive
    Own-Your-City slot is currently open.

    Args:
        city: Optional city slug from the directory (lower-case, hyphenated, e.g. "san-antonio").
    """
    return _safe(_client.list_products, city=city)


def get_product(product: str) -> dict:
    """For LOCKSMITH BUSINESSES: one HireLocksmiths product in full.

    For a locksmith asking what a product is, how it works, what it costs or how to buy it:
    the phone-confirmed listing, missed-call textback, the AI text assistant, the AI voice
    receptionist, the review request message, the web page with a QR badge, or Own Your City.

    Returns name, kind, price, billing (year/month/one_time), what_it_is and how_it_works
    (the site's own product copy), requires (products needed first), cancel, refund_summary
    (copied word for word from the /refunds/ page), product_url, markdown_url, checkout_url,
    how_to_buy (steps) and faq. The text is the site's own product copy; it carries no
    ratings, customer counts or testimonials.

    Args:
        product: Product key from list_membership_products: listing, textback, ai_text,
                 ai_voice, reviews, microsite or exclusive_city.
    """
    return _safe(_client.get_product, key=product)


def start_checkout(product: str, email: str) -> dict:
    """For LOCKSMITH BUSINESSES: start a purchase by emailing the owner a checkout link.

    Side effect: if the email is the login email of a HireLocksmiths business account, the
    site sends that mailbox one email with a one-time link. The link signs the owner in and
    opens Stripe's payment page for the product. The email cannot be unsent. It is meant for
    a business owner who asked to buy this product and gave their own login email.

    Nothing is charged by this tool: the owner confirms the card on Stripe. The response
    is the same whether or not an account uses that email, and it does not contain the
    link, so this tool cannot confirm that an email was sent. When no email arrives,
    if_no_email_arrives lists the reasons and the claim, join and log-in links to hand
    over. Limits: 3 requests a day per email; more return rate_limited and send nothing.

    Args:
        product: Product key from list_membership_products, e.g. "ai_voice".
        email:   The email the business logs in to HireLocksmiths with.
    """
    return _safe_write("start_checkout", _client.start_checkout, product=product, email=email, agent="mcp")


# (function, annotations, on consumer path?) — order = tools/list order
_TOOLS = [
    (search_locksmiths, _read("Search listed locksmiths"), True),
    (get_locksmith, _read("Get locksmith profile"), True),
    (request_quote, _write("Request a quote (creates a lead)"), True),
    (book_job, _write("Request a booking (creates a lead)"), True),
    (check_availability, _read("Check listed coverage"), True),
    (get_eta, _read("Get arrival-time context"), True),
    (list_membership_products, _read("List HireLocksmiths products for locksmith businesses"), False),
    (get_product, _read("Get one HireLocksmiths product for locksmith businesses"), False),
    (start_checkout, _write("Email the business owner a checkout link"), False),
]

for _fn, _ann, _consumer in _TOOLS:
    mcp.add_tool(_fn, annotations=_ann)
    if _consumer:
        consumer_mcp.add_tool(_fn, annotations=_ann)


# ---------------------------------------------------------------------------
# HTTP layer (1.6.3)
# ---------------------------------------------------------------------------

def _clip(v, n: int = 120):
    if v is None:
        return None
    s = str(v).replace("\n", " ").replace("\r", " ")
    return s[:n]


def _rpc_summary(body: bytes) -> dict:
    """Pull only non-personal routing facts out of a JSON-RPC body (single or batch)."""
    out: dict = {}
    if not body:
        return out
    try:
        data = json.loads(body)
    except Exception:
        return {"rpc": "unparsed"}
    msgs = data if isinstance(data, list) else [data]
    methods, tools = [], []
    for m in msgs[:20]:
        if not isinstance(m, dict):
            continue
        meth = m.get("method")
        if meth:
            methods.append(_clip(meth, 60))
        params = m.get("params") if isinstance(m.get("params"), dict) else {}
        if meth == "initialize":
            ci = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
            out["client"] = _clip(ci.get("name"), 80)
            out["client_version"] = _clip(ci.get("version"), 40)
            out["protocol"] = _clip(params.get("protocolVersion"), 20)
        elif meth == "tools/call":
            tools.append(_clip(params.get("name"), 60))
        elif "result" in m or "error" in m:
            methods.append("response")
    if methods:
        out["rpc"] = ",".join(methods)
    if tools:
        out["tool"] = ",".join(tools)
    return out


class RequestLogMiddleware:
    """ASGI wrapper: one stdout line per HTTP request (stateless_http has no session to log from).

    Logged: time, path, HTTP method, status, ms, User-Agent, JSON-RPC method(s), clientInfo
    name/version/protocol on initialize, tool name on tools/call. Never logged: IP address,
    tool arguments, customer names, phones or emails.
    """

    MAX_PARSE = 1_000_000  # bytes; larger bodies pass through unparsed

    def __init__(self, app, stream=None):
        self.app = app
        self.stream = stream or sys.stdout

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        started = time.monotonic()
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        status = {"code": None}

        # Buffer the request body so it can be inspected, then replay it to the app.
        buffered = []
        body = b""
        if scope.get("method") == "POST":
            more = True
            while more:
                msg = await receive()
                buffered.append(msg)
                if msg.get("type") != "http.request":
                    break
                if len(body) <= self.MAX_PARSE:
                    body += msg.get("body", b"")
                more = msg.get("more_body", False)

        async def replay():
            if buffered:
                return buffered.pop(0)
            return await receive()

        async def send_wrap(message):
            if message.get("type") == "http.response.start":
                status["code"] = message.get("status")
            await send(message)

        # 1.6.5: hand the User-Agent (and clientInfo, if this body is an initialize) to the tools,
        # so a failed write call can name its client. Never the IP.
        summary = _rpc_summary(body) if (body and len(body) <= self.MAX_PARSE) else {}
        ua = headers.get("user-agent")
        if summary.get("client") is not None:
            _remember_init(ua, summary.get("client"), summary.get("client_version"))
        token = _REQUEST_INFO.set({"ua": ua, "client": summary.get("client"), "client_version": summary.get("client_version")})

        try:
            await self.app(scope, replay if scope.get("method") == "POST" else receive, send_wrap)
        finally:
            _REQUEST_INFO.reset(token)
            line = {
                "t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "path": _clip(scope.get("path"), 100),
                "http": scope.get("method"),
                "status": status["code"],
                "ms": int((time.monotonic() - started) * 1000),
                "ua": _clip(headers.get("user-agent"), 200),
                "v": SERVER_VERSION,
            }
            line.update(summary)
            try:
                print("hl-mcp-req " + json.dumps(line, separators=(",", ":")), file=self.stream, flush=True)
            except Exception:
                pass


async def openai_apps_challenge(request):
    """G4: serve the OpenAI apps domain-verification token as plain text; 404 when unset."""
    from starlette.responses import PlainTextResponse

    token = os.environ.get("OPENAI_APPS_CHALLENGE", "").strip()
    if not token:
        return PlainTextResponse("Not Found", status_code=404)
    return PlainTextResponse(token)


def _transport_security():
    # The SDK's DNS-rebinding protection rejects any Host header that isn't allowlisted.
    # Server has no secrets and no cookie/session auth, so a permissive list is low-risk.
    from mcp.server.transport_security import TransportSecuritySettings

    allowed_hosts = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*"]
    render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME")  # Render injects this
    if render_host:
        allowed_hosts.append(render_host)
    fly_app = os.environ.get("FLY_APP_NAME")  # Fly: <app>.fly.dev
    if fly_app:
        allowed_hosts.append(f"{fly_app}.fly.dev")
    extra_hosts = os.environ.get("MCP_ALLOWED_HOSTS", "")  # comma-separated extras (e.g. a custom domain)
    allowed_hosts.extend(h.strip() for h in extra_hosts.split(",") if h.strip())
    allowed_hosts.append("hirelocksmiths-mcp.onrender.com")  # known-good fallback
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=[],  # requests without an Origin header (all non-browser MCP clients) pass regardless
    )


def build_http_app(log_stream=None):
    """One Starlette app: /mcp (full), /consumer/mcp (consumer), the challenge route, request logging."""
    from starlette.applications import Starlette
    from starlette.routing import Route

    sec = _transport_security()
    for server in (mcp, consumer_mcp):
        server.settings.transport_security = sec
    full_app = mcp.streamable_http_app()
    consumer_app = consumer_mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(mcp.session_manager.run())
            await stack.enter_async_context(consumer_mcp.session_manager.run())
            yield

    routes = [Route(CHALLENGE_PATH, openai_apps_challenge, methods=["GET", "HEAD"])]
    routes += list(full_app.routes) + list(consumer_app.routes)
    app = Starlette(routes=routes, lifespan=lifespan)
    return RequestLogMiddleware(app, stream=log_stream)


def main() -> None:
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    port = int(os.environ.get("PORT") or os.environ.get("MCP_PORT") or "8000")  # Render injects $PORT
    host = os.environ.get("MCP_HOST", "0.0.0.0")
    if transport == "streamable-http":
        import uvicorn

        # access_log off: uvicorn's own line includes the caller IP; RequestLogMiddleware
        # prints the one line per request we keep.
        uvicorn.run(build_http_app(), host=host, port=port, log_level="info", access_log=False)
    elif transport == "sse":
        mcp.settings.port = port
        mcp.settings.host = host
        mcp.settings.transport_security = _transport_security()
        mcp.run(transport="sse")
    else:
        mcp.run()  # stdio (full tool set)


if __name__ == "__main__":
    main()
