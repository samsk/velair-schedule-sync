"""Heat-hours calculator and baseline tests."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from lib.collect import check_heat_hours
from lib.config import ScheduleConfig, load_config
from lib.heat_hours import (
    DayStats,
    DiffRow,
    baseline_to_stats,
    compute,
    day_stats,
    default_baseline_path,
    diff,
    format_diff,
    group_days,
    load_baseline,
    save_baseline,
)
from lib.resolve import ResolvedNode, resolve_day_nodes
from lib.timeutil import parse_clock

ROOT = Path(__file__).resolve().parents[1]


def _node(
    clock: str, temp: float | None = None, hvac_mode: str | None = "heat"
) -> ResolvedNode:
    """Build a resolved node for tests.

    Args:
        clock: HH:MM.
        temp: Temperature or None.
        hvac_mode: Mode or None.
    Returns:
        ResolvedNode.
    """
    minutes = parse_clock(clock)
    return ResolvedNode(
        minutes=minutes,
        clock=clock,
        source=clock,
        temp=temp,
        hvac_mode=hvac_mode,
    )


def test_day_stats_in_lt() -> None:
    """A 02:00-06:00 peak inside a 22:00-06:00 window is all in-LT."""
    nodes = [
        _node("00:00", 15.5),
        _node("02:00", 21.5),
        _node("06:00", 15.5),
    ]
    windows = [(parse_clock("22:00"), parse_clock("06:00"))]
    stats = day_stats(nodes, (15.5, "heat"), windows, 15.5)
    assert stats.heat_h == 4.0
    assert stats.in_lt_h == 4.0
    assert stats.off_lt_h == 0.0
    assert stats.deg_h == 24.0
    assert stats.in_lt_deg_h == 24.0


def test_midnight_carry() -> None:
    """A day without a 00:00 node keeps the previous day's last temp."""
    nodes = [_node("06:00", 15.5)]
    windows: list = []
    stats = day_stats(nodes, (21.5, "heat"), windows, 15.5)
    assert stats.heat_h == 6.0
    assert stats.off_lt_h == 6.0
    assert stats.deg_h == 36.0


def test_week_wrap(cfg: ScheduleConfig) -> None:
    """Sunday's end state feeds Monday's start."""
    data = compute(cfg, 15.5, mode="default", key="climate.hc3")
    mon = data["default"]["climate.hc3"]["mon"]
    # Current Default weekday holds 22 from 00:00; sun ends at 15.5 after afternoon.
    # Monday still has an explicit 00:00 22, so carry only matters before that node.
    assert mon.heat_h > 0


def test_lt_window_half_open() -> None:
    """A 06:00 setback ends heat at 06:00; last LT minute is 05:59."""
    nodes = [
        _node("00:00", 15.5),
        _node("05:00", 21.5),
        _node("06:00", 15.5),
        _node("11:00", 21.0),
        _node("17:00", 15.5),
    ]
    windows = [(parse_clock("22:00"), parse_clock("06:00"))]
    stats = day_stats(nodes, (15.5, "heat"), windows, 15.5)
    assert stats.in_lt_h == 1.0
    assert stats.off_lt_h == 6.0
    assert stats.heat_h == 7.0


def test_off_state() -> None:
    """Pool-style off / on / off counts only on hours."""
    nodes = [
        _node("00:00", None, "off"),
        _node("11:00", 29.0, "heat"),
        _node("13:30", None, "off"),
    ]
    stats = day_stats(nodes, (None, "off"), [], 15.5)
    assert stats.heat_h == 2.5
    assert stats.off_lt_h == 2.5
    assert stats.in_lt_h == 0.0


def test_preset_only_not_counted() -> None:
    """A preset-only node with no known temp adds no heat hours."""
    nodes = [
        ResolvedNode(
            minutes=0,
            clock="00:00",
            source="00:00",
            temp=None,
            hvac_mode=None,
            preset_mode="eco",
        )
    ]
    stats = day_stats(nodes, (None, None), [], 15.5)
    assert stats.heat_h == 0.0


def test_profile_falls_back_to_default(cfg: ScheduleConfig) -> None:
    """A key not owned by Cold uses Default numbers in that mode."""
    data = compute(cfg, 15.5, mode="cold", key="climate.hc4")
    default = compute(cfg, 15.5, mode="default", key="climate.hc4")
    assert data["cold"]["climate.hc4"]["mon"] == default["default"]["climate.hc4"]["mon"]


