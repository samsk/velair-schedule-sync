"""Outdoor sensor expression and sun-bias tests."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from lib.climate_profiles import (
    OutdoorSensor,
    effective_outdoor_c,
    outdoor_expr,
    outdoor_schema_findings,
    outdoor_trigger_entity,
)
from lib.config import load_config
from lib.lint import validate
from lib.outdoor_bias import hourly_bias, suggest_sun_bias


def _auto(**extra: object) -> dict:
    """Minimal season_select block.

    Args:
        extra: Extra keys.
    Returns:
        Automation mapping.
    """
    base = {
        "type": "season_select",
        "id": "velair_season_select",
        "heating_season": "binary_sensor.heating_season",
        "outdoor": "sensor.outdoor_temperature",
    }
    base.update(extra)
    return base


def test_outdoor_expr_plain() -> None:
    """Unflagged primary matches today's states|float form."""
    assert outdoor_expr(_auto()) == (
        "states('sensor.outdoor_temperature') | float(999)"
    )
    assert outdoor_trigger_entity(_auto()) == "sensor.outdoor_temperature"


def test_outdoor_expr_sun_and_extras() -> None:
    """Sun bias and extras produce elevation test and min."""
    auto = _auto(
        sun_entity="sun.sun",
        outdoor_sensors={
            "sensor.outdoor_temperature": {
                "sun_exposed": True,
                "sun_bias_c": 3,
                "sun_min_elevation_deg": 5,
            },
            "sensor.north_wall_temperature": {"sun_exposed": False},
        },
    )
    expr = outdoor_expr(auto)
    assert "state_attr('sun.sun', 'elevation')" in expr
    assert "3.0" in expr
    assert "5.0" in expr
    assert "| min)" in expr
    assert "sensor.north_wall_temperature" in expr
    assert outdoor_trigger_entity(auto) == [
        "sensor.outdoor_temperature",
        "sensor.north_wall_temperature",
    ]


def test_effective_outdoor_c() -> None:
    """Sun up applies bias; unavailable ignored; min picks coldest."""
    sensors = [
        OutdoorSensor(
            entity="sensor.a",
            sun_exposed=True,
            sun_bias_c=3.0,
            sun_min_elevation_deg=5.0,
            is_primary=True,
        ),
        OutdoorSensor(entity="sensor.b", sun_exposed=False),
    ]
    assert effective_outdoor_c({"sensor.a": 0.0, "sensor.b": -1.0}, 10.0, sensors) == -3.0
    assert effective_outdoor_c({"sensor.a": 0.0, "sensor.b": -1.0}, 0.0, sensors) == -1.0
    assert effective_outdoor_c({"sensor.a": None, "sensor.b": -2.0}, 10.0, sensors) == -2.0
    assert effective_outdoor_c({"sensor.a": None, "sensor.b": None}, 10.0, sensors) is None


def test_outdoor_schema_errors(root: Path) -> None:
    """Schema rejects bad outdoor_sensors values."""
    assert outdoor_schema_findings(_auto()) == []
    bad = _auto(
        outdoor_sensors={
            "climate.hc1": {"sun_exposed": True},
        }
    )
    msgs = outdoor_schema_findings(bad)
    assert any("sensor." in m for m in msgs)
    assert any("sun_bias_c" in m for m in msgs)
    assert any("sun_entity required" in m for m in msgs)

    cfg = load_config(root / "schedule.yaml")
    findings = validate(cfg, strict=True)
    assert [f for f in findings if f.severity == "error"] == []


def test_hourly_bias_and_suggest() -> None:
    """Bias table and suggestion from synthetic hours."""
    weather = [
        (datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc), 0.0),
        (datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc), 0.0),
    ]
    rows = [
        {"start": int(datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc).timestamp() * 1000), "mean": 4.0},
        {"start": int(datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc).timestamp() * 1000), "mean": 3.0},
    ]
    bias = hourly_bias(weather, rows, tz=timezone.utc)
    assert 12 in bias and bias[12] < 0
    assert suggest_sun_bias(bias) >= 0
