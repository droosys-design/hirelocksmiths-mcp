"""
1.6.5: one stdout line per FAILED write call (request_quote, book_job, start_checkout). No network.

Run:  python -m pytest -q tests/test_write_log.py   (from the mcp-server folder)
   or python tests/test_write_log.py
"""

import io
import json
import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402
from hl_client import HLClient  # noqa: E402

PREFIX = "/wp-json/hl/v1/agent"
NAME, PHONE, EMAIL = "Pat Example", "479-555-0187", "pat@example.org"


def _wp(request: httpx.Request) -> httpx.Response:
    """Answers like hl-directory create_lead() and hl-agent-layer checkout."""
    body = json.loads(request.content.decode() or "{}")
    p = request.url.path
    if p in (f"{PREFIX}/quote", f"{PREFIX}/book"):
        if body.get("locksmith_id") == "lr-8842":
            return httpx.Response(404, json={"ok": False, "error": "unknown_locksmith", "message": "No listed locksmith with id lr-8842 for Pat Example"})
        if body.get("locksmith_id") == "l3165" and body.get("phone") == "":
            return httpx.Response(400, json={"ok": False, "error": "contact_required", "message": "A real phone or email is required"})
        return httpx.Response(200, json={"ok": True, "reference": "HL-1"})
    if p == f"{PREFIX}/checkout":
        return httpx.Response(429, json={"ok": False, "error": "rate_limited", "retry_after_seconds": 60})
    return httpx.Response(404, json={"error": "no_route"})


