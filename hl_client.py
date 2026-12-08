"""
Thin REST client for the HireLocksmiths Agent Lead API.

Kept separate from the MCP server so the URL-building, parameter mapping, and
response parsing can be unit-tested offline (httpx.MockTransport) with no network.

The API lives in the WordPress plugin `hl-directory` (agent-api.php):
    GET  {base}/wp-json/hl/v1/agent/search
    GET  {base}/wp-json/hl/v1/agent/locksmith/{id}
    POST {base}/wp-json/hl/v1/agent/quote
    POST {base}/wp-json/hl/v1/agent/book
    GET  {base}/wp-json/hl/v1/agent/availability | /eta
    GET  {base}/wp-json/hl/v1/agent/products      (hl-agent-layer 1.0+)
    GET  {base}/wp-json/hl/v1/agent/products/{key} (hl-agent-layer 1.0.8+)
    POST {base}/wp-json/hl/v1/agent/checkout      (hl-agent-layer 1.0.8+)
"""

from __future__ import annotations

import os
from typing import Any, Optional

import httpx

DEFAULT_BASE = os.environ.get("HL_API_BASE", "https://hirelocksmiths.com").rstrip("/")
DEFAULT_TIMEOUT = float(os.environ.get("HL_API_TIMEOUT", "15"))


def _scrub_listing(rec: Any) -> Any:
    """1.6.1: never relay the retired `verified` flag.

    The 11-16 site build replaces it with `phone_verified` (true only after the owner
    confirmed a code sent to the listed phone) and `checked_date` (YYYY-MM-DD or null).
    An older site response may still carry `verified`; drop it and do NOT turn it into
    phone_verified. Missing new fields are filled honestly: phone_verified=False,
    checked_date=None.
    """
    if isinstance(rec, dict):
        rec.pop("verified", None)
        rec.setdefault("phone_verified", False)
        rec.setdefault("checked_date", None)
        rec["phone_verified"] = bool(rec["phone_verified"])
    return rec


def _scrub_payload(payload: Any) -> Any:
    """Apply _scrub_listing to a locksmith profile or to search/list results."""
    if not isinstance(payload, dict):
        return payload
    for key in ("results", "businesses", "locksmiths"):
        if isinstance(payload.get(key), list):
            payload[key] = [_scrub_listing(r) for r in payload[key]]
    if "id" in payload and "name" in payload:
        _scrub_listing(payload)
    return payload


class HLApiError(RuntimeError):
    """Raised when the API returns a non-2xx response."""

    def __init__(self, status: int, payload: Any):
        self.status = status
        self.payload = payload
        super().__init__(f"HireLocksmiths API error {status}: {payload}")


