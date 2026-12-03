"""Verify paths in a frozen app."""

import sys
from pathlib import Path

import pytest

from lib.paths import app_dir, bundled_text


def test_frozen_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep bundled docs separate from house files."""
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "SETUP.md").write_text("Setup guide", encoding="utf-8")
    exe = tmp_path / "house" / "velair-schedule-sync.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "argv", ["unrelated"])
    assert app_dir() == exe.parent
    assert bundled_text("SETUP.md") == "Setup guide"
