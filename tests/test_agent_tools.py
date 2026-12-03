"""Guards and helpers for MCP agent tools."""

from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from lib import agent_tools
from lib.paths import app_dir


def test_read_file_rejects_env_and_escape(tmp_path: Path, monkeypatch) -> None:
    """read_file blocks .env and path escape."""
    monkeypatch.setattr("sys.argv", ["velair", "mcp"])
    monkeypatch.chdir(tmp_path)
    # app_dir uses argv[0] parent; point argv at a fake script in tmp
    script = tmp_path / "velair-schedule-sync.py"
    script.write_text("# stub\n", encoding="utf-8")
    monkeypatch.setattr("sys.argv", [str(script), "mcp"])
    (tmp_path / ".env").write_text("HA_TOKEN=secret\n", encoding="utf-8")
    assert agent_tools.read_file(".env").startswith("error:")
    assert agent_tools.read_file("../schedule.yaml").startswith("error:")
    assert agent_tools.read_file("lib/ha.py").startswith("error:")


def test_edit_schedule_unique_and_validate(tmp_path: Path, monkeypatch, root: Path) -> None:
    """edit_schedule writes once and rejects non-unique old_text."""
    script = tmp_path / "velair-schedule-sync.py"
    script.write_text("# stub\n", encoding="utf-8")
    monkeypatch.setattr("sys.argv", [str(script)])
    shutil.copy(root / "tests/fixtures/house_mini.yaml", tmp_path / "schedule.yaml")
    # Ensure bundled docs resolve from source tree via paths._SOURCE_ROOT
    out = agent_tools.edit_schedule("blackbox fixture", "blackbox fixture edited")
    assert "schedule.yaml updated" in out
    raw = (tmp_path / "schedule.yaml").read_text(encoding="utf-8")
    assert "blackbox fixture edited" in raw
    bad = agent_tools.edit_schedule("climate.hc1", "x")
    assert bad.startswith("error:")
    assert "matches" in bad


def test_apply_tool_is_dry_run_only() -> None:
    """apply tool has no yes path in the dispatcher schema."""
    names = {t["name"] for t in agent_tools.tool_defs()}
    assert "apply" in names
    apply = next(t for t in agent_tools.tool_defs() if t["name"] == "apply")
    props = apply["inputSchema"].get("properties") or {}
    assert "yes" not in props


def test_vendored_yaml_loads_anchor(root: Path) -> None:
    """Vendored yaml loads alias/anchor like the house schedule."""
    text = """
version: 1
schedules:
  climate.pool:
    weekday: &id001
    - time: 00:00
      hvac_mode: 'off'
    weekend: *id001
"""
    data = yaml.safe_load(text)
    assert data["schedules"]["climate.pool"]["weekday"] is data["schedules"]["climate.pool"]["weekend"]
    assert yaml.__file__.startswith(str(root / "yaml"))
    assert getattr(yaml, "__with_libyaml__", None) is False


def test_no_websockets_import_in_ha(root: Path) -> None:
    """ha.py must not import the websockets package."""
    text = (root / "lib" / "ha.py").read_text(encoding="utf-8")
    assert "import websockets" not in text
    assert "websockets" not in text
