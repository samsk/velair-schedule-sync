"""Offline hc-profile helpers."""

from __future__ import annotations

from datetime import date, datetime, timezone

from lib.hc_profile import (
    ProfileRow,
    display_order,
    first_day_rise,
    mean_in_clock_window,
    recovery_kwh,
    supply_add_k,
)
from lib.resolve import ResolvedNode


def _node(minutes: int, temp: float) -> ResolvedNode:
    """Build a resolved node for a rise test.

    Args:
        minutes: Clock minutes.
        temp: Setpoint.
    Returns:
        Node.
    """
    return ResolvedNode(
        minutes=minutes,
        clock=f"{minutes // 60:02d}:{minutes % 60:02d}",
        source="test",
        temp=temp,
    )


def test_supply_add_is_influence_times_deficit() -> None:
    """Supply add is room influence times the room deficit."""
    assert supply_add_k(3.0, 1.5) == 4.5
    assert supply_add_k(None, 1.0) is None
    assert supply_add_k(3.0, None) is None


def test_display_order_does_not_follow_recovery() -> None:
    """Yaml order stays even when C times deficit would rank the other way."""
    small_store = ProfileRow(
        entity="climate.hc4", sensor_id="climate.hc4", c_kwh_per_k=9.0, deficit_k=1.0
    )
    large_store = ProfileRow(
        entity="climate.hc2", sensor_id="climate.hc2", c_kwh_per_k=59.0, deficit_k=2.0
    )
    rows = [small_store, large_store]
    assert display_order(rows) == ["climate.hc4", "climate.hc2"]
    assert recovery_kwh(9.0, 1.0) == 9.0
    assert recovery_kwh(59.0, 2.0) == 118.0
    by_recovery = sorted(
        rows,
        key=lambda row: -(recovery_kwh(row.c_kwh_per_k, row.deficit_k) or 0.0),
    )
    assert [row.entity for row in by_recovery] == ["climate.hc2", "climate.hc4"]
    assert display_order(rows) != [row.entity for row in by_recovery]


def test_first_day_rise_skips_night() -> None:
    """A night step before 06:00 is not the daytime start."""
    nodes = [
        _node(2 * 60, 20.5),
        _node(11 * 60, 21.5),
    ]
    # Previous temp is missing at 02:00, so seed a midnight hold.
    nodes = [_node(0, 19.5), *nodes]
    rise = first_day_rise(nodes, after_minutes=6 * 60, min_rise_c=0.5)
    assert rise is not None
    assert rise.minutes == 11 * 60
    assert rise.temp_c == 21.5
    assert rise.step_k == 1.0


def test_mean_uses_only_the_clock_window() -> None:
    """Samples outside the pre-start hour are ignored."""
    tz = timezone.utc
    day = date(2026, 12, 1)
    samples = [
        (datetime(2026, 12, 1, 9, 30, tzinfo=tz), 10.0),
        (datetime(2026, 12, 1, 10, 30, tzinfo=tz), 20.0),
        (datetime(2026, 12, 1, 11, 30, tzinfo=tz), 30.0),
    ]
    assert mean_in_clock_window(samples, [day], 10 * 60, 11 * 60, tz) == 20.0
