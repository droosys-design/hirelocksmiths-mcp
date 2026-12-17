"""
1.6.5 end-to-end test: starts server.py in streamable-http mode as a subprocess and talks to it
with the official mcp Python SDK client.

    python tests/test_server_http.py            # full run (one live read call to HL_API_BASE)
    HL_SKIP_LIVE=1 python tests/test_server_http.py   # skip the live read tool call

Checks: initialize (serverInfo 1.6.5) and tools/list on /mcp (9 tools) and /consumer/mcp (6 tools,
no list_membership_products); write tools destructiveHint true, read tools false; no trust words in
any text an agent reads; one read tool call (get_eta 85004); the challenge route with and without
OPENAI_APPS_CHALLENGE; one hl-mcp-req log line per request with clientInfo and tool name and no
customer data. 1.6.5: failed write calls against a LOCAL fake WordPress (127.0.0.1, answers 404
unknown_locksmith / 400 contact_required / 429 rate_limited) each print one hl-mcp-wp line with
tool, locksmith_id, wp_status, wp_error, client_name, client_version and probe, and no customer
data. Makes no write call to the live site (no lead is ever created).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BANNED = re.compile(r"\b(vetted|verified|licensed|best|official)\b", re.I)
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" — {detail}" if detail else ""), flush=True)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start(env_extra: dict) -> tuple[subprocess.Popen, int, str]:
    port = free_port()
    env = dict(os.environ, MCP_TRANSPORT="streamable-http", MCP_HOST="127.0.0.1", MCP_PORT=str(port), PYTHONUNBUFFERED="1")
    env.pop("PORT", None)
    env.pop("OPENAI_APPS_CHALLENGE", None)
    env.update(env_extra)
    log_path = os.path.join(os.environ.get("HL_TEST_TMP", "/tmp"), f"hl-mcp-{port}.log")
    log = open(log_path, "w")
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py")], env=env, stdout=log, stderr=subprocess.STDOUT, cwd=HERE)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return proc, port, log_path


def http_get(url: str) -> tuple[int, str, str]:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.headers.get("content-type", ""), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("content-type", ""), e.read().decode()


def tool_dump(t) -> dict:
    a = t.annotations
    return {
        "name": t.name,
        "title": a.title if a else None,
        "readOnlyHint": a.readOnlyHint if a else None,
        "destructiveHint": a.destructiveHint if a else None,
        "idempotentHint": a.idempotentHint if a else None,
        "openWorldHint": a.openWorldHint if a else None,
        "params": list((t.inputSchema or {}).get("properties", {}).keys()),
        "required": (t.inputSchema or {}).get("required", []),
        "description": t.description,
    }


async def session_checks(base: str, path: str, expect_tools: int, out: dict, live_call: bool) -> None:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async with streamablehttp_client(base + path, headers={"User-Agent": "hl-test-client/1.0"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            init = await s.initialize()
            si = init.serverInfo
            check(f"{path} initialize serverInfo", si.name == "hirelocksmiths" and si.version == "1.6.6", f"{si.name} {si.version}, protocol {init.protocolVersion}")
            instr = init.instructions or ""
            check(f"{path} instructions have no trust words", not BANNED.search(instr.replace("phone_verified", "")), "")
            tl = await s.list_tools()
            tools = [tool_dump(t) for t in tl.tools]
            names = [t["name"] for t in tools]
            check(f"{path} tools/list count", len(tools) == expect_tools, ", ".join(names))
            for t in tools:
                write = t["name"] in ("request_quote", "book_job", "start_checkout")
                ok = (t["readOnlyHint"] is (not write)) and (t["destructiveHint"] is write) and t["openWorldHint"] is True
                check(f"{path} {t['name']} hints", ok, f"ro={t['readOnlyHint']} destr={t['destructiveHint']} open={t['openWorldHint']}")
                text = (t["title"] or "") + " " + (t["description"] or "")
                bad = BANNED.findall(text.replace("phone_verified", ""))
                check(f"{path} {t['name']} text has no trust words", not bad, ",".join(bad))
            out[path] = {"serverInfo": {"name": si.name, "version": si.version}, "protocol": init.protocolVersion, "instructions": instr, "tools": tools}
            if path == "/consumer/mcp":
                check("/consumer/mcp has no list_membership_products", "list_membership_products" not in names)
                check("/consumer/mcp has no product or checkout tools", "get_product" not in names and "start_checkout" not in names)
            else:
                check("/mcp has get_product and start_checkout (1.6.4)", "get_product" in names and "start_checkout" in names)
            if live_call:
                res = await s.call_tool("get_eta", {"location": "85004"})
                txt = "".join(getattr(c, "text", "") for c in res.content)
                data = res.structuredContent or (json.loads(txt) if txt.strip().startswith("{") else {})
                if isinstance(data, dict) and "result" in data and isinstance(data["result"], dict):
                    data = data["result"]
                ok = (not res.isError) and isinstance(data, dict) and data.get("eta_minutes", "missing") is None
                check(f"{path} tools/call get_eta 85004 (live read)", ok, txt[:300])
                out[path]["get_eta_85004"] = txt[:2000]


async def run_server_a(out: dict, live: bool) -> str:
    proc, port, log_path = start({})
    base = f"http://127.0.0.1:{port}"
    try:
        await session_checks(base, "/mcp", 9, out, live)
        await session_checks(base, "/consumer/mcp", 6, out, live)
        code, ctype, body = http_get(base + "/.well-known/openai-apps-challenge")
        check("challenge route without OPENAI_APPS_CHALLENGE -> 404", code == 404, f"{code} {ctype} {body!r}")
        out["challenge_unset"] = [code, ctype, body]
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    return log_path


async def run_server_b(out: dict) -> str:
    token = "test-token-abc123"
    proc, port, log_path = start({"OPENAI_APPS_CHALLENGE": token})
    try:
        code, ctype, body = http_get(f"http://127.0.0.1:{port}/.well-known/openai-apps-challenge")
        check("challenge route with OPENAI_APPS_CHALLENGE -> 200 text/plain token", code == 200 and ctype.startswith("text/plain") and body == token, f"{code} {ctype} {body!r}")
        out["challenge_set"] = [code, ctype, body]
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    return log_path


def log_checks(log_a: str, out: dict) -> None:
    lines = [l.strip() for l in open(log_a) if l.startswith("hl-mcp-req ")]
    recs = [json.loads(l[len("hl-mcp-req "):]) for l in lines]
    out["log_lines"] = lines
    inits = [r for r in recs if r.get("rpc") == "initialize"]
    check("log: one line per request, initialize lines carry clientInfo", len(inits) >= 2 and all(r.get("client") == "mcp" and r.get("client_version") for r in inits), f"{len(lines)} lines, {len(inits)} initialize")
    check("log: User-Agent recorded", all(r.get("ua") for r in recs), "")
    check("log: tools/call line carries tool name", any(r.get("rpc") == "tools/call" and r.get("tool") for r in recs) or os.environ.get("HL_SKIP_LIVE"), "")
    check("log: challenge request logged with status", any(r.get("path") == "/.well-known/openai-apps-challenge" and r.get("status") == 404 for r in recs), "")
    raw = open(log_a).read()
    check("log: no uvicorn access line (no IP addresses)", '"GET /' not in raw and "127.0.0.1:" not in "\n".join(lines), "")


# --- 1.6.5: local fake WordPress for the failed-write log check (never the live site) ---------

FAKE_NAME, FAKE_PHONE, FAKE_EMAIL = "Pat Example", "479-555-0187", "pat@example.org"


def start_fake_wp():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("content-length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.path.endswith("/agent/checkout"):
                code, out = 429, {"ok": False, "error": "rate_limited", "retry_after_seconds": 60}
            elif body.get("locksmith_id") == "lr-8842":
                code, out = 404, {"ok": False, "error": "unknown_locksmith", "message": "no listing for " + body.get("name", "")}
            else:
                code, out = 400, {"ok": False, "error": "contact_required", "message": "real phone needed, got " + body.get("phone", "")}
            data = json.dumps(out).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = HTTPServer(("127.0.0.1", free_port()), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


async def run_server_c(out: dict) -> str:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    from mcp.types import Implementation

    wp = start_fake_wp()
    proc, port, log_path = start({"HL_API_BASE": f"http://127.0.0.1:{wp.server_address[1]}"})
    base = f"http://127.0.0.1:{port}"
    try:
        # 1) the scripted-tester shape: bare SDK clientInfo ("mcp" 0.1.0), made-up id, then a real id with no phone
        async with streamablehttp_client(base + "/mcp", headers={"User-Agent": "hl-test-client/1.0"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                await s.call_tool("request_quote", {"locksmith_id": "lr-8842", "name": FAKE_NAME, "phone": FAKE_PHONE, "email": FAKE_EMAIL})
                await s.call_tool("start_checkout", {"product": "ai_voice", "email": FAKE_EMAIL})
        async with streamablehttp_client(base + "/consumer/mcp", headers={"User-Agent": "hl-test-client/1.0"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                await s.call_tool("book_job", {"locksmith_id": "l3165", "name": FAKE_NAME, "phone": "", "preferred_time": "today"})
        # 2) a named assistant client: must not be tagged probe
        async with streamablehttp_client(base + "/mcp", headers={"User-Agent": "openai-mcp/1.0.0"}) as (r, w, _):
            async with ClientSession(r, w, client_info=Implementation(name="openai-mcp", version="1.0.0")) as s:
                await s.initialize()
                await s.call_tool("request_quote", {"locksmith_id": "lr-8842", "name": FAKE_NAME, "phone": FAKE_PHONE})
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        wp.shutdown()
    return log_path


def write_log_checks(log_c: str, out: dict) -> None:
    raw = open(log_c).read()
    lines = [l.strip() for l in raw.splitlines() if l.startswith("hl-mcp-wp ")]
    recs = [json.loads(l[len("hl-mcp-wp "):]) for l in lines]
    out["write_log_lines"] = lines
    for l in lines:
        print("   " + l)
    check("wp-log: one line per failed write call (4 calls)", len(recs) == 4, f"{len(recs)} lines")
    keys = ("tool", "locksmith_id", "wp_status", "wp_error", "client_name", "client_version", "probe")
    check("wp-log: every line has the 7 fields", all(all(k in r for k in keys) for r in recs), "")
    by = [(r.get("tool"), r.get("locksmith_id"), r.get("wp_status"), r.get("wp_error")) for r in recs]
    check("wp-log: request_quote lr-8842 -> 404 unknown_locksmith", ("request_quote", "lr-8842", 404, "unknown_locksmith") in by, str(by))
    check("wp-log: book_job l3165 -> 400 contact_required (/consumer/mcp)", ("book_job", "l3165", 400, "contact_required") in by, "")
    check("wp-log: start_checkout -> 429 rate_limited, no locksmith_id", ("start_checkout", None, 429, "rate_limited") in by, "")
    sdk = [r for r in recs[:3]]
    check("wp-log: bare SDK client named mcp 0.1.0 and probe=true", all(r.get("client_name") == "mcp" and r.get("client_version") == "0.1.0" and r.get("probe") is True for r in sdk), "")
    named = recs[3] if len(recs) == 4 else {}
    check("wp-log: openai-mcp client named and probe=false", named.get("client_name") == "openai-mcp" and named.get("probe") is False, "")
    leaked = [x for x in (FAKE_NAME, FAKE_PHONE, FAKE_EMAIL, "4795550187", "example.org") if x in "\n".join(lines)]
    check("wp-log: no customer name, phone or email (nor the site's message)", not leaked and "no listing for" not in raw and "real phone needed" not in raw, ",".join(leaked))
    req = [json.loads(l[len("hl-mcp-req "):]) for l in raw.splitlines() if l.startswith("hl-mcp-req ")]
    check("req-log: still one line per HTTP request alongside", len(req) >= 8 and all(r.get("v") == "1.6.6" for r in req), f"{len(req)} lines")


async def main() -> int:
    live = not os.environ.get("HL_SKIP_LIVE")
    out: dict = {}
    log_a = await run_server_a(out, live)
    await run_server_b(out)
    log_checks(log_a, out)
    log_c = await run_server_c(out)
    write_log_checks(log_c, out)
    dump = os.environ.get("HL_TEST_DUMP")
    if dump:
        with open(dump, "w") as f:
            json.dump(out, f, indent=2)
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
