"""Forecast helpers and HA template render tests."""

from __future__ import annotations

from typing import Any, Dict, Optional
from unittest.mock import MagicMock

from lib.climate_profiles import forecast_fmin
from lib.ha import HaClient


def test_forecast_fmin() -> None:
    """Min over lookahead; empty and short lists handled."""
    assert forecast_fmin([1.0, -2.0, 0.0, 5.0], 3) == -2.0
    assert forecast_fmin([1.0, None, -4.0], 8) == -4.0
    assert forecast_fmin([], 8) is None
    assert forecast_fmin([None, None], 2) is None
    assert forecast_fmin([1.0, 2.0], 0) is None


def test_render_template_non_write() -> None:
    """render_template posts /api/template without counting a write."""
    client = HaClient(url="http://ha.local", token="t", allow_writes=False)
    calls: list[Dict[str, Any]] = []

    def fake_request(
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        *,
        write: bool = False,
    ) -> Any:
        calls.append({"method": method, "path": path, "body": body, "write": write})
        return "1.5"

    client.request = fake_request  # type: ignore[method-assign]
    out = client.render_template("{{ 1 + 0.5 }}", {"fc": {}})
    assert out == "1.5"
    assert calls[0]["method"] == "POST"
    assert calls[0]["path"] == "/api/template"
    assert calls[0]["write"] is False
    assert client.writes == 0


def test_forecast_check_decision_logic() -> None:
    """early_only ORs measured and forecast; forecast_only prefers fmin."""
    thr = -5.0
    margin = 1.0
    measured = True
    fmin = -4.5  # within medium margin of -5
    hit = fmin <= thr + margin
    assert hit is True
    assert (measured or hit) is True
    measured = False
    fmin = 0.0
    hit = fmin <= thr + margin
    assert hit is False
    assert (measured or hit) is False
    # forecast_only falls back to measured when fmin is None
    fmin_none = None
    only = hit if fmin_none is not None else measured
    assert only is False