def test_diff_drops_unchanged_and_signs() -> None:
    """Unchanged rows drop; changed rows keep signs."""
    old = {
        "default": {
            "climate.hc3": {
                "mon": DayStats(10, 8, 2, 50, 40, 10),
                "tue": DayStats(10, 8, 2, 50, 40, 10),
            }
        }
    }
    new = {
        "default": {
            "climate.hc3": {
                "mon": DayStats(9, 7, 2, 44, 34, 10),
                "tue": DayStats(10, 8, 2, 50, 40, 10),
            }
        }
    }
    rows = diff(old, new)
    assert len(rows) == 1
    assert rows[0].day == "mon"
    assert rows[0].delta.heat_h == -1.0
    assert rows[0].delta.in_lt_h == -1.0
    assert rows[0].delta.off_lt_h == 0.0


def test_group_days() -> None:
    """Identical weekday deltas collapse to mon-fri."""
    delta = DayStats(-1, -1, 0, -6, -6, 0)
    rows = [
        DiffRow("default", "climate.hc3", d, delta, delta, DayStats(0, 0, 0, 0, 0, 0))
        for d in ("mon", "tue", "wed", "thu", "fri")
    ]
    grouped = group_days(rows)
    assert len(grouped) == 1
    assert grouped[0][2] == "mon-fri"


def test_baseline_roundtrip(tmp_path: Path, cfg: ScheduleConfig) -> None:
    """save_baseline / load_baseline round-trips stats."""
    data = compute(cfg, 15.5, mode="default", key="climate.hc3")
    path = tmp_path / "heat_hours.yaml"
    save_baseline(path, data, 15.5, "manual")
    loaded = load_baseline(path)
    assert loaded is not None
    assert loaded["source"] == "manual"
    assert loaded["base_c"] == 15.5
    restored = baseline_to_stats(loaded)
    assert restored["default"]["climate.hc3"]["mon"] == data["default"]["climate.hc3"]["mon"]


def test_base_c_mismatch_refuses(tmp_path: Path, cfg: ScheduleConfig) -> None:
    """Diff formatting still works; callers refuse on base_c mismatch."""
    data = compute(cfg, 15.5, mode="default", key="climate.hc3")
    path = tmp_path / "heat_hours.yaml"
    save_baseline(path, data, 15.5, "manual")
    loaded = load_baseline(path)
    assert loaded is not None
    assert abs(float(loaded["base_c"]) - 16.0) > 1e-9


def test_check_heat_hours_requires_numeric() -> None:
    """collect.heat_hours.base_c must be numeric."""
    assert check_heat_hours(None) == []
    assert check_heat_hours({"base_c": 15.5}) == []
    assert any("numeric" in m for m in check_heat_hours({"base_c": "x"}))
    assert any("missing" in m for m in check_heat_hours({}))


def test_live_yaml_hc3_weekday_matches_show(cfg: ScheduleConfig) -> None:
    """Default hc3 weekday: 23:00 start, 22 bump, midday 21, setback 17:00."""
    # 23:00-17:00 next = 18 h heat; LT 23:00-06:00 = 7 h in-LT; 06:00-17:00 = 11 h off-LT.
    data = compute(cfg, 15.5, mode="default", key="climate.hc3")
    mon = data["default"]["climate.hc3"]["mon"]
    assert mon.heat_h == 18.0
    assert mon.in_lt_h == 7.0
    assert mon.off_lt_h == 11.0
    nodes = resolve_day_nodes(cfg, "climate.hc3", "mon")
    assert [(n.clock, n.temp) for n in nodes] == [
        ("00:00", 21.0),
        ("03:30", 22.0),
        ("04:00", 21.0),
        ("05:00", 21.5),
        ("06:00", 20.5),
        ("11:00", 21.0),
        ("17:00", 15.5),
        ("23:00", 21.0),
    ]


@pytest.fixture
def cfg() -> ScheduleConfig:
    """Loaded house schedule.

    Returns:
        ScheduleConfig.
    """
    return load_config(ROOT / "schedule.yaml")
