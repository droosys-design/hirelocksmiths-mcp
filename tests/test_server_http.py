"""
1.6.4 end-to-end test: starts server.py in streamable-http mode as a subprocess and talks to it
with the official mcp Python SDK client.

    python tests/test_server_http.py            # full run (one live read call to HL_API_BASE)
    HL_SKIP_LIVE=1 python tests/test_server_http.py   # skip the live read tool call

Checks: initialize (serverInfo 1.6.4) and tools/list on /mcp (9 tools) and /consumer/mcp (6 tools,
no list_membership_products); write tools destructiveHint true, read tools false; no trust words in
any text an agent reads; one read tool call (get_eta 85004); the challenge route with and without
OPENAI_APPS_CHALLENGE; one hl-mcp-req log line per request with clientInfo and tool name and no
customer data. Makes no write call (no lead is ever created).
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
            check(f"{path} initialize serverInfo", si.name == "hirelocksmiths" and si.version == "1.6.4", f"{si.name} {si.version}, protocol {init.protocolVersion}")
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


async def main() -> int:
    live = not os.environ.get("HL_SKIP_LIVE")
    out: dict = {}
    log_a = await run_server_a(out, live)
    await run_server_b(out)
    log_checks(log_a, out)
    dump = os.environ.get("HL_TEST_DUMP")
    if dump:
        with open(dump, "w") as f:
            json.dump(out, f, indent=2)
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
