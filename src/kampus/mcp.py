"""A minimal MCP server, dependency-free, over stdio (newline-delimited JSON-RPC 2.0) or Streamable HTTP.

It speaks the handshake plus the tools and prompts capabilities: initialize, ping, tools/list, tools/call,
prompts/list, prompts/get. Anything else is "method not found". A prompt is a ready-made request the client offers its
user (Claude Code shows each as a slash command): its text tells the agent which tools to call and what to make.

Over HTTP (`serve_http`) the server is stateless: every POST carries one JSON-RPC message (or a batch) and gets its
answer as plain JSON, with no session id and no event stream (GET answers 405, as the transport allows). The address
carries a secret, `/mcp/<secret>`, compared in constant time; any other path, a wrong secret included, is a 404 that
says nothing. A request from a web page whose Origin isn't this computer is refused (403), so a site the student
visits can't reach it through their browser, and nothing about a request is logged, so the secret never lands in a
log. Requests are served one at a time: the tools share one SQLite connection.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import sys
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger(__name__)

SUPPORTED_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
MAX_BODY = 1 << 20  # one JSON-RPC message from an agent is a few kilobytes
DRAIN_LIMIT = 8 * MAX_BODY  # read past a too-large request up to here before answering; beyond, just close


class ToolError(Exception):
    """A tool failure the model should read (bad arguments, not found, not allowed)."""


@dataclass
class Tool:
    name: str
    description: str
    handler: Callable[[dict], Any]
    properties: dict = field(default_factory=dict)
    required: list[str] = field(default_factory=list)
    read_only: bool = True

    def schema(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": {"type": "object", "properties": self.properties, "required": self.required,
                            "additionalProperties": False},
            "annotations": {"readOnlyHint": self.read_only, "destructiveHint": False, "openWorldHint": False},
        }


@dataclass
class Prompt:
    name: str
    description: str
    render: Callable[[dict], str]
    arguments: list[dict] = field(default_factory=list)  # {"name", "description", "required"}

    def schema(self) -> dict:
        return {"name": self.name, "description": self.description, "arguments": self.arguments}


class Server:
    def __init__(self, name: str, version: str, tools: list[Tool], instructions: str = "",
                 before_call: Callable[[], None] | None = None, prompts: list[Prompt] | None = None,
                 shield: Callable[[Any], tuple[Any, str | None]] | None = None):
        self.name = name
        self.version = version
        self.tools = {t.name: t for t in tools}
        self.prompts = {p.name: p for p in prompts or []}
        self.shield = shield  # (result) -> (result with untrusted text fenced, a notice to add, or None)
        self.instructions = instructions
        self.before_call = before_call

    # -- one request ----------------------------------------------------------------------

    def handle(self, message: dict) -> dict | None:
        method = message.get("method")
        msg_id = message.get("id")
        if msg_id is None:  # a notification (initialized, cancelled, ...): no answer
            return None
        try:
            result = self._dispatch(method, message.get("params") or {})
        except _RpcError as exc:
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": exc.code, "message": str(exc)}}
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def _dispatch(self, method: str | None, params: dict) -> dict:
        if method == "initialize":
            asked = params.get("protocolVersion")
            return {
                "protocolVersion": asked if asked in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[-1],
                "capabilities": {"tools": {"listChanged": False},
                                 **({"prompts": {"listChanged": False}} if self.prompts else {})},
                "serverInfo": {"name": self.name, "version": self.version},
                **({"instructions": self.instructions} if self.instructions else {}),
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [t.schema() for t in self.tools.values()]}
        if method == "tools/call":
            return self.call(str(params.get("name")), params.get("arguments") or {})
        if method == "prompts/list" and self.prompts:
            return {"prompts": [p.schema() for p in self.prompts.values()]}
        if method == "prompts/get" and self.prompts:
            return self.prompt(str(params.get("name")), params.get("arguments") or {})
        raise _RpcError(-32601, f"Method not found: {method}")

    def call(self, name: str, arguments: dict) -> dict:
        tool = self.tools.get(name)
        if tool is None:
            return _text(f"No tool named \"{name}\". Available: {', '.join(self.tools)}.", error=True)
        unknown = set(arguments) - set(tool.properties)
        if unknown:
            return _text(f"Unknown arguments for {name}: {', '.join(sorted(unknown))}.", error=True)
        missing = [k for k in tool.required if arguments.get(k) in (None, "")]
        if missing:
            return _text(f"Missing arguments for {name}: {', '.join(missing)}.", error=True)
        try:
            if self.before_call is not None:
                self.before_call()
            result = tool.handler(arguments)
        except ToolError as exc:
            return _text(str(exc), error=True)
        except Exception as exc:  # never kill the server over one bad call
            log.error("herramienta %s: %s\n%s", name, exc, traceback.format_exc())
            return _text(f"Internal error in {name}: {type(exc).__name__}: {exc}", error=True)
        if isinstance(result, str):
            return _text(result)
        note = None
        if self.shield is not None:
            result, note = self.shield(result)
        reply = _text(json.dumps(result, ensure_ascii=False, indent=1))
        if note:
            reply["content"].append({"type": "text", "text": note})
        return reply

    def prompt(self, name: str, arguments: dict) -> dict:
        prompt = self.prompts.get(name)
        if prompt is None:
            raise _RpcError(-32602, f"No prompt named \"{name}\". Available: {', '.join(self.prompts)}.")
        known = {a["name"] for a in prompt.arguments}
        unknown = set(arguments) - known
        missing = [a["name"] for a in prompt.arguments if a.get("required") and not arguments.get(a["name"])]
        if unknown or missing:
            raise _RpcError(-32602, f"{name}: " + "; ".join(
                ([f"unknown arguments {', '.join(sorted(unknown))}"] if unknown else [])
                + ([f"missing {', '.join(missing)}"] if missing else [])))
        return {"description": prompt.description,
                "messages": [{"role": "user", "content": {"type": "text", "text": prompt.render(arguments)}}]}

    def reply(self, message: Any) -> dict | list | None:
        """The answer to one JSON-RPC message or batch; None for notifications and responses."""
        if isinstance(message, list):  # batches are not part of current MCP; answer each anyway
            return [r for r in (self.handle(m) for m in message if isinstance(m, dict)) if r] or None
        return self.handle(message) if isinstance(message, dict) else None

    # -- the stdio loop -------------------------------------------------------------------

    def serve(self, stdin=None, stdout=None) -> int:
        stdin = stdin or sys.stdin
        stdout = stdout or sys.stdout
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                reply = self.reply(json.loads(line))
            except json.JSONDecodeError:
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            if reply is not None:
                stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
                stdout.flush()
        return 0


    # -- Streamable HTTP ------------------------------------------------------------------

    def http_server(self, host: str, port: int, secret: str) -> HTTPServer:
        """An HTTP server answering MCP at /mcp/<secret>; `serve_forever()` runs it."""
        handler = type("Handler", (_HttpHandler,), {"mcp": self, "path_wanted": f"/mcp/{secret}".encode()})
        return HTTPServer((host, port), handler)


class _HttpHandler(BaseHTTPRequestHandler):
    mcp: Server
    path_wanted: bytes
    server_version = "kampus"
    sys_version = ""
    protocol_version = "HTTP/1.0"  # one request per connection: an idle client never holds the single server
    timeout = 30  # nor one that stops sending halfway

    def log_message(self, format, *args):  # noqa: A002 - the path carries the secret: log nothing
        pass

    def _ours(self) -> bool:
        path = urlsplit(self.path).path.rstrip("/").encode()
        return hmac.compare_digest(path, self.path_wanted)

    def _send(self, status: int, body: Any = None, headers: dict | None = None) -> None:
        data = b"" if body is None else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        if body is not None:
            self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _refuse(self) -> bool:
        """Answer a request that isn't for us, or comes from a web page elsewhere; True if it was refused."""
        if not self._ours():
            self._send(404, {"error": "Not found"})
            return True
        origin = self.headers.get("Origin")
        if origin and not _local_origin(origin):
            self._send(403, {"error": "Requests from web pages are not accepted"})
            return True
        version = self.headers.get("MCP-Protocol-Version")
        if version and version not in SUPPORTED_VERSIONS:
            self._send(400, {"error": f"Unsupported MCP-Protocol-Version {version}"})
            return True
        return False

    def do_POST(self):  # noqa: N802
        if self._refuse():
            return
        if "json" not in (self.headers.get("Content-Type") or ""):
            self._send(415, {"error": "Send JSON (Content-Type: application/json)"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send(411, {"error": "Content-Length required"})
            return
        if not 0 < length <= MAX_BODY:
            self._drain(length)
            self._send(413, {"error": "Request too large"})
            return
        try:
            message = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return
        reply = self.mcp.reply(message)
        if reply is None:  # only notifications or responses: accepted, nothing to say
            self._send(202)
        else:
            self._send(200, reply)

    def _drain(self, length: int) -> None:
        """Read what the client is still sending, up to a limit, so it gets the answer instead of a broken pipe."""
        left = min(max(length, 0), DRAIN_LIMIT)
        while left > 0:
            chunk = self.rfile.read(min(left, 1 << 16))
            if not chunk:
                break
            left -= len(chunk)

    def do_GET(self):  # noqa: N802 - no server-initiated stream: this server only answers
        if not self._refuse():
            self._send(405, {"error": "This server only answers POST"}, {"Allow": "POST"})

    do_DELETE = do_PUT = do_PATCH = do_GET  # no sessions to end, nothing else to do

    def do_OPTIONS(self):  # noqa: N802 - no CORS: browsers are not clients of this server
        if not self._refuse():
            self._send(405, {"error": "This server only answers POST"}, {"Allow": "POST"})


def _local_origin(origin: str) -> bool:
    host = urlsplit(origin).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_loopback(host: str) -> bool:
    return _local_origin(f"http://{host}") if ":" not in host else _local_origin(f"http://[{host}]")


class _RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _text(text: str, *, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": error}
