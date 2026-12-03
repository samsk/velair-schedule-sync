"""Thermal UA and tau fit unit tests."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from lib.collect import check_collect, check_thermal
from lib.config import load_config
from lib.history import Sample
from lib.thermal import (
    CoolSegment,
    DailyPoint,
    build_daily_points,
    extract_cooldown_segments,
    fit_tau,
    fit_ua,
    tau_from_segment,
)


def _day(
    day: date,
    *,
    outdoor_c: float,
    produced_kwh: float,
    indoor_c: float = 21.0,
    hours: float = 24.0,
) -> DailyPoint:
    """Build one synthetic daily point.

    Args:
        day: Calendar date.
        outdoor_c: Outdoor mean.
        produced_kwh: Heat delivered.
        indoor_c: Indoor mean.
        hours: Coverage hours.
    Returns:
        DailyPoint.
    """
    return DailyPoint(
        day=day,
        produced_kwh=produced_kwh,
        outdoor_c=outdoor_c,
        indoor_c=indoor_c,
        hours=hours,
        used_fallback_indoor=False,
    )


def test_fit_ua_recovers_synthetic() -> None:
    """OLS recovers known UA and intercept; zero-gain recovers ua_zero."""
    ua_true = 250.0
    q_gain = -300.0
    days = []
    for i, outdoor in enumerate([-5.0, 0.0, 2.0, 5.0, 8.0, 10.0]):
        delta = 21.0 - outdoor
        power_w = ua_true * delta + q_gain
        produced = power_w * 24.0 / 1000.0
        days.append(
            _day(date(2026, 11, 1) + timedelta(days=i), outdoor_c=outdoor, produced_kwh=produced)
        )
    fit = fit_ua(days, min_days=5)
    assert fit is not None
    assert abs(fit.ua_ols_w_k - ua_true) / ua_true < 0.02
    assert abs(fit.q_gain_w - q_gain) < 5.0
    assert fit.r2 > 0.99
    # Non-zero intercept biases through-origin; still near the true slope.
    assert abs(fit.ua_zero_w_k - ua_true) / ua_true < 0.10

    zero_days = []
    for i, outdoor in enumerate([-5.0, 0.0, 2.0, 5.0, 8.0, 10.0]):
        delta = 21.0 - outdoor
        produced = (ua_true * delta) * 24.0 / 1000.0
        zero_days.append(
            _day(date(2026, 11, 1) + timedelta(days=i), outdoor_c=outdoor, produced_kwh=produced)
        )
    fit0 = fit_ua(zero_days, min_days=5)
    assert fit0 is not None
    assert abs(fit0.ua_zero_w_k - ua_true) / ua_true < 0.02
    assert abs(fit0.q_gain_w) < 5.0


def test_fit_tau_recovers_exponential() -> None:
    """Log-linear cool-down recovers known tau."""
    tau_true = 45.0
    t_out = 0.0
    t0 = 21.0
    duration = 12.0
    t_end = t_out + (t0 - t_out) * math.exp(-duration / tau_true)
    seg = CoolSegment(
        entity="climate.hc2",
        start=datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc),
        end=datetime(2026, 11, 20, 22, 0, tzinfo=timezone.utc),
        t_start_c=t0,
        t_end_c=t_end,
        t_out_c=t_out,
    )
    fit = fit_tau([seg], ua_w_k=250.0, min_hours=3.0)
    assert fit is not None
    assert abs(fit.tau_h - tau_true) / tau_true < 0.02
    assert fit.c_kwh_per_k is not None
    assert abs(fit.c_kwh_per_k - 250.0 * tau_true / 1000.0) < 0.05


def test_extract_cooldown_segments() -> None:
    """Filters heated hours and tiny drops."""
    tz = ZoneInfo("Europe/Prague")
    start = datetime(2026, 11, 20, 8, 0, tzinfo=tz)
    samples = []
    # 5 h cool-down then heat again
    for i in range(6):
        when = start + timedelta(hours=i)
        samples.append(
            Sample(
                when=when,
                state="heat",
                actual=21.0 - 0.2 * i,
                setpt=15.5,
                attrs={},
            )
        )
    produced = {
        (start + timedelta(hours=i)).replace(minute=0, second=0, microsecond=0): 0.0
        for i in range(6)
    }
    outdoor = {
        (start + timedelta(hours=i)).replace(minute=0, second=0, microsecond=0): 0.0
        for i in range(6)
    }
    segs = extract_cooldown_segments(
        entity="climate.hc2",
        samples=samples,
        produced_by_hour=produced,
        outdoor_by_hour=outdoor,
        tz=tz,
        min_hours=3.0,
    )
    assert len(segs) == 1
    assert segs[0].duration_h >= 3.0
    assert segs[0].t_start_c - segs[0].t_end_c >= 0.3

    # Heated hours should break the run.
    produced_hot = dict(produced)
    produced_hot[(start + timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)] = 5.0
    segs_hot = extract_cooldown_segments(
        entity="climate.hc2",
        samples=samples,
        produced_by_hour=produced_hot,
        outdoor_by_hour=outdoor,
        tz=tz,
        min_hours=3.0,
    )
    assert all(s.duration_h < 5.0 for s in segs_hot)
    assert len(segs_hot) <= 1
    # Tiny drop rejected by tau_from_segment.
    assert tau_from_segment(
        duration_h=4.0, t_start_c=21.0, t_end_c=20.9, t_out_c=0.0, min_drop_k=0.3
    ) is None


def test_insufficient_data_returns_none() -> None:
    """Sparse days and flat cool-downs return None."""
    days = [
        _day(date(2026, 11, 1), outdoor_c=10.0, produced_kwh=20.0),
        _day(date(2026, 11, 2), outdoor_c=9.0, produced_kwh=22.0),
    ]
    assert fit_ua(days, min_days=5) is None
    seg = CoolSegment(
        entity="climate.hc2",
        start=datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc),
        end=datetime(2026, 11, 20, 11, 0, tzinfo=timezone.utc),
        t_start_c=21.0,
        t_end_c=21.0,
        t_out_c=0.0,
    )
    assert fit_tau([seg], min_hours=3.0) is None


def test_build_daily_points_fallback_indoor() -> None:
    """Days without indoor history use the reference."""
    tz = ZoneInfo("UTC")
    base = datetime(2026, 11, 20, 0, 0, tzinfo=tz)
    produced = []
    outdoor = []
    for i in range(24):
        start_ms = int((base + timedelta(hours=i)).timestamp() * 1000)
        produced.append({"start": start_ms, "state": 2.0, "change": 2.0})
        outdoor.append({"start": start_ms, "mean": 5.0})
    days = build_daily_points(
        produced_rows=produced,
        outdoor_rows=outdoor,
        indoor_by_hour={},
        reference_indoor_c=21.0,
        tz=tz,
    )
    assert len(days) == 1
    assert days[0].used_fallback_indoor is True
    assert days[0].indoor_c == 21.0
    assert abs(days[0].produced_kwh - 48.0) < 1e-6


def test_collect_thermal_schema(root: Path) -> None:
    """Live thermal block validates; bad values fail."""
    cfg = load_config(root / "schedule.yaml")
    errs = check_collect(cfg.collect or {}, known_specifiers=list(cfg.specifiers))
    assert errs == []
    assert check_thermal(
        {
            "produced_metric": "produced_kwh",
            "outdoor_metric": "outdoor_c",
            "rooms": ["climate.hc2"],
            "tau_rooms": ["climate.hc2"],
            "min_days": 5,
        },
        metric_names={"produced_kwh", "outdoor_c"},
    ) == []
    bad = check_thermal(
        {
            "produced_metric": "missing",
            "outdoor_metric": "outdoor_c",
            "rooms": [],
            "min_days": 1,
        },
        metric_names={"produced_kwh", "outdoor_c"},
    )
    assert any("unknown produced_metric" in e for e in bad)
    assert any("rooms" in e for e in bad)
    assert any("min_days" in e for e in bad)
