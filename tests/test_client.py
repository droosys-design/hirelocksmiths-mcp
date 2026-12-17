"""
Offline contract tests for HLClient — no network.

Uses httpx.MockTransport to assert the client builds the right URLs/params,
maps the request body correctly, and parses / raises on responses the way the
WordPress agent-api.php endpoints actually behave.

Run:  python -m pytest -q   (from agent-api/mcp-server)
   or python tests/test_client.py
"""

import json
import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from hl_client import HLApiError, HLClient  # noqa: E402

BASE = "https://example.test"
PREFIX = "/wp-json/hl/v1/agent"

# captures the last request the handler saw, for assertions
seen = {}


def handler(request: httpx.Request) -> httpx.Response:
    seen["method"] = request.method
    seen["path"] = request.url.path
    seen["params"] = dict(request.url.params)
    seen["body"] = request.content.decode() if request.content else ""

    p = request.url.path
    if p == f"{PREFIX}/search":
        return httpx.Response(
            200,
            json={
                "count": 2,
                "query": {"matched_by": "zip:72701"},
                "results": [
                    {"id": "l1", "name": "Featured Lock", "featured": True, "rating": 4.9, "review_count": 120, "verified": True, "phone_verified": True, "checked_date": "2026-11-16"},
                    {"id": "l2", "name": "Plain Lock", "featured": False, "rating": 4.2, "review_count": 8, "verified": True},
                ],
            },
        )
    if p.startswith(f"{PREFIX}/locksmith/"):
        lid = p.rsplit("/", 1)[-1]
        if lid == "missing":
            return httpx.Response(404, json={"error": "not_found", "id": lid})
        return httpx.Response(200, json={"id": lid, "name": "Acme Lock & Key", "verified": True, "service_area_zips": ["72701"]})
    if p == f"{PREFIX}/quote":
        body = json.loads(request.content.decode())
        if not body.get("phone") and not body.get("email"):
            return httpx.Response(400, json={"ok": False, "error": "contact_required"})
        return httpx.Response(200, json={"ok": True, "lead_id": 555, "reference": "HL-555", "status": "routed", "locksmith": {"id": body["locksmith_id"]}})
    if p == f"{PREFIX}/book":
        body = json.loads(request.content.decode())
        return httpx.Response(200, json={"ok": True, "lead_id": 777, "reference": "HL-777", "intent": "booking", "status": "routed", "preferred_echo": body.get("preferred_time", "")})
    if p == f"{PREFIX}/availability":
        return httpx.Response(200, json={"covered": True, "providers_nearby": 4, "emergency_capable": 2})
    if p == f"{PREFIX}/eta":
        return httpx.Response(200, json={"eta_minutes": None, "providers_nearby": 4, "emergency_coverage": True})
    if p == f"{PREFIX}/products":
        out = {"products": [{"key": "listing", "price": 29, "billing": "year", "checkout_url": "https://example.test/join-network/"}], "signup_url": "https://example.test/join-network/"}
        if request.url.params.get("city") == "phoenix":
            out["city"] = {"slug": "phoenix", "listed_locksmiths": 2, "exclusive_slot": "open"}
        return httpx.Response(200, json=out)
    return httpx.Response(404, json={"error": "no_route"})


def make_client() -> HLClient:
    return HLClient(base_url=BASE, transport=httpx.MockTransport(handler))


def test_search_builds_params_and_ranks():
    c = make_client()
    out = c.search_locksmiths(location="72701", service="car lockout", urgency="emergency", limit=3)
    assert seen["method"] == "GET"
    assert seen["path"] == f"{PREFIX}/search"
    assert seen["params"]["location"] == "72701"
    assert seen["params"]["service"] == "car lockout"
    assert seen["params"]["urgency"] == "emergency"
    assert seen["params"]["limit"] == "3"
    assert out["count"] == 2
    # featured provider is first
    assert out["results"][0]["id"] == "l1"
    assert out["results"][0]["featured"] is True
    c.close()


def test_search_omits_empty_optional_params():
    c = make_client()
    c.search_locksmiths(location="Fayetteville")
    assert "service" not in seen["params"]
    assert "urgency" not in seen["params"]
    assert "budget" not in seen["params"]
    c.close()


def test_get_locksmith_ok():
    c = make_client()
    out = c.get_locksmith("l3420")
    assert seen["path"] == f"{PREFIX}/locksmith/l3420"
    assert out["id"] == "l3420"
    assert "verified" not in out
    assert out["phone_verified"] is False and out["checked_date"] is None
    c.close()