def _boom(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused")


def _all404(request: httpx.Request) -> httpx.Response:
    return httpx.Response(404, json={"ok": False, "error": "unknown_locksmith"})


def _run(fn, req_info=None, transport=_wp, **kw):
    """Call a tool function with a mocked site; return (result, [log records])."""
    buf = io.StringIO()
    old_client, old_stream = server._client, server._log_stream
    server._client = HLClient(base_url="https://example.test", transport=httpx.MockTransport(transport))
    server._log_stream = buf
    token = server._REQUEST_INFO.set(req_info)
    try:
        out = fn(**kw)
    finally:
        server._REQUEST_INFO.reset(token)
        server._client, server._log_stream = old_client, old_stream
    lines = [l for l in buf.getvalue().splitlines() if l.strip()]
    assert all(l.startswith("hl-mcp-wp ") for l in lines), lines
    return out, [json.loads(l[len("hl-mcp-wp "):]) for l in lines], buf.getvalue()


def _no_personal(raw: str):
    for s in (NAME, PHONE, EMAIL, "4795550187", "Pat", "example.org"):
        assert s not in raw, s


def test_failed_quote_logs_one_line_with_wp_code_and_probe():
    server._RECENT_INIT.clear()
    out, recs, raw = _run(server.request_quote, {"ua": "python-httpx/0.28.1", "client": None, "client_version": None},
                          locksmith_id="lr-8842", name=NAME, phone=PHONE, email=EMAIL, zip="72701")
    assert out["ok"] is False and out["status"] == 404
    assert len(recs) == 1
    r = recs[0]
    for k in ("tool", "locksmith_id", "wp_status", "wp_error", "client_name", "client_version", "probe"):
        assert k in r, k
    assert r["tool"] == "request_quote" and r["locksmith_id"] == "lr-8842"
    assert r["wp_status"] == 404 and r["wp_error"] == "unknown_locksmith"
    assert r["probe"] is True  # python-httpx UA
    assert r["v"] == "1.6.6"
    _no_personal(raw)  # the WP message names the customer; only the code is logged


def test_failed_book_names_client_from_recent_initialize_same_ua():
    server._RECENT_INIT.clear()
    server._remember_init("python-httpx/0.28.1", "mcp", "0.1.0")  # the earlier initialize request
    out, recs, raw = _run(server.book_job, {"ua": "python-httpx/0.28.1", "client": None, "client_version": None},
                          locksmith_id="l3165", name=NAME, phone="", email="")
    assert out["status"] == 400 and len(recs) == 1
    r = recs[0]
    assert r["tool"] == "book_job" and r["wp_status"] == 400 and r["wp_error"] == "contact_required"
    assert (r["client_name"], r["client_version"]) == ("mcp", "0.1.0")
    assert r["client_source"] == "recent_initialize_same_ua" and r["probe"] is True
    _no_personal(raw)


def test_real_assistant_failure_is_not_probe():
    server._RECENT_INIT.clear()
    server._remember_init("openai-mcp/1.0.0", "openai-mcp", "1.0.0")
    _, recs, _ = _run(server.request_quote, {"ua": "openai-mcp/1.0.0", "client": None, "client_version": None},
                      locksmith_id="lr-8842", name=NAME, phone=PHONE)
    assert recs[0]["client_name"] == "openai-mcp" and recs[0]["probe"] is False


def test_directory_probe_name_is_probe():
    _, recs, _ = _run(server.request_quote, {"ua": "Mozilla/5.0", "client": "glimind-scanner", "client_version": "2.0"},
                      locksmith_id="lr-8842", name=NAME, phone=PHONE)
    assert recs[0]["probe"] is True and recs[0]["client_source"] == "request"


def test_failed_start_checkout_logs_product_never_email():
    _, recs, raw = _run(server.start_checkout, {"ua": "Claude-User", "client": None, "client_version": None},
                        product="ai_voice", email=EMAIL)
    r = recs[0]
    assert r["tool"] == "start_checkout" and r["locksmith_id"] is None and r["product"] == "ai_voice"
    assert r["wp_status"] == 429 and r["wp_error"] == "rate_limited" and r["probe"] is False
    _no_personal(raw)


def test_network_failure_is_logged_without_status():
    _, recs, _ = _run(server.request_quote, None, transport=_boom, locksmith_id="l3165", name=NAME, phone=PHONE)
    assert recs[0]["wp_status"] is None and recs[0]["wp_error"] == "request_failed:ConnectError"
    assert recs[0]["client_name"] is None and recs[0]["probe"] is False


def test_success_prints_nothing():
    out, recs, raw = _run(server.request_quote, {"ua": "openai-mcp/1.0.0"}, locksmith_id="l3165", name=NAME, phone=PHONE)
    assert out["ok"] is True and recs == [] and raw == ""


def test_contact_data_in_locksmith_id_is_withheld():
    for bad in ("4795550187", "479-555-0187", "pat@example.org", "Pat Example"):
        _, recs, raw = _run(server.request_quote, None, transport=_all404, locksmith_id=bad, name=NAME, phone=PHONE)
        assert recs[0]["locksmith_id"] == "withheld", bad
        _no_personal(raw)


def test_read_tool_failure_prints_no_write_line():
    buf = io.StringIO()
    old_client, old_stream = server._client, server._log_stream
    server._client = HLClient(base_url="https://example.test", transport=httpx.MockTransport(lambda r: httpx.Response(404, json={"error": "not_found"})))
    server._log_stream = buf
    try:
        out = server.get_locksmith(locksmith_id="missing")
    finally:
        server._client, server._log_stream = old_client, old_stream
    assert out["ok"] is False and buf.getvalue() == ""


def test_is_probe_rules():
    assert server.is_probe("mcp", "0.1.0", "")
    assert server.is_probe(None, None, "python-httpx/0.27")
    assert server.is_probe("patchbay-audit", "1", "")
    assert not server.is_probe("claude-ai", "0.1.0", "Claude-User")
    assert not server.is_probe("openai-mcp", "1.0.0", "openai-mcp/1.0.0")
    assert not server.is_probe(None, None, None)


if __name__ == "__main__":
    n = 0
    for k, v in list(globals().items()):
        if k.startswith("test_") and callable(v):
            v()
            n += 1
            print("PASS", k)
    print(f"{n} passed")
