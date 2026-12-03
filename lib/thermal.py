"""Read-only whole-house UA and cool-down tau fit."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .history import Sample


@dataclass(frozen=True)
class DailyPoint:
    """One calendar day for the UA fit.

    Attributes:
        day: Local calendar date.
        produced_kwh: Heat delivered that day.
        outdoor_c: Mean outdoor temperature.
        indoor_c: Mean indoor temperature.
        hours: Hours of outdoor coverage used.
        used_fallback_indoor: True when indoor_c came from reference.
    """

    day: date
    produced_kwh: float
    outdoor_c: float
    indoor_c: float
    hours: float
    used_fallback_indoor: bool

    @property
    def delta_t(self) -> float:
        """Indoor minus outdoor.

        Returns:
            Delta T in K.
        """
        return float(self.indoor_c) - float(self.outdoor_c)

    @property
    def power_w(self) -> float:
        """Mean delivered power over the day.

        Returns:
            Watts.
        """
        if self.hours <= 0:
            return 0.0
        return float(self.produced_kwh) * 1000.0 / float(self.hours)


@dataclass(frozen=True)
class UaFit:
    """UA fit result.

    Attributes:
        n_days: Days used.
        ua_zero_w_k: Least-squares through origin (W/K).
        ua_ratio_w_k: Sum(P)/sum(dT) baseline (W/K).
        ua_ols_w_k: OLS slope (W/K).
        q_gain_w: OLS intercept (W).
        r2: OLS coefficient of determination.
        outdoor_spread_k: Max outdoor minus min outdoor.
        fallback_days: Days that used reference indoor.
    """

    n_days: int
    ua_zero_w_k: float
    ua_ratio_w_k: float
    ua_ols_w_k: float
    q_gain_w: float
    r2: float
    outdoor_spread_k: float
    fallback_days: int


@dataclass(frozen=True)
class CoolSegment:
    """One cool-down run for tau.

    Attributes:
        entity: Climate entity id.
        start: Segment start.
        end: Segment end.
        t_start_c: Indoor at start.
        t_end_c: Indoor at end.
        t_out_c: Mean outdoor over the run.
    """

    entity: str
    start: datetime
    end: datetime
    t_start_c: float
    t_end_c: float
    t_out_c: float

    @property
    def duration_h(self) -> float:
        """Length in hours.

        Returns:
            Hours.
        """
        return max(0.0, (self.end - self.start).total_seconds() / 3600.0)


@dataclass(frozen=True)
class TauFit:
    """Per-room tau fit.

    Attributes:
        entity: Climate entity id.
        n_segments: Segments used.
        tau_h: Median time constant (h).
        tau_min_h: Minimum segment tau.
        tau_max_h: Maximum segment tau.
        c_kwh_per_k: Derived capacity using UA_0.
    """

    entity: str
    n_segments: int
    tau_h: float
    tau_min_h: float
    tau_max_h: float
    c_kwh_per_k: Optional[float] = None


def fit_ua(
    days: Sequence[DailyPoint],
    *,
    min_days: int = 5,
    min_delta_t: float = 5.0,
) -> Optional[UaFit]:
    """Fit whole-house UA from daily energy balance.

    Args:
        days: Daily points.
        min_days: Minimum usable days.
        min_delta_t: Drop days with smaller indoor-outdoor gap.
    Returns:
        UaFit or None when data is insufficient.
    """
    usable = [d for d in days if d.hours >= 20.0 and d.delta_t >= min_delta_t]
    if len(usable) < int(min_days):
        return None
    powers = [d.power_w for d in usable]
    deltas = [d.delta_t for d in usable]
    sum_p = sum(powers)
    sum_dt = sum(deltas)
    sum_dt2 = sum(x * x for x in deltas)
    sum_pdt = sum(p * dt for p, dt in zip(powers, deltas))
    if sum_dt <= 0 or sum_dt2 <= 0:
        return None
    ua_ratio = sum_p / sum_dt
    ua_zero = sum_pdt / sum_dt2
    n = float(len(usable))
    mean_p = sum_p / n
    mean_dt = sum_dt / n
    var_dt = sum((dt - mean_dt) ** 2 for dt in deltas)
    cov = sum((p - mean_p) * (dt - mean_dt) for p, dt in zip(powers, deltas))
    if var_dt <= 1e-9:
        ua_ols = ua_zero
        q_gain = 0.0
        r2 = 0.0
    else:
        ua_ols = cov / var_dt
        q_gain = mean_p - ua_ols * mean_dt
        ss_tot = sum((p - mean_p) ** 2 for p in powers)
        ss_res = sum(
            (p - (ua_ols * dt + q_gain)) ** 2 for p, dt in zip(powers, deltas)
        )
        r2 = 0.0 if ss_tot <= 1e-9 else max(0.0, 1.0 - ss_res / ss_tot)
    outdoors = [d.outdoor_c for d in usable]
    return UaFit(
        n_days=len(usable),
        ua_zero_w_k=float(ua_zero),
        ua_ratio_w_k=float(ua_ratio),
        ua_ols_w_k=float(ua_ols),
        q_gain_w=float(q_gain),
        r2=float(r2),
        outdoor_spread_k=float(max(outdoors) - min(outdoors)),
        fallback_days=sum(1 for d in usable if d.used_fallback_indoor),
    )


def tau_from_segment(
    *,
    duration_h: float,
    t_start_c: float,
    t_end_c: float,
    t_out_c: float,
    min_drop_k: float = 0.3,
    min_drive_k: float = 5.0,
) -> Optional[float]:
    """Estimate tau from one cool-down segment.

    Args:
        duration_h: Segment length.
        t_start_c: Indoor at start.
        t_end_c: Indoor at end.
        t_out_c: Mean outdoor.
        min_drop_k: Minimum indoor drop.
        min_drive_k: Minimum start indoor-outdoor gap.
    Returns:
        Tau in hours, or None.
    """
    if duration_h <= 0:
        return None
    drop = float(t_start_c) - float(t_end_c)
    if drop < min_drop_k:
        return None
    drive0 = float(t_start_c) - float(t_out_c)
    drive1 = float(t_end_c) - float(t_out_c)
    if drive0 < min_drive_k or drive1 <= 0.05:
        return None
    ratio = drive1 / drive0
    if ratio <= 0.0 or ratio >= 1.0:
        return None
    return float(-duration_h / math.log(ratio))


def fit_tau(
    segments: Sequence[CoolSegment],
    *,
    ua_w_k: Optional[float] = None,
    min_hours: float = 3.0,
    min_drop_k: float = 0.3,
    max_tau_h: float = 336.0,
) -> Optional[TauFit]:
    """Median tau across cool-down segments for one room.

    Args:
        segments: Cool-down segments (same entity).
        ua_w_k: Optional UA for capacity.
        min_hours: Minimum segment length.
        min_drop_k: Minimum indoor drop.
        max_tau_h: Discard pathological segments above this.
    Returns:
        TauFit or None.
    """
    taus: List[float] = []
    entity = ""
    for seg in segments:
        entity = seg.entity or entity
        if seg.duration_h < min_hours:
            continue
        tau = tau_from_segment(
            duration_h=seg.duration_h,
            t_start_c=seg.t_start_c,
            t_end_c=seg.t_end_c,
            t_out_c=seg.t_out_c,
            min_drop_k=min_drop_k,
        )
        if (
            tau is not None
            and math.isfinite(tau)
            and 0 < tau <= max_tau_h
        ):
            taus.append(float(tau))
    if not taus:
        return None
    tau_med = float(median(taus))
    c_val = None if ua_w_k is None else float(ua_w_k) * tau_med / 1000.0
    return TauFit(
        entity=entity,
        n_segments=len(taus),
        tau_h=tau_med,
        tau_min_h=float(min(taus)),
        tau_max_h=float(max(taus)),
        c_kwh_per_k=c_val,
    )


def capacity_kwh_per_k(ua_w_k: float, tau_h: float) -> float:
    """Derive effective storage from UA and tau.

    Args:
        ua_w_k: Loss coefficient.
        tau_h: Time constant.
    Returns:
        kWh/K.
    """
    return float(ua_w_k) * float(tau_h) / 1000.0


def buffer_capacity_kwh_per_k(liters: float) -> float:
    """Water buffer heat capacity.

    Args:
        liters: Buffer volume.
    Returns:
        kWh/K (4.186 kJ/kgK water).
    """
    return float(liters) * 4.186 / 3600.0


def _hour_bucket(ts_ms: int, tz: Any) -> datetime:
    """Floor statistic start to local hour.

    Args:
        ts_ms: Epoch milliseconds.
        tz: Local timezone.
    Returns:
        Aware local hour start.
    """
    utc = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
    local = utc.astimezone(tz)
    return local.replace(minute=0, second=0, microsecond=0)


def hour_values_from_stats(
    rows: Sequence[Dict[str, Any]],
    *,
    tz: Any,
    field: str = "state",
    fallback_field: Optional[str] = "change",
) -> Dict[datetime, float]:
    """Map local hours to statistic values.

    Args:
        rows: Hourly statistic rows.
        tz: Local timezone.
        field: Preferred numeric field.
        fallback_field: Optional second field.
    Returns:
        Local hour start -> value.
    """
    out: Dict[datetime, float] = {}
    for row in rows:
        start = row.get("start")
        if start is None:
            continue
        val = row.get(field)
        if val is None and fallback_field:
            val = row.get(fallback_field)
        if val is None and field != "mean":
            val = row.get("mean")
        if val is None:
            continue
        out[_hour_bucket(int(start), tz)] = float(val)
    return out


def build_daily_points(
    *,
    produced_rows: Sequence[Dict[str, Any]],
    outdoor_rows: Sequence[Dict[str, Any]],
    indoor_by_hour: Dict[datetime, float],
    reference_indoor_c: float,
    tz: Any,
    min_hours: float = 20.0,
) -> List[DailyPoint]:
    """Aggregate hourly stats into daily UA points.

    Args:
        produced_rows: Hourly produced statistic rows.
        outdoor_rows: Hourly outdoor statistic rows.
        indoor_by_hour: Local hour -> mean indoor C.
        reference_indoor_c: Fallback indoor.
        tz: Local timezone.
        min_hours: Minimum outdoor hours per day.
    Returns:
        Daily points (unsorted filtered by coverage).
    """
    produced: Dict[datetime, float] = {}
    for row in produced_rows:
        start = row.get("start")
        if start is None:
            continue
        hour = _hour_bucket(int(start), tz)
        val = row.get("state")
        if val is None:
            val = row.get("change")
        if val is None:
            continue
        produced[hour] = float(val)

    outdoor: Dict[datetime, float] = {}
    for row in outdoor_rows:
        start = row.get("start")
        if start is None:
            continue
        mean = row.get("mean")
        if mean is None and row.get("state") is not None:
            mean = row.get("state")
        if mean is None:
            continue
        hour = _hour_bucket(int(start), tz)
        outdoor[hour] = float(mean)

    by_day: Dict[date, List[datetime]] = {}
    for hour in outdoor:
        by_day.setdefault(hour.date(), []).append(hour)

    out: List[DailyPoint] = []
    for day, hours in sorted(by_day.items()):
        hours = sorted(hours)
        if len(hours) < min_hours:
            continue
        outdoor_vals = [outdoor[h] for h in hours]
        produced_sum = sum(produced.get(h, 0.0) for h in hours)
        indoor_vals = [indoor_by_hour[h] for h in hours if h in indoor_by_hour]
        if indoor_vals:
            indoor = sum(indoor_vals) / len(indoor_vals)
            fallback = False
        else:
            indoor = float(reference_indoor_c)
            fallback = True
        out.append(
            DailyPoint(
                day=day,
                produced_kwh=float(produced_sum),
                outdoor_c=float(sum(outdoor_vals) / len(outdoor_vals)),
                indoor_c=float(indoor),
                hours=float(len(hours)),
                used_fallback_indoor=fallback,
            )
        )
    return out


def mean_indoor_by_hour(
    samples: Sequence[Sample],
    *,
    bound_start: datetime,
    bound_end: datetime,
    tz: Any,
) -> Dict[datetime, float]:
    """Mean indoor temperature per local hour from history samples.

    Args:
        samples: Parsed climate history.
        bound_start: Inclusive start.
        bound_end: Exclusive end.
        tz: Local timezone.
    Returns:
        Local hour start -> mean temperature.
    """
    from .collect import _segments

    intervals = [(bound_start, bound_end)]
    weighted: Dict[datetime, float] = {}
    weight: Dict[datetime, float] = {}
    for start, end in intervals:
        for left, right, value in _segments(samples, start, end):
            cursor = left
            while cursor < right:
                local = cursor.astimezone(tz)
                hour = local.replace(minute=0, second=0, microsecond=0)
                next_hour = hour + timedelta(hours=1)
                seg_end = min(right, next_hour.astimezone(cursor.tzinfo))
                dur = (seg_end - cursor).total_seconds()
                if dur > 0:
                    weighted[hour] = weighted.get(hour, 0.0) + value * dur
                    weight[hour] = weight.get(hour, 0.0) + dur
                cursor = seg_end
    return {
        hour: weighted[hour] / weight[hour]
        for hour in weighted
        if weight.get(hour, 0.0) > 0
    }


def extract_cooldown_segments(
    *,
    entity: str,
    samples: Sequence[Sample],
    produced_by_hour: Dict[datetime, float],
    outdoor_by_hour: Dict[datetime, float],
    tz: Any,
    min_hours: float = 3.0,
    max_produced_kwh: float = 0.2,
    noise_k: float = 0.1,
) -> List[CoolSegment]:
    """Find zero-heat cool-down runs from room history.

    Args:
        entity: Climate entity id.
        samples: Parsed history with actual temps.
        produced_by_hour: Local hour -> produced kWh.
        outdoor_by_hour: Local hour -> outdoor C.
        tz: Local timezone.
        min_hours: Minimum run length.
        max_produced_kwh: Heat considered idle.
        noise_k: Allowed upward sensor noise.
    Returns:
        Cool-down segments.
    """
    points = [
        (s.when.astimezone(tz), float(s.actual), str(s.state), s.setpt)
        for s in samples
        if s.actual is not None
    ]
    if len(points) < 2:
        return []

    segments: List[CoolSegment] = []
    run_start_i = 0

    def flush(end_i: int) -> None:
        nonlocal run_start_i
        if end_i <= run_start_i:
            run_start_i = end_i
            return
        start_when, t0, _, _ = points[run_start_i]
        end_when, t1, _, _ = points[end_i]
        duration_h = (end_when - start_when).total_seconds() / 3600.0
        if duration_h < min_hours:
            run_start_i = end_i
            return
        outdoors: List[float] = []
        cursor = start_when.replace(minute=0, second=0, microsecond=0)
        while cursor < end_when:
            if cursor in outdoor_by_hour:
                outdoors.append(outdoor_by_hour[cursor])
            cursor += timedelta(hours=1)
        if not outdoors:
            run_start_i = end_i
            return
        segments.append(
            CoolSegment(
                entity=entity,
                start=start_when,
                end=end_when,
                t_start_c=t0,
                t_end_c=t1,
                t_out_c=float(sum(outdoors) / len(outdoors)),
            )
        )
        run_start_i = end_i

    for i in range(1, len(points)):
        prev_when, prev_t, prev_state, prev_setpt = points[i - 1]
        when, temp, state, setpt = points[i]
        hour = when.replace(minute=0, second=0, microsecond=0)
        # Prefer produced_kwh: setback alone is not idle while the HP delivers.
        produced = produced_by_hour.get(hour)
        if produced is None:
            idle = state == "off" or (
                setpt is not None and float(setpt) + 0.05 < float(temp)
            )
        elif produced > max_produced_kwh:
            idle = state == "off"
        else:
            idle = True
        cooling = temp <= prev_t + noise_k
        if idle and cooling:
            continue
        flush(i - 1)
        run_start_i = i
    flush(len(points) - 1)
    return segments


def format_daily_table(days: Sequence[DailyPoint]) -> str:
    """ASCII table of daily UA inputs.

    Args:
        days: Daily points.
    Returns:
        Table text.
    """
    lines = [
        f"{'date':<12} {'P_kWh':>7} {'Tout':>6} {'Tin':>6} {'dT':>6} {'W/K':>7} fb",
        "-" * 52,
    ]
    for d in days:
        wk = d.power_w / d.delta_t if d.delta_t > 0 else 0.0
        lines.append(
            f"{d.day.isoformat():<12} {d.produced_kwh:7.1f} {d.outdoor_c:6.1f} "
            f"{d.indoor_c:6.1f} {d.delta_t:6.1f} {wk:7.0f} "
            f"{'y' if d.used_fallback_indoor else 'n'}"
        )
    return "\n".join(lines)


def format_ua_summary(fit: UaFit) -> str:
    """ASCII UA summary lines.

    Args:
        fit: UA fit.
    Returns:
        Text.
    """
    return (
        f"UA n_days={fit.n_days} fallback_days={fit.fallback_days} "
        f"outdoor_spread={fit.outdoor_spread_k:.1f} K\n"
        f"  ua_zero={fit.ua_zero_w_k:.0f} W/K  ua_ratio={fit.ua_ratio_w_k:.0f} W/K\n"
        f"  ua_ols={fit.ua_ols_w_k:.0f} W/K  q_gain={fit.q_gain_w:.0f} W  "
        f"r2={fit.r2:.3f}"
    )


def format_tau_summary(
    fits: Sequence[TauFit], *, ua_w_k: Optional[float] = None
) -> str:
    """ASCII per-room tau summary.

    Args:
        fits: Tau fits.
        ua_w_k: Optional UA for capacity columns.
    Returns:
        Text.
    """
    lines = [
        f"{'entity':<16} {'n':>3} {'tau':>7} {'min':>7} {'max':>7} "
        f"{'C_kWh/K':>8} {'+0.5K':>6}",
        "-" * 60,
    ]
    for fit in fits:
        c_val = fit.c_kwh_per_k
        if c_val is None and ua_w_k is not None:
            c_val = capacity_kwh_per_k(ua_w_k, fit.tau_h)
        c_txt = f"{c_val:8.2f}" if c_val is not None else f"{'—':>8}"
        half = f"{0.5 * c_val:6.2f}" if c_val is not None else f"{'—':>6}"
        lines.append(
            f"{fit.entity:<16} {fit.n_segments:3d} {fit.tau_h:7.1f} "
            f"{fit.tau_min_h:7.1f} {fit.tau_max_h:7.1f} {c_txt} {half}"
        )
    return "\n".join(lines)


def results_payload(
    *,
    ua: Optional[UaFit],
    tau_fits: Sequence[TauFit],
    aku_liters: Optional[float] = None,
) -> Dict[str, Any]:
    """Build reviews.results.thermal mapping.

    Args:
        ua: UA fit or None.
        tau_fits: Per-room tau fits.
        aku_liters: Optional buffer litres.
    Returns:
        JSON-serializable mapping.
    """
    out: Dict[str, Any] = {}
    if ua is not None:
        out["ua"] = {
            "n_days": ua.n_days,
            "fallback_days": ua.fallback_days,
            "outdoor_spread_k": round(ua.outdoor_spread_k, 2),
            "ua_zero_w_k": round(ua.ua_zero_w_k, 1),
            "ua_ratio_w_k": round(ua.ua_ratio_w_k, 1),
            "ua_ols_w_k": round(ua.ua_ols_w_k, 1),
            "q_gain_w": round(ua.q_gain_w, 1),
            "r2": round(ua.r2, 3),
        }
    rooms: Dict[str, Any] = {}
    for fit in tau_fits:
        c_val = fit.c_kwh_per_k
        if c_val is None and ua is not None:
            c_val = capacity_kwh_per_k(ua.ua_zero_w_k, fit.tau_h)
        rooms[fit.entity] = {
            "n_segments": fit.n_segments,
            "tau_h": round(fit.tau_h, 1),
            "tau_min_h": round(fit.tau_min_h, 1),
            "tau_max_h": round(fit.tau_max_h, 1),
            "c_kwh_per_k": None if c_val is None else round(c_val, 3),
            "kwh_per_0_5k": None if c_val is None else round(0.5 * c_val, 3),
        }
    if rooms:
        out["tau"] = rooms
    if aku_liters is not None:
        out["buffer_kwh_per_k"] = round(buffer_capacity_kwh_per_k(aku_liters), 4)
    return out