def test_search_never_emits_verified():
    c = make_client()
    out = c.search_locksmiths(location="72701")
    for r in out["results"]:
        assert "verified" not in r
        assert "phone_verified" in r and "checked_date" in r
    assert out["results"][0]["phone_verified"] is True
    assert out["results"][0]["checked_date"] == "2026-11-16"
    assert out["results"][1]["phone_verified"] is False  # old 'verified': True must not become phone_verified
    assert '"verified"' not in json.dumps(out)
    c.close()


def test_get_locksmith_404_raises():
    c = make_client()
    try:
        c.get_locksmith("missing")
        assert False, "expected HLApiError"
    except HLApiError as e:
        assert e.status == 404
        assert e.payload["error"] == "not_found"
    c.close()


def test_request_quote_posts_body():
    c = make_client()
    out = c.request_quote(locksmith_id="l1", name="Dana", phone="479-555-0100", zip="72701", service="lockout", details="trunk")
    assert seen["method"] == "POST"
    assert seen["path"] == f"{PREFIX}/quote"
    body = json.loads(seen["body"])
    assert body["locksmith_id"] == "l1"
    assert body["name"] == "Dana"
    assert body["phone"] == "479-555-0100"
    assert out["ok"] is True
    assert out["reference"] == "HL-555"
    assert out["status"] == "routed"
    c.close()


def test_request_quote_requires_contact():
    c = make_client()
    try:
        c.request_quote(locksmith_id="l1", name="NoContact")
        assert False, "expected HLApiError 400"
    except HLApiError as e:
        assert e.status == 400
        assert e.payload["error"] == "contact_required"
    c.close()


def test_book_job_posts_preferred_time():
    c = make_client()
    out = c.book_job(locksmith_id="l1", name="Dana", phone="479-555-0100", preferred_time="today 3-5pm")
    assert seen["method"] == "POST"
    assert seen["path"] == f"{PREFIX}/book"
    body = json.loads(seen["body"])
    assert body["preferred_time"] == "today 3-5pm"
    assert out["intent"] == "booking"
    assert out["reference"] == "HL-777"
    c.close()


def test_check_availability_by_location():
    c = make_client()
    out = c.check_availability(location="72701")
    assert seen["path"] == f"{PREFIX}/availability"
    assert seen["params"]["location"] == "72701"
    assert out["covered"] is True
    assert out["providers_nearby"] == 4
    c.close()


def test_check_availability_by_id_param():
    c = make_client()
    c.check_availability(locksmith_id="l3497")
    assert seen["params"]["id"] == "l3497"
    assert "location" not in seen["params"]
    c.close()


def test_get_eta_returns_null_minutes():
    c = make_client()
    out = c.get_eta(location="phoenix")
    assert seen["path"] == f"{PREFIX}/eta"
    assert seen["params"]["location"] == "phoenix"
    assert out["eta_minutes"] is None      # never fabricated
    assert out["emergency_coverage"] is True
    c.close()


def test_list_products_without_city():
    c = make_client()
    out = c.list_products()
    assert seen["path"] == f"{PREFIX}/products"
    assert "city" not in seen["params"]
    assert out["products"][0]["checkout_url"].endswith("/join-network/")
    assert "city" not in out
    c.close()


def test_list_products_with_city():
    c = make_client()
    out = c.list_products(city="phoenix")
    assert seen["params"]["city"] == "phoenix"
    assert out["city"]["exclusive_slot"] == "open"
    c.close()


def test_user_agent_is_versioned():
    c = make_client()
    assert c._client.headers["User-Agent"] == "hirelocksmiths-mcp/1.6"
    c.close()


def _run_all():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
        passed += 1
    print(f"\n{passed}/{len(fns)} tests passed")



# --- 1.6.2 (2026-11-25) -------------------------------------------------------

def test_get_locksmith_passes_claim_fields_through():
    def h(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "id": "l3497", "name": "Arizona Mobile Locksmith", "phone_verified": False, "checked_date": None,
            "claim_url": "https://example.test/join-network/?claim=l3497",
            "claim_steps": ["1. Open https://example.test/join-network/?claim=l3497 (the claim page for this listing)."],
        })
    c = HLClient(base_url=BASE, transport=httpx.MockTransport(h))
    out = c.get_locksmith("l3497")
    assert out["claim_url"].endswith("/join-network/?claim=l3497")
    assert out["claim_steps"] and out["claim_steps"][0].startswith("1. Open")
    c.close()


