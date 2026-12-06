"""Compute schedule heat-hours and degree-hours per mode and day."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml

from .config import ScheduleConfig
from .resolve import DAYS, ResolvedNode, resolve_day_nodes, schedule_keys
from .timeutil import WEEKDAY, WEEKEND

State = Tuple[Optional[float], Optional[str]]
STATS_FIELDS = (
    "heat_h",
    "in_lt_h",
    "off_lt_h",
    "deg_h",
    "in_lt_deg_h",
    "off_lt_deg_h",
)


@dataclass(frozen=True)
class DayStats:
    """Heat and degree-hour totals for one circuit day.

    Attributes:
        heat_h: Hours with setpoint above base.
        in_lt_h: Heat hours inside LT windows.
        off_lt_h: Heat hours outside LT windows.
        deg_h: Sum of (setpoint - base) * hours.
        in_lt_deg_h: Degree-hours inside LT.
        off_lt_deg_h: Degree-hours outside LT.
    """

    heat_h: float
    in_lt_h: float
    off_lt_h: float
    deg_h: float
    in_lt_deg_h: float
    off_lt_deg_h: float


@dataclass(frozen=True)
class DiffRow:
    """Signed heat-hour change for one mode/key/day.

    Attributes:
        mode: default or climate profile key.
        key: Schedule key.
        day: Day name.
        delta: Signed DayStats (new - old).
        new: New DayStats.
        old: Old DayStats.
    """

    mode: str
    key: str
    day: str
    delta: DayStats
    new: DayStats
    old: DayStats


def _lt_half_open(minute: int, windows: Sequence[Tuple[int, int]]) -> bool:
    """Whether minute is in any LT window [start, end).

    Args:
        minute: Minute of day.
        windows: (start, end) pairs; overnight when start > end.
    Returns:
        True if inside.
    """
    for start, end in windows:
        if start == end:
            if minute == start:
                return True
            continue
        if start < end:
            if start <= minute < end:
                return True
        elif minute >= start or minute < end:
            return True
    return False


def day_stats(
    nodes: Sequence[ResolvedNode],
    start_state: State,
    windows: Sequence[Tuple[int, int]],
    base_c: float,
) -> DayStats:
    """Compute heat-hours for one day from resolved nodes.

    Args:
        nodes: Sorted day nodes.
        start_state: (temp, mode) carried from previous day end.
        windows: LT windows for the day.
        base_c: Heat threshold (setpoint must be above).
    Returns:
        DayStats.
    """
    events = sorted(nodes, key=lambda n: n.minutes)
    temp, mode = start_state
    idx = 0
    heat_m = in_lt_m = off_lt_m = 0
    deg_m = in_lt_deg_m = off_lt_deg_m = 0.0
    for minute in range(1440):
        while idx < len(events) and events[idx].minutes == minute:
            n = events[idx]
            if n.hvac_mode is not None:
                mode = n.hvac_mode
            if mode == "off":
                temp = None
            elif n.temp is not None:
                temp = n.temp
            idx += 1
        if mode != "off" and temp is not None and temp > base_c:
            heat_m += 1
            delta = float(temp) - base_c
            deg_m += delta
            if _lt_half_open(minute, windows):
                in_lt_m += 1
                in_lt_deg_m += delta
            else:
                off_lt_m += 1
                off_lt_deg_m += delta
    return DayStats(
        heat_h=round(heat_m / 60.0, 3),
        in_lt_h=round(in_lt_m / 60.0, 3),
        off_lt_h=round(off_lt_m / 60.0, 3),
        deg_h=round(deg_m / 60.0, 3),
        in_lt_deg_h=round(in_lt_deg_m / 60.0, 3),
        off_lt_deg_h=round(off_lt_deg_m / 60.0, 3),
    )


def _end_state(nodes: Sequence[ResolvedNode], start: State) -> State:
    """State after the last node of a day.

    Args:
        nodes: Day nodes.
        start: State at 00:00.
    Returns:
        (temp, mode) at 24:00.
    """
    temp, mode = start
    for n in sorted(nodes, key=lambda x: x.minutes):
        if n.hvac_mode is not None:
            mode = n.hvac_mode
        if mode == "off":
            temp = None
        elif n.temp is not None:
            temp = n.temp
    return temp, mode


def _week_start_states(
    nodes_by_day: Dict[str, List[ResolvedNode]],
) -> Dict[str, State]:
    """Carry previous-day end state into each day's 00:00.

    Args:
        nodes_by_day: Day -> nodes.
    Returns:
        Day -> start state.
    """
    starts: Dict[str, State] = {d: (None, None) for d in DAYS}
    for _ in range(2):
        for i, day in enumerate(DAYS):
            prev = DAYS[i - 1]
            starts[day] = _end_state(nodes_by_day.get(prev) or [], starts[prev])
    return starts


def _stats_tuple(stats: DayStats) -> List[float]:
    """Serialize DayStats to a list.

    Args:
        stats: DayStats.
    Returns:
        Six floats.
    """
    return [
        stats.heat_h,
        stats.in_lt_h,
        stats.off_lt_h,
        stats.deg_h,
        stats.in_lt_deg_h,
        stats.off_lt_deg_h,
    ]


def _stats_from_list(values: Sequence[float]) -> DayStats:
    """Build DayStats from a six-float list.

    Args:
        values: Stored baseline values.
    Returns:
        DayStats.
    """
    return DayStats(
        heat_h=float(values[0]),
        in_lt_h=float(values[1]),
        off_lt_h=float(values[2]),
        deg_h=float(values[3]),
        in_lt_deg_h=float(values[4]),
        off_lt_deg_h=float(values[5]),
    )


def compute(
    cfg: ScheduleConfig,
    base_c: float,
    *,
    mode: Optional[str] = None,
    key: Optional[str] = None,
) -> Dict[str, Dict[str, Dict[str, DayStats]]]:
    """Compute heat-hours for Default and each climate profile.

    Args:
        cfg: Config.
        base_c: Heat threshold.
        mode: Optional single mode filter (default / profile key).
        key: Optional single schedule key filter.
    Returns:
        mode -> key -> day -> DayStats.
    """
    from .climate_profiles import (
        climate_profile_keys,
        parse_climate_profiles,
        resolve_climate_profile_day,
    )
    from .lint import _lt_windows

    modes: List[str] = ["default"]
    if cfg.climate_profiles:
        modes.extend(s.key for s in parse_climate_profiles(cfg))
    if mode is not None:
        if mode not in modes:
            raise ValueError(f"unknown mode {mode!r}")
        modes = [mode]

    keys = list(schedule_keys(cfg))
    if key is not None:
        if key not in keys:
            raise ValueError(f"unknown schedule key {key!r}")
        keys = [key]

    out: Dict[str, Dict[str, Dict[str, DayStats]]] = {}
    for mode_name in modes:
        out[mode_name] = {}
        owned: Optional[set] = None
        if mode_name != "default":
            owned = set(climate_profile_keys(cfg, mode_name))
        for sched_key in keys:
            nodes_by_day: Dict[str, List[ResolvedNode]] = {}
            for day in DAYS:
                if mode_name == "default":
                    nodes_by_day[day] = resolve_day_nodes(cfg, sched_key, day)
                elif owned is not None and sched_key in owned:
                    nodes_by_day[day] = resolve_climate_profile_day(
                        cfg, mode_name, sched_key, day
                    )
                else:
                    try:
                        nodes_by_day[day] = resolve_climate_profile_day(
                            cfg, mode_name, sched_key, day
                        )
                    except KeyError:
                        nodes_by_day[day] = resolve_day_nodes(cfg, sched_key, day)
            starts = _week_start_states(nodes_by_day)
            day_map: Dict[str, DayStats] = {}
            for day in DAYS:
                day_map[day] = day_stats(
                    nodes_by_day[day],
                    starts[day],
                    _lt_windows(cfg, day),
                    base_c,
                )
            out[mode_name][sched_key] = day_map
    return out


def save_baseline(
    path: Path,
    data: Dict[str, Dict[str, Dict[str, DayStats]]],
    base_c: float,
    source: str,
) -> None:
    """Write heat-hours baseline yaml.

    Args:
        path: Output path.
        data: compute() result.
        base_c: Threshold used.
        source: manual or apply.
    """
    modes: Dict[str, Any] = {}
    for mode_name, keys in data.items():
        modes[mode_name] = {
            key: {day: _stats_tuple(stats) for day, stats in days.items()}
            for key, days in keys.items()
        }
    payload = {
        "recorded": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": source,
        "base_c": base_c,
        "modes": modes,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(payload, sort_keys=False))


def load_baseline(path: Path) -> Optional[Dict[str, Any]]:
    """Load a heat-hours baseline file.

    Args:
        path: Baseline path.
    Returns:
        Parsed mapping or None if missing.
    """
    if not path.is_file():
        return None
    raw = yaml.safe_load(path.read_text())
    if not isinstance(raw, dict):
        raise ValueError(f"bad heat-hours baseline: {path}")
    return raw


def baseline_to_stats(
    baseline: Dict[str, Any],
) -> Dict[str, Dict[str, Dict[str, DayStats]]]:
    """Convert a loaded baseline to DayStats maps.

    Args:
        baseline: Loaded yaml.
    Returns:
        mode -> key -> day -> DayStats.
    """
    out: Dict[str, Dict[str, Dict[str, DayStats]]] = {}
    for mode_name, keys in (baseline.get("modes") or {}).items():
        out[str(mode_name)] = {}
        for key, days in (keys or {}).items():
            out[str(mode_name)][str(key)] = {
                str(day): _stats_from_list(vals) for day, vals in (days or {}).items()
            }
    return out


def _sub(new: DayStats, old: DayStats) -> DayStats:
    """Signed DayStats difference.

    Args:
        new: New stats.
        old: Old stats.
    Returns:
        new - old.
    """
    return DayStats(
        heat_h=round(new.heat_h - old.heat_h, 3),
        in_lt_h=round(new.in_lt_h - old.in_lt_h, 3),
        off_lt_h=round(new.off_lt_h - old.off_lt_h, 3),
        deg_h=round(new.deg_h - old.deg_h, 3),
        in_lt_deg_h=round(new.in_lt_deg_h - old.in_lt_deg_h, 3),
        off_lt_deg_h=round(new.off_lt_deg_h - old.off_lt_deg_h, 3),
    )


def _near_zero(stats: DayStats, eps: float = 0.005) -> bool:
    """Whether every field is near zero.

    Args:
        stats: Diff stats.
        eps: Absolute threshold.
    Returns:
        True if unchanged.
    """
    return all(abs(v) < eps for v in _stats_tuple(stats))


def diff(
    old: Dict[str, Dict[str, Dict[str, DayStats]]],
    new: Dict[str, Dict[str, Dict[str, DayStats]]],
) -> List[DiffRow]:
    """Diff two compute() results.

    Args:
        old: Baseline stats.
        new: Current stats.
    Returns:
        Changed rows only.
    """
    rows: List[DiffRow] = []
    modes = sorted(set(old) | set(new))
    for mode_name in modes:
        keys = sorted(set(old.get(mode_name) or {}) | set(new.get(mode_name) or {}))
        for key in keys:
            days = sorted(
                set((old.get(mode_name) or {}).get(key) or {})
                | set((new.get(mode_name) or {}).get(key) or {})
            )
            for day in days:
                old_s = ((old.get(mode_name) or {}).get(key) or {}).get(day)
                new_s = ((new.get(mode_name) or {}).get(key) or {}).get(day)
                if old_s is None:
                    old_s = DayStats(0, 0, 0, 0, 0, 0)
                if new_s is None:
                    new_s = DayStats(0, 0, 0, 0, 0, 0)
                delta = _sub(new_s, old_s)
                if _near_zero(delta):
                    continue
                rows.append(
                    DiffRow(
                        mode=mode_name,
                        key=key,
                        day=day,
                        delta=delta,
                        new=new_s,
                        old=old_s,
                    )
                )
    return rows


def group_days(rows: Sequence[DiffRow]) -> List[Tuple[str, str, str, DayStats]]:
    """Group identical day deltas into mon-fri / sat-sun labels.

    Args:
        rows: Diff rows for one mode (or mixed; grouped per mode+key).
    Returns:
        (mode, key, day_label, delta) list.
    """
    by_mk: Dict[Tuple[str, str], Dict[str, DayStats]] = {}
    for row in rows:
        by_mk.setdefault((row.mode, row.key), {})[row.day] = row.delta
    out: List[Tuple[str, str, str, DayStats]] = []
    for (mode_name, key), days in sorted(by_mk.items()):
        remaining = dict(days)

        def take(group: Sequence[str], label: str) -> None:
            if not group or any(d not in remaining for d in group):
                return
            first = remaining[group[0]]
            if all(
                _stats_tuple(remaining[d]) == _stats_tuple(first) for d in group[1:]
            ):
                out.append((mode_name, key, label, first))
                for d in group:
                    del remaining[d]

        take(WEEKDAY, "mon-fri")
        take(WEEKEND, "sat-sun")
        for day in DAYS:
            if day in remaining:
                out.append((mode_name, key, day, remaining.pop(day)))
    return out


def mode_week_total(
    data: Dict[str, Dict[str, DayStats]],
) -> DayStats:
    """Sum one mode across all keys and days.

    Args:
        data: key -> day -> DayStats.
    Returns:
        Week total.
    """
    acc = DayStats(0, 0, 0, 0, 0, 0)
    for days in data.values():
        for stats in days.values():
            acc = DayStats(
                heat_h=round(acc.heat_h + stats.heat_h, 3),
                in_lt_h=round(acc.in_lt_h + stats.in_lt_h, 3),
                off_lt_h=round(acc.off_lt_h + stats.off_lt_h, 3),
                deg_h=round(acc.deg_h + stats.deg_h, 3),
                in_lt_deg_h=round(acc.in_lt_deg_h + stats.in_lt_deg_h, 3),
                off_lt_deg_h=round(acc.off_lt_deg_h + stats.off_lt_deg_h, 3),
            )
    return acc


def _fmt_signed(value: float) -> str:
    """Format a signed float without trailing noise.

    Args:
        value: Number.
    Returns:
        Signed string.
    """
    text = f"{value:+.3f}".rstrip("0").rstrip(".")
    if text in ("+", "-", "+.", "-."):
        return "+0"
    return text


def _fmt_line(label: str, stats: DayStats) -> str:
    """One heat / deg-h summary line.

    Args:
        label: Leading label.
        stats: Stats to print.
    Returns:
        Formatted line.
    """
    return (
        f"{label}  heat {_fmt_signed(stats.heat_h)} h "
        f"(in-LT {_fmt_signed(stats.in_lt_h)}, off-LT {_fmt_signed(stats.off_lt_h)})  "
        f"deg-h {_fmt_signed(stats.deg_h)} "
        f"(in-LT {_fmt_signed(stats.in_lt_deg_h)}, "
        f"off-LT {_fmt_signed(stats.off_lt_deg_h)})"
    )


def format_table(
    data: Dict[str, Dict[str, Dict[str, DayStats]]], base_c: float
) -> str:
    """Format absolute heat-hours table.

    Args:
        data: compute() result.
        base_c: Threshold.
    Returns:
        Multi-line text.
    """
    lines = [f"heat-hours base_c={base_c}"]
    for mode_name, keys in data.items():
        lines.append(f"## {mode_name}")
        for key, days in keys.items():
            # group identical absolute days
            fake_rows = [
                DiffRow(
                    mode=mode_name,
                    key=key,
                    day=day,
                    delta=stats,
                    new=stats,
                    old=DayStats(0, 0, 0, 0, 0, 0),
                )
                for day, stats in days.items()
            ]
            for _, _, label, stats in group_days(fake_rows):
                lines.append(
                    f"{key} {label}  heat {stats.heat_h} h "
                    f"(in-LT {stats.in_lt_h}, off-LT {stats.off_lt_h})  "
                    f"deg-h {stats.deg_h} "
                    f"(in-LT {stats.in_lt_deg_h}, off-LT {stats.off_lt_deg_h})"
                )
        total = mode_week_total(keys)
        lines.append(
            f"total week  heat {total.heat_h} h "
            f"(in-LT {total.in_lt_h}, off-LT {total.off_lt_h})  "
            f"deg-h {total.deg_h} "
            f"(in-LT {total.in_lt_deg_h}, off-LT {total.off_lt_deg_h})"
        )
    return "\n".join(lines) + "\n"


def format_diff(
    rows: Sequence[DiffRow],
    *,
    recorded: str,
    source: str,
    new_data: Dict[str, Dict[str, Dict[str, DayStats]]],
    old_data: Dict[str, Dict[str, Dict[str, DayStats]]],
) -> str:
    """Format signed heat-hour diffs.

    Args:
        rows: Changed rows.
        recorded: Baseline timestamp.
        source: Baseline source.
        new_data: Current compute result.
        old_data: Baseline stats.
    Returns:
        Multi-line text.
    """
    lines = [f"heat-hours diff vs baseline {recorded} ({source})"]
    if not rows:
        lines.append("unchanged")
        return "\n".join(lines) + "\n"
    by_mode: Dict[str, List[DiffRow]] = {}
    for row in rows:
        by_mode.setdefault(row.mode, []).append(row)
    for mode_name, mode_rows in by_mode.items():
        lines.append(f"## {mode_name}")
        for m, key, label, delta in group_days(mode_rows):
            lines.append(_fmt_line(f"{key} {label}", delta))
        new_total = mode_week_total(new_data.get(mode_name) or {})
        old_total = mode_week_total(old_data.get(mode_name) or {})
        lines.append(_fmt_line("total week", _sub(new_total, old_total)))
    return "\n".join(lines) + "\n"


def default_baseline_path(root: Path) -> Path:
    """Default heat-hours baseline path under backups/.

    Args:
        root: House root.
    Returns:
        Path.
    """
    return root / "backups" / "heat_hours.yaml"
