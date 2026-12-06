"""Stdio MCP protocol against the zipapp and source helpers."""

from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from io import BytesIO
from pathlib import Path

from lib.agent_tools import tool_defs
from lib.mcp_stdio import _handle, serve
from scripts.pack import build


def test_newline_stdio() -> None:
    """Reply to standard MCP clients with one JSON object per line."""
    incoming = BytesIO(
        b'{"jsonrpc":"2.0","id":1,"method":"initialize"}\n'
        b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
        b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n'
    )
    outgoing = BytesIO()
    assert serve(incoming, outgoing) == 0
    hello, tools = map(json.loads, outgoing.getvalue().splitlines())
    assert hello["id"] == 1
    assert tools["id"] == 2
    assert tools["result"]["tools"] == tool_defs()


def _frame(obj: dict) -> str:
    """Encode one Content-Length MCP message.

    Args:
        obj: JSON object.
    Returns:
        Framed string.
    """
    raw = json.dumps(obj).encode("utf-8")
    return f"Content-Length: {len(raw)}\r\n\r\n{raw.decode('utf-8')}"


def _read_frames(data: bytes) -> list[dict]:
    """Parse Content-Length frames from stdout bytes.

    Args:
        data: Raw stdout.
    Returns:
        List of JSON objects.
    """
    out: list[dict] = []
    i = 0
    while i < len(data):
        if not data.startswith(b"Content-Length:", i):
            nl = data.find(b"\n", i)
            if nl < 0:
                break
            i = nl + 1
            continue
        line_end = data.find(b"\r\n", i)
        sep = b"\r\n\r\n"
        body_start = data.find(sep, i)
        if line_end < 0 or body_start < 0:
            line_end = data.find(b"\n", i)
            body_start = data.find(b"\n\n", i)
            sep = b"\n\n"
            if line_end < 0 or body_start < 0:
                break
        length = int(data[i + len(b"Content-Length:") : line_end].strip())
        body_start += len(sep)
        body = data[body_start : body_start + length]
        out.append(json.loads(body.decode("utf-8")))
        i = body_start + length
    return out


def test_handle_initialize_and_tools_list() -> None:
    """initialize and tools/list return the workflow set."""
    init = _handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {},
        }
    )
    assert init is not None
    assert init["result"]["protocolVersion"] == "2024-11-05"
    assert "instructions" in init["result"]

    listed = _handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert listed is not None
    names = {t["name"] for t in listed["result"]["tools"]}
    expected = {t["name"] for t in tool_defs()}
    assert names == expected
    assert {
        "read_file",
        "edit_schedule",
        "validate",
        "show",
        "compare",
        "test",
        "backup",
        "forecast_check",
        "collect",
        "thermal",
        "apply",
        "heat_hours",
    } <= names


def test_zipapp_layout_and_mcp_validate(tmp_path: Path, root: Path) -> None:
    """Packed zipapp is pure Python and answers validate over MCP."""
    out = tmp_path / "velair-schedule-sync.py"
    build(out)
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
    assert not any(n.endswith((".so", ".pyd", ".dll", "cyaml.py")) for n in names)
    assert "yaml/__init__.py" in names
    assert "websockets" not in " ".join(names)

    shutil_schedule = tmp_path / "schedule.yaml"
    shutil_schedule.write_text(
        (root / "tests/fixtures/house_mini.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    payload = (
        _frame(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"},
                },
            }
        )
        + _frame({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + _frame({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        + _frame(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "validate", "arguments": {"strict": True}},
            }
        )
    )
    proc = subprocess.run(
        [sys.executable, str(out), "mcp"],
        input=payload.encode("utf-8"),
        capture_output=True,
        cwd=str(tmp_path),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    frames = _read_frames(proc.stdout)
    assert len(frames) >= 3
    assert frames[0]["id"] == 1
    assert frames[1]["id"] == 2
    tools = {t["name"] for t in frames[1]["result"]["tools"]}
    assert "validate" in tools
    assert frames[2]["id"] == 3
    text = frames[2]["result"]["content"][0]["text"]
    assert "[exit" in text
    # stdout must be protocol only (no bare log lines)
    assert proc.stdout.lstrip().startswith(b"Content-Length:")
