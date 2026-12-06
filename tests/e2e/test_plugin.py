"""The Claude Code plugin (plugins/kampus, listed by .claude-plugin/marketplace.json), against the fake Canvas.

`test_plugin`: the marketplace lists the plugin where it is; the plugin's .mcp.json starts the server Claude Code
will start (`kampus mcp`), which answers the handshake; and every command (/week, /new, /grades, /absences, /study,
/review) has a description and takes its arguments, and names only tools that server offers, with arguments those
tools take, so a renamed tool or argument can't leave a command asking for something that isn't there.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from fake_canvas import FakeCanvas
from test_e2e import CLI, MANUAL, Student, at

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugins" / "kampus"
COMMANDS = {"week", "new", "grades", "absences", "study", "review"}
# fields of the tools' results that the commands point the agent at
RESULT_FIELDS = {"first_step", "warnings", "can_still_miss"}


def test_plugin(tmp_path):
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    entry, = market["plugins"]
    assert entry["name"] == "kampus" and (ROOT / entry["source"]).resolve() == PLUGIN
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "kampus" and manifest["license"] == "MIT"
    server = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["kampus"]
    assert (server["command"], server["args"]) == ("kampus", ["mcp"])

    with FakeCanvas(MANUAL) as canvas:
        s = Student(tmp_path, canvas)
        s.run("login", "--url", canvas.base, "--stdin", stdin=MANUAL + "\n")
        requests = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
        done = subprocess.run([CLI, *server["args"]], input="\n".join(map(json.dumps, requests)) + "\n",
                              capture_output=True, text=True, timeout=120, env={**s.env, "KAMPUS_NOW": at(1)})
        replies = {r["id"]: r for r in map(json.loads, done.stdout.splitlines())}
    assert replies[1]["result"]["serverInfo"]["name"] == "kampus"
    tools = {t["name"]: set(t["inputSchema"]["properties"]) for t in replies[2]["result"]["tools"]}
    arguments = set().union(*tools.values())

    files = {p.stem: p.read_text(encoding="utf-8") for p in (PLUGIN / "commands").glob("*.md")}
    assert set(files) == COMMANDS
    for name, text in files.items():
        front, body = re.fullmatch(r"---\n(.*?)\n---\n(.*)", text, re.S).groups()
        assert re.search(r"^description: \S", front, re.M) and "argument-hint:" in front, name
        assert "$ARGUMENTS" in body, f"/{name} ignores what the student types after it"
        named = set(re.findall(r"`([a-z_]+)(?::[^`]*)?`", body))  # `week`, `exam: true`
        unknown = named - set(tools) - arguments - RESULT_FIELDS
        assert not unknown, f"/{name} names what no tool has: {unknown}"
        assert named & set(tools), f"/{name} names no tool"
