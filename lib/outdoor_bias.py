"""Sun-bias helpers for outdoor sensors (pure, no HA calls)."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from statistics import mean
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple


def hourly_bias(
    weather_samples: Sequence[Tuple[datetime, float]],
    sensor_rows: Sequence[Mapping[str, Any]],
    *,
    tz: Any,
) -> Dict[int, float]:
    """Mean (weather minus sensor) by local hour.

    Args:
        weather_samples: (when, temperature) points for the weather entity.
        sensor_rows: Hourly statistic rows with start (ms) and mean.
        tz: Local timezone.
    Returns:
        Local hour 0..23 -> mean bias K (weather - sensor).
    """
    points = sorted(
        ((w.astimezone(tz), float(v)) for w, v in weather_samples),
        key=lambda x: x[0],
    )
    by_hour: Dict[int, List[float]] = defaultdict(list)
    for row in sensor_rows:
        start = row.get("start")
        mean_v = row.get("mean")
        if start is None or mean_v is None:
            continue
        ts = datetime.fromtimestamp(int(start) / 1000.0, tz=timezone.utc).astimezone(
            tz
        )
        # Last weather sample at or before mid-hour.
        pivot = ts.timestamp() + 1800.0
        last: Optional[float] = None
        for when, val in points:
            if when.timestamp() <= pivot:
                last = val
            else:
                break
        if last is None:
            continue
        by_hour[ts.hour].append(float(last) - float(mean_v))
    return {h: float(mean(vals)) for h, vals in by_hour.items() if vals}


def suggest_sun_bias(bias_by_hour: Mapping[int, float]) -> float:
    """Suggest sun_bias_c from hourly weather-minus-sensor means.

    Takes the four most negative hourly means (forecast colder / sensor
    warmer), flips the sign, rounds to 0.5 K.

    Args:
        bias_by_hour: Local hour -> mean bias K.
    Returns:
        Suggested positive bias to subtract from the sensor while sun is up.
    """
    if not bias_by_hour:
        return 0.0
    negatives = sorted(float(v) for v in bias_by_hour.values() if v < 0)
    if not negatives:
        return 0.0
    sample = negatives[:4]
    raw = -mean(sample)
    return round(raw * 2.0) / 2.0
