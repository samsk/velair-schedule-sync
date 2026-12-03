"""Local stdio MCP server."""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, Optional, BinaryIO

from lib.agent_tools import SERVER_INSTRUCTIONS, call_tool, tool_defs

PROTOCOL = "2024-11-05"
SERVER_INFO = {"name": "velair-schedule-sync", "version": "1.0.0"}


def _read_message(stdin: BinaryIO) -> Optional[tuple[Dict[str, Any], bool]]:
    """Read one JSON message and identify its framing.

    Args:
        stdin: Binary input stream.
    Returns:
        Parsed object and legacy framing flag, or None on EOF.
    """
    line = stdin.readline()
    if not line:
        return None
    if not line.lower().startswith(b"content-length:"):
        return json.loads(line.decode("utf-8")), False

    length = int(line.split(b":", 1)[1])
    while True:
        line = stdin.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
    if length <= 0:
        return None
    body = stdin.read(length)
    if not body or len(body) < length:
        return None
    return json.loads(body.decode("utf-8")), True


def _write_message(stdout: BinaryIO, payload: Dict[str, Any], legacy: bool) -> None:
    """Write JSON using the client's framing.

    Args:
        stdout: Binary output stream.
        payload: JSON-serializable object.
        legacy: Use Content-Length framing.
    """
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if legacy:
        stdout.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
    else:
        stdout.write(raw + b"\n")
    stdout.flush()


def _handle(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Handle one JSON-RPC request or notification.

    Args:
        msg: Incoming message.
    Returns:
        Response object, or None for notifications.
    """
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
                "instructions": SERVER_INSTRUCTIONS,
            },
        }

    if method == "notifications/initialized":
        return None

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"tools": tool_defs()},
        }

    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        try:
            text = call_tool(name, arguments if isinstance(arguments, dict) else {})
            is_error = text.startswith("error:")
        except Exception as exc:  # noqa: BLE001 - surface to client
            text = f"error: {exc}"
            is_error = True
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if msg_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve(
    stdin: Optional[BinaryIO] = None,
    stdout: Optional[BinaryIO] = None,
) -> int:
    """Run the stdio MCP loop until EOF.

    Args:
        stdin: Binary input (default sys.stdin.buffer).
        stdout: Binary output (default sys.stdout.buffer).
    Returns:
        Exit code.
    """
    inn = stdin or sys.stdin.buffer
    out = stdout or sys.stdout.buffer
    print("velair mcp: ready (stdio)", file=sys.stderr, flush=True)
    while True:
        incoming = _read_message(inn)
        if incoming is None:
            break
        msg, legacy = incoming
        reply = _handle(msg)
        if reply is not None:
            _write_message(out, reply, legacy)
    return 0
