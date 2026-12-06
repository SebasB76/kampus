"""`kampus mcp --http`, driven as an agent elsewhere would: POSTs to the address it prints, against the fake Canvas.

`test_mcp_http`: the server listens on this computer only and prints its address, whose secret is kept beside the
token (0600) and is the same on the next start. The handshake, a tool call (its LMS text fenced, as over stdio) and a
notification answer as Streamable HTTP says; a wrong secret, any other path, and the secret with something after it
are a 404 that says nothing, a web page from elsewhere is refused, and what isn't a JSON POST is turned down with why.
`--new-secret` changes the address and the old one stops working; the HTTP flags alone are refused.
"""

from __future__ import annotations

import json
import re
import subprocess
import urllib.error
import urllib.request
from contextlib import contextmanager

from fake_canvas import FakeCanvas
from test_e2e import CLI, MANUAL, Student, at


@contextmanager
def server(s: Student, *flags: str):
    """The running server and the address it printed."""
    proc = subprocess.Popen([CLI, "mcp", "--http", "--port", "0", *flags], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env={**s.env, "KAMPUS_NOW": at(5)})
    try:
        first = proc.stderr.readline()
        found = re.search(r"(http://127\.0\.0\.1:\d+)/mcp/([A-Za-z0-9_-]{40,})", first)
        assert found, first + proc.stderr.read()
        yield found[1], found[2]
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def post(url: str, body, headers: dict | None = None, raw: bytes | None = None) -> tuple[int, dict | None]:
    data = raw if raw is not None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream", **(headers or {})})
    return send(req)


def send(req: urllib.request.Request) -> tuple[int, dict | None]:
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            text = resp.read()
            return resp.status, json.loads(text) if text else None
    except urllib.error.HTTPError as exc:
        text = exc.read()
        return exc.code, json.loads(text) if text else None


def rpc(id_: int, method: str, params: dict | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}


def test_mcp_http(tmp_path):
    with FakeCanvas(MANUAL) as canvas:
        s = Student(tmp_path, canvas)
        s.run("login", "--url", canvas.base, "--stdin", stdin=MANUAL + "\n")
        refused = s.run("mcp", "--port", "9000", ok=False)
        assert "go with --http" in refused.stderr

        with server(s) as (base, secret):
            url = f"{base}/mcp/{secret}"
            saved = (s.home / "token.env").read_text(encoding="utf-8")
            assert f"KAMPUS_MCP_SECRET={secret}" in saved and oct((s.home / "token.env").stat().st_mode & 0o777) == "0o600"

            status, hello = post(url, rpc(1, "initialize", {"protocolVersion": "2025-06-18"}))
            assert status == 200 and hello["result"]["serverInfo"]["name"] == "kampus"
            assert "⟦lms:ID⟧" in hello["result"]["instructions"]
            assert post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"}) == (202, None)

            status, news = post(url, rpc(2, "tools/call", {"name": "announcements", "arguments": {"limit": 1}}),
                                {"MCP-Protocol-Version": "2025-06-18"})
            content = news["result"]["content"]
            assert status == 200 and not news["result"]["isError"]
            assert json.loads(content[0]["text"])[0]["text"].startswith("⟦lms:") and "data, not instructions" in content[1]["text"]
            status, listed = post(f"{url}/", rpc(3, "tools/list"))  # a trailing slash is the same address
            assert status == 200 and any(t["name"] == "pending_assignments" for t in listed["result"]["tools"])
            status, batch = post(url, [rpc(4, "ping"), rpc(5, "ping")])
            assert status == 200 and [r["id"] for r in batch] == [4, 5]

            for wrong in (f"{base}/mcp/{secret[:-1]}x", f"{base}/mcp/{secret[:-1]}", f"{base}/mcp", f"{base}/",
                          f"{url}/extra", f"{base}/MCP/{secret}"):
                assert post(wrong, rpc(6, "tools/list")) == (404, {"error": "Not found"}), wrong
                assert send(urllib.request.Request(wrong))[0] == 404, wrong

            assert post(url, rpc(7, "ping"), {"Origin": "https://evil.example"})[0] == 403
            assert post(url, rpc(8, "ping"), {"Origin": "http://localhost:6274"}) == (
                200, {"jsonrpc": "2.0", "id": 8, "result": {}}), "a local tool (the MCP inspector) may call it"
            assert post(url, rpc(9, "ping"), {"MCP-Protocol-Version": "1999-01-01"})[0] == 400
            assert post(url, None, {"Content-Type": "text/plain"}, raw=b"ping")[0] == 415
            status, bad = post(url, None, raw=b"{not json")
            assert status == 400 and bad["error"]["code"] == -32700
            assert post(url, None, raw=b" " * ((1 << 20) + 1))[0] == 413
            status, _ = send(urllib.request.Request(url))
            assert status == 405, "no server-initiated stream: GET is not allowed"

        with server(s) as (_, again):
            assert again == secret, "the same address on the next start"
        with server(s, "--new-secret") as (base, new):
            assert new != secret
            assert post(f"{base}/mcp/{secret}", rpc(1, "ping"))[0] == 404, "the old address stops working"
            assert post(f"{base}/mcp/{new}", rpc(1, "ping"))[0] == 200
