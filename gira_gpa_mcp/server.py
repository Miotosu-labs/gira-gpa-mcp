"""MCP server over stdio (newline-delimited JSON-RPC 2.0). Standard library only."""
from __future__ import annotations

import inspect
import json
import sys
import traceback

from . import __version__, analysis, blocks  # noqa: F401  (both register their tools)
from .client import Gpa, GpaError
from .tools import TOOLS

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = (
    "Reads and edits Gira Project Assistant (GPA) projects on this Windows PC through GPA's Windows service. Unofficial. "
    "Call gpa_status first. If no project is open, use project_list and project_open; the GPA window is not needed. "
    "Changes are stored at once. Before writing to a logic page, ask the person to leave the Logic Editor. Use dry_run to preview a change. Ids of new records come from the tool "
    "result. logic_validate and project_check find mistakes; run logic_validate after changing a logic page. "
    "Downloading to the device (commissioning) is done by the person in the GPA window."
)


def _tool_list():
    out = []
    for name, t in TOOLS.items():
        out.append({"name": name, "description": t["description"], "inputSchema": t["schema"],
                    "annotations": {"readOnlyHint": not t["write"], "destructiveHint": name in ("record_delete", "function_delete", "logic_node_delete", "logic_disconnect"),
                                    "openWorldHint": False}})
    return out


def _call(name: str, args: dict):
    t = TOOLS.get(name)
    if not t:
        raise GpaError(f"unknown tool {name}")
    known = set(inspect.signature(t["fn"]).parameters) - {"g"}
    extra = set(args) - known
    if extra:
        raise GpaError(f"unknown argument(s) {sorted(extra)}; {name} takes {sorted(known)}")
    missing = [r for r in t["schema"]["required"] if r not in args]
    if missing:
        raise GpaError(f"missing argument(s) {missing}")
    return t["fn"](Gpa(), **args)


def handle(msg: dict):
    method, mid = msg.get("method"), msg.get("id")
    if method == "initialize":
        want = (msg.get("params") or {}).get("protocolVersion")
        return {"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {}},
                "serverInfo": {"name": "gira-gpa-mcp", "version": __version__}, "instructions": INSTRUCTIONS}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": _tool_list()}
    if method == "tools/call":
        p = msg.get("params") or {}
        try:
            result = _call(p.get("name"), p.get("arguments") or {})
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=1)}], "isError": False}
        except GpaError as e:
            return {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
        except Exception as e:                                   # a bug here must not kill the server
            print(traceback.format_exc(), file=sys.stderr)
            return {"content": [{"type": "text", "text": f"Internal error: {type(e).__name__}: {e}"}], "isError": True}
    if mid is None:
        return None                                              # notification
    raise LookupError(method)


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("--version", "-V"):
        print(__version__)
        return
    stdin = open(sys.stdin.fileno(), "r", encoding="utf-8", newline="\n", closefd=False)
    stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", newline="\n", closefd=False)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
            stdout.flush()
            continue
        if not isinstance(msg, dict):
            continue
        try:
            result = handle(msg)
            reply = None if msg.get("id") is None else {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        except LookupError:
            reply = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32601, "message": f"method not found: {msg.get('method')}"}}
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()


if __name__ == "__main__":
    main()