class HLClient:
    """Synchronous client for the Agent Lead API."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE,
        timeout: float = DEFAULT_TIMEOUT,
        transport: Optional[httpx.BaseTransport] = None,
        user_agent: str = "hirelocksmiths-mcp/1.6",
    ):
        self.base_url = base_url.rstrip("/")
        self._prefix = f"{self.base_url}/wp-json/hl/v1/agent"
        self._client = httpx.Client(
            timeout=timeout,
            transport=transport,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
        )

    # -- low level ------------------------------------------------------
    def _unwrap(self, resp: httpx.Response) -> Any:
        try:
            payload = resp.json()
        except Exception:
            payload = {"raw": resp.text}
        if resp.status_code >= 400:
            raise HLApiError(resp.status_code, payload)
        return payload

    # -- tools ----------------------------------------------------------
    def search_locksmiths(
        self,
        location: str,
        service: str = "",
        urgency: str = "",
        budget: str = "",
        limit: int = 5,
    ) -> dict:
        """Search listed locksmiths. `location` is a 5-digit ZIP or a US city name."""
        params: dict[str, Any] = {"location": location}
        if service:
            params["service"] = service
        if urgency:
            params["urgency"] = urgency
        if budget:
            params["budget"] = budget
        if limit:
            params["limit"] = int(limit)
        resp = self._client.get(f"{self._prefix}/search", params=params)
        return _scrub_payload(self._unwrap(resp))

    def get_locksmith(self, locksmith_id: str) -> dict:
        """Full profile for one locksmith by its public id (e.g. 'l3420')."""
        resp = self._client.get(f"{self._prefix}/locksmith/{locksmith_id}")
        return _scrub_payload(self._unwrap(resp))

    def request_quote(
        self,
        locksmith_id: str,
        name: str = "",
        phone: str = "",
        email: str = "",
        zip: str = "",
        service: str = "lockout",
        details: str = "",
        urgency: str = "",
        agent: str = "ai-agent",
    ) -> dict:
        """Create a lead: ask one locksmith for a quote. Phone OR email required."""
        body = {
            "locksmith_id": locksmith_id,
            "name": name,
            "phone": phone,
            "email": email,
            "zip": zip,
            "service": service,
            "details": details,
            "urgency": urgency,
            "agent": agent,
        }
        resp = self._client.post(f"{self._prefix}/quote", json=body)
        return self._unwrap(resp)

    def book_job(
        self,
        locksmith_id: str,
        name: str = "",
        phone: str = "",
        email: str = "",
        zip: str = "",
        service: str = "lockout",
        preferred_time: str = "",
        details: str = "",
        urgency: str = "",
        agent: str = "ai-agent",
    ) -> dict:
        """Create a booking-intent lead (firmer than a quote). Phone OR email required.
        Still confirmed by the locksmith — not a guaranteed appointment."""
        body = {
            "locksmith_id": locksmith_id,
            "name": name,
            "phone": phone,
            "email": email,
            "zip": zip,
            "service": service,
            "preferred_time": preferred_time,
            "details": details,
            "urgency": urgency,
            "agent": agent,
        }
        resp = self._client.post(f"{self._prefix}/book", json=body)
        return self._unwrap(resp)

    def check_availability(self, locksmith_id: str = "", location: str = "") -> dict:
        """Coverage signal for one provider (locksmith_id) or an area (location).
        Live availability is confirmed at request_quote, not pre-tracked."""
        params: dict[str, Any] = {}
        if locksmith_id:
            params["id"] = locksmith_id
        if location:
            params["location"] = location
        resp = self._client.get(f"{self._prefix}/availability", params=params)
        return self._unwrap(resp)

    def get_eta(self, location: str) -> dict:
        """Coverage/emergency proxy for a location. eta_minutes is null — a live ETA
        comes from the locksmith after request_quote."""
        resp = self._client.get(f"{self._prefix}/eta", params={"location": location})
        return self._unwrap(resp)

    def list_products(self, city: str = "") -> dict:
        """What HireLocksmiths sells to LOCKSMITH BUSINESSES (listing + add-ons), with
        checkout links. Optional city slug adds that city's listing count and whether
        its exclusive (Own Your City) slot is open. Served by hl-agent-layer."""
        params: dict[str, Any] = {}
        if city:
            params["city"] = city
        resp = self._client.get(f"{self._prefix}/products", params=params)
        return self._unwrap(resp)

    def get_product(self, key: str) -> dict:
        """One product for locksmith businesses: what it is, how it works, price, what it
        requires, how to buy, questions and answers. `key` is a product key from
        list_products (e.g. 'ai_voice') or its page slug. Served by hl-agent-layer 1.0.8+."""
        resp = self._client.get(f"{self._prefix}/products/{key}")
        return self._unwrap(resp)

    def start_checkout(self, product: str, email: str, agent: str = "ai-agent") -> dict:
        """Ask the site to email a member their own checkout link for one product.
        Never charges anything and never returns the link. Served by hl-agent-layer 1.0.8+."""
        body = {"product": product, "email": email, "agent": agent}
        resp = self._client.post(f"{self._prefix}/checkout", json=body)
        return self._unwrap(resp)

    def close(self) -> None:
        self._client.close()
