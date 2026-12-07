"""Per-circuit daytime demand profile from room temp, supply, and pumps.

Capacity from ``thermal`` is house UA times tau. It is printed as a label
and is not a sort key.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .resolve import ResolvedNode
from .timeutil import parse_clock


@dataclass(frozen=True)
class DayRise:
    """First daytime upward step on one circuit.

    Attributes:
        minutes: Clock minutes of the rise.
        temp_c: Setpoint after the rise.
        step_k: Rise size above the previous setpoint.
    """

    minutes: int
    temp_c: float
    step_k: float


@dataclass(frozen=True)
class ProfileRow:
    """One circuit row for the profile table.

    Attributes:
        entity: Schedule key.
        sensor_id: Room temperature entity used for the deficit.
        tau_h: Cool-down time constant, when fitted.
        c_kwh_per_k: House UA times tau. Not a circuit store.
        area_m2: Label from house.areas_m2.
        t_room_c: Mean room temp in the pre-start hour.
        t_set_c: Day target after the first daytime rise.
        deficit_k: t_set minus t_room.
        step_k: Setpoint step of that rise.
        supply_pre_c: Mean supply setpoint in the pre-start hour.
        supply_post_c: Mean supply setpoint in the hour after the rise.
        pump_pre: Mean pump modulation before the rise.
        pump_post: Mean pump modulation after the rise.
        supply_add_k: room_influence times deficit.
    """

    entity: str
    sensor_id: str
    tau_h: Optional[float] = None
    c_kwh_per_k: Optional[float] = None
    area_m2: Optional[float] = None
    t_room_c: Optional[float] = None
    t_set_c: Optional[float] = None
    deficit_k: Optional[float] = None
    step_k: Optional[float] = None
    supply_pre_c: Optional[float] = None
    supply_post_c: Optional[float] = None
    pump_pre: Optional[float] = None
    pump_post: Optional[float] = None
    supply_add_k: Optional[float] = None


def supply_add_k(
    room_influence: Optional[float], deficit_k: Optional[float]
) -> Optional[float]:
    """Extra supply degrees from room influence times the room deficit.

    Args:
        room_influence: Panel room-influence factor, or None.
        deficit_k: Day target minus measured room temp, or None.
    Returns:
        Product, or None when either input is missing.
    """
    if room_influence is None or deficit_k is None:
        return None
    return float(room_influence) * float(deficit_k)


def recovery_kwh(
    c_kwh_per_k: Optional[float], deficit_k: Optional[float]
) -> Optional[float]:
    """House-UA capacity times deficit. Not a circuit rank.

    Args:
        c_kwh_per_k: House UA times tau, or None.
        deficit_k: Room deficit, or None.
    Returns:
        Product, or None when either input is missing.
    """
    if c_kwh_per_k is None or deficit_k is None:
        return None
    return float(c_kwh_per_k) * float(deficit_k)


def display_order(rows: Sequence[ProfileRow]) -> List[str]:
    """Keep yaml order. Do not sort by recovery energy.

    Args:
        rows: Profile rows in caller order.
    Returns:
        Entity ids in that same order.
    """
    return [row.entity for row in rows]


def first_day_rise(
    nodes: Sequence[ResolvedNode],
    *,
    after_minutes: int,
    min_rise_c: float,
) -> Optional[DayRise]:
    """First upward step at or after a clock.

    Args:
        nodes: Resolved day nodes.
        after_minutes: Earliest minute that counts.
        min_rise_c: Minimum step that counts as a start.
    Returns:
        Rise, or None when the day has no such step.
    """
    prev: Optional[float] = None
    for node in nodes:
        if node.temp is None:
            continue
        temp = float(node.temp)
        if (
            prev is not None
            and node.minutes >= after_minutes
            and temp > prev + float(min_rise_c) - 1e-9
        ):
            return DayRise(minutes=int(node.minutes), temp_c=temp, step_k=temp - prev)
        prev = temp
    return None


def pre_window(rise_minutes: int, span_minutes: int) -> Tuple[int, int]:
    """Clock span ending at a rise, clamped to the same day.

    Args:
        rise_minutes: Rise clock.
        span_minutes: Length of the lookback.
    Returns:
        Start and end minutes. End is exclusive.
    """
    start = max(0, int(rise_minutes) - int(span_minutes))
    return start, int(rise_minutes)


def post_window(rise_minutes: int, span_minutes: int) -> Tuple[int, int]:
    """Clock span starting at a rise, clamped to the same day.

    Args:
        rise_minutes: Rise clock.
        span_minutes: Length after the rise.
    Returns:
        Start and end minutes. End is exclusive and at most 24:00.
    """
    end = min(24 * 60, int(rise_minutes) + int(span_minutes))
    return int(rise_minutes), end


def weekday_dates(start: date, end: date) -> List[date]:
    """Weekdays from start through end inclusive.

    Args:
        start: First date.
        end: Last date.
    Returns:
        Monday–Friday dates.
    """
    out: List[date] = []
    day = start
    while day <= end:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def mean_in_clock_window(
    samples: Sequence[Tuple[datetime, float]],
    days: Sequence[date],
    start_minutes: int,
    end_minutes: int,
    tz: Any,
) -> Optional[float]:
    """Mean of values whose local time falls in a same-day clock span.

    Args:
        samples: Aware timestamps and values.
        days: Calendar days to include.
        start_minutes: Window start.
        end_minutes: Window end, exclusive.
        tz: Local timezone.
    Returns:
        Mean, or None when no sample falls inside.
    """
    if end_minutes <= start_minutes:
        return None
    wanted = set(days)
    values: List[float] = []
    for when, value in samples:
        local = when.astimezone(tz)
        if local.date() not in wanted:
            continue
        minutes = local.hour * 60 + local.minute
        if start_minutes <= minutes < end_minutes:
            values.append(float(value))
    if not values:
        return None
    return sum(values) / len(values)


def mean_hour_values(
    by_hour: Dict[datetime, float],
    days: Sequence[date],
    start_minutes: int,
    end_minutes: int,
) -> Optional[float]:
    """Mean of hourly statistic buckets inside a clock span.

    Args:
        by_hour: Local hour start to value.
        days: Calendar days to include.
        start_minutes: Window start.
        end_minutes: Window end, exclusive.
    Returns:
        Mean, or None when no hour falls inside.
    """
    if end_minutes <= start_minutes:
        return None
    wanted = set(days)
    values: List[float] = []
    for hour, value in by_hour.items():
        if hour.date() not in wanted:
            continue
        minutes = hour.hour * 60 + hour.minute
        if start_minutes <= minutes < end_minutes:
            values.append(float(value))
    if not values:
        return None
    return sum(values) / len(values)


def clock_on(day: date, minutes: int, tz: Any) -> datetime:
    """Local datetime for a clock on a date.

    Args:
        day: Calendar date.
        minutes: Minutes since midnight. 1440 is the next midnight.
        tz: Local timezone.
    Returns:
        Aware datetime.
    """
    if minutes >= 24 * 60:
        return datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=tz)
    return datetime.combine(
        day, time(minutes // 60, minutes % 60), tzinfo=tz
    )


def format_profile_table(rows: Sequence[ProfileRow]) -> str:
    """ASCII profile table. Row order is the caller order.

    Args:
        rows: Profile rows.
    Returns:
        Table text. Capacity column is labeled as house UA times tau.
    """
    header = (
        f"{'entity':<16} {'sensor':<62} {'tau':>6} {'C_ua*tau':>8} {'m2':>6} "
        f"{'Troom':>6} {'Tset':>6} {'def':>6} {'step':>6} "
        f"{'sup-':>6} {'sup+':>6} {'pmp-':>6} {'pmp+':>6} {'dSup':>6}"
    )
    lines = [
        "C_ua*tau is house UA x tau, not a circuit store and not a rank.",
        header,
        "-" * len(header),
    ]

    def num(value: Optional[float], width: int, digits: int = 1) -> str:
        if value is None:
            return f"{'—':>{width}}"
        return f"{value:{width}.{digits}f}"

    for row in rows:
        lines.append(
            " ".join(
                [
                    f"{row.entity:<16}",
                    f"{row.sensor_id:<62}",
                    num(row.tau_h, 6, 0),
                    num(row.c_kwh_per_k, 8, 1),
                    num(row.area_m2, 6, 0),
                    num(row.t_room_c, 6),
                    num(row.t_set_c, 6),
                    num(row.deficit_k, 6),
                    num(row.step_k, 6),
                    num(row.supply_pre_c, 6),
                    num(row.supply_post_c, 6),
                    num(row.pump_pre, 6, 0),
                    num(row.pump_post, 6, 0),
                    num(row.supply_add_k, 6),
                ]
            )
        )
    return "\n".join(lines)


def profile_block(collect: Dict[str, Any]) -> Dict[str, Any]:
    """collect.hc_profile mapping, or empty.

    Args:
        collect: Collect block.
    Returns:
        Profile settings.
    """
    raw = collect.get("hc_profile") or {}
    return dict(raw) if isinstance(raw, dict) else {}


def sensor_map(collect: Dict[str, Any], entity: str) -> Dict[str, str]:
    """Supply, pump, and optional room entity ids for one circuit.

    Args:
        collect: Collect block.
        entity: Schedule key.
    Returns:
        Present keys among supply, pump, room.
    """
    sensors = profile_block(collect).get("sensors") or {}
    spec = sensors.get(entity) if isinstance(sensors, dict) else None
    if not isinstance(spec, dict):
        return {}
    out: Dict[str, str] = {}
    for key in ("supply", "pump", "room"):
        if spec.get(key):
            out[key] = str(spec[key])
    return out


def day_rise_after_minutes(collect: Dict[str, Any]) -> int:
    """Clock after which a rise counts as the daytime start.

    Args:
        collect: Collect block.
    Returns:
        Minutes since midnight. Default 06:00.
    """
    raw = profile_block(collect).get("day_rise_after") or "06:00"
    return parse_clock(str(raw))


def span_minutes(collect: Dict[str, Any], key: str, default: int) -> int:
    """Lookback or lookahead minutes from hc_profile.

    Args:
        collect: Collect block.
        key: pre_minutes or post_minutes.
        default: Used when the key is absent.
    Returns:
        Positive minute count.
    """
    raw = profile_block(collect).get(key)
    if raw is None:
        return default
    return max(1, int(raw))