def test_list_products_passes_refund_summary_verbatim():
    text = "You can cancel any time and stop being billed at the end of the current period. Inside a 7-day refund window we\u2019ll refund the most recent payment in full."
    def h(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"products": [], "refund_summary": text, "claim": {"claim_url_template": "https://example.test/join-network/?claim={id}", "claim_steps": ["1."]}})
    c = HLClient(base_url=BASE, transport=httpx.MockTransport(h))
    out = c.list_products()
    assert out["refund_summary"] == text
    assert out["claim"]["claim_url_template"].endswith("?claim={id}")
    c.close()


def _server_text() -> str:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "server.py"), encoding="utf-8") as f:
        src = f.read()
    with open(os.path.join(here, "server.json"), encoding="utf-8") as f:
        man = f.read()
    return src + "\n" + man


def test_no_vetted_wording_anywhere_agents_read():
    t = _server_text().lower()
    assert "vetted" not in t
    assert "licensed locksmith" not in t
    assert "checked_date" in t and "last checked" in t


def test_version_is_1_6_5_everywhere():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    man = json.load(open(os.path.join(here, "server.json"), encoding="utf-8"))
    assert man["version"] == "1.6.6"
    assert man["_meta"]["io.modelcontextprotocol.registry/publisher-provided"]["version"] == "1.6.6"
    assert len(man["description"]) <= 100  # registry limit
    assert 'SERVER_VERSION = "1.6.6"' in _server_text()



# --- 1.6.4 (2026-12-06) -------------------------------------------------------

def _h164(request: httpx.Request) -> httpx.Response:
    seen["method"] = request.method
    seen["path"] = request.url.path
    seen["body"] = request.content.decode() if request.content else ""
    p = request.url.path
    if p == f"{PREFIX}/products/ai_voice":
        return httpx.Response(200, json={"key": "ai_voice", "name": "AI Voice", "price": 199, "billing": "month",
                                         "requires": [{"key": "listing"}], "checkout_url": "https://example.test/dashboard?hl_buy=ai_voice",
                                         "how_to_buy": ["1", "2", "3"], "faq": [{"question": "q", "answer": "a"}]})
    if p.startswith(f"{PREFIX}/products/"):
        return httpx.Response(404, json={"error": "unknown_product"})
    if p == f"{PREFIX}/checkout":
        body = json.loads(request.content.decode())
        if body.get("product") != "ai_voice":
            return httpx.Response(400, json={"ok": False, "error": "unknown_product"})
        if "@" not in body.get("email", ""):
            return httpx.Response(400, json={"ok": False, "error": "invalid_email"})
        if body.get("email") == "limited@example.test":
            return httpx.Response(429, json={"ok": False, "error": "rate_limited", "retry_after_seconds": 60})
        return httpx.Response(202, json={"ok": True, "status": "link_emailed_if_account_exists", "charged": False})
    return httpx.Response(404, json={"error": "no_route"})


def test_get_product_path_and_fields():
    c = HLClient(base_url=BASE, transport=httpx.MockTransport(_h164))
    out = c.get_product("ai_voice")
    assert seen["method"] == "GET" and seen["path"] == f"{PREFIX}/products/ai_voice"
    assert out["price"] == 199 and out["checkout_url"].endswith("hl_buy=ai_voice")
    c.close()


def test_get_product_unknown_raises_404():
    c = HLClient(base_url=BASE, transport=httpx.MockTransport(_h164))
    try:
        c.get_product("nope")
    except HLApiError as e:
        assert e.status == 404
    else:
        raise AssertionError("expected HLApiError")
    c.close()


def test_start_checkout_posts_body_and_accepts_202():
    c = HLClient(base_url=BASE, transport=httpx.MockTransport(_h164))
    out = c.start_checkout("ai_voice", "owner@example.test", agent="mcp")
    assert seen["method"] == "POST" and seen["path"] == f"{PREFIX}/checkout"
    assert json.loads(seen["body"]) == {"product": "ai_voice", "email": "owner@example.test", "agent": "mcp"}
    assert out["status"] == "link_emailed_if_account_exists" and out["charged"] is False
    c.close()


def test_start_checkout_rate_limited_raises_429():
    c = HLClient(base_url=BASE, transport=httpx.MockTransport(_h164))
    try:
        c.start_checkout("ai_voice", "limited@example.test")
    except HLApiError as e:
        assert e.status == 429 and e.payload["error"] == "rate_limited"
    else:
        raise AssertionError("expected HLApiError")
    c.close()


def test_server_no_longer_says_no_agent_side():
    t = _server_text().lower()
    assert "no agent-side" not in t
    assert "start_checkout" in t and "get_product" in t
    assert "cannot pay" in t


if __name__ == "__main__":
    _run_all()
