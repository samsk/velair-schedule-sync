"""Managed season and profile template helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .climate_profiles import ClimateProfileSpec, parse_climate_profiles
from .config import ScheduleConfig


def _jinja_str(value: str) -> str:
    """Escape a string for a Jinja single-quoted literal.

    Args:
        value: Raw string.
    Returns:
        Escaped string.
    """
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _fmt_num(value: float) -> str:
    """Format a number for Jinja literals.

    Args:
        value: Number.
    Returns:
        Literal text.
    """
    if float(value).is_integer():
        return f"{int(value)}.0"
    return f"{float(value):.1f}"


@dataclass(frozen=True)
class ForecastClause:
    """One daily-forecast comparison.

    Attributes:
        day: Forecast day index (0 = today).
        field: low (templow) or high (temperature).
        op: below_c or above_c.
        threshold_c: Compare value.
    """

    day: int
    field: str
    op: str
    threshold_c: float


@dataclass(frozen=True)
class SeasonHelper:
    """One season binary_sensor template.

    Attributes:
        key: Yaml key.
        entity_id: HA entity id.
        name: Display name.
        mode: all or any.
        clauses: Forecast comparisons.
        delay_on: Optional HA duration.
        delay_off: Optional HA duration.
        labels: Extra labels beyond managed/velair-sync.
    """

    key: str
    entity_id: str
    name: str
    mode: str
    clauses: Tuple[ForecastClause, ...]
    delay_on: Optional[str] = None
    delay_off: Optional[str] = None
    labels: Tuple[str, ...] = ()


@dataclass(frozen=True)
class OutdoorBiasGate:
    """When to apply an outdoor bias.

    Attributes:
        entity: Power or gate sensor.
        min_w: Threshold for on.
        note: Optional note.
    """

    entity: str
    min_w: float
    note: str = ""


@dataclass(frozen=True)
class OutdoorSensorSpec:
    """One outdoor reading with optional bias.

    Attributes:
        entity: Temperature sensor.
        bias_c: K subtracted while gate is on.
        when_above: Optional power gate.
    """

    entity: str
    bias_c: float = 0.0
    when_above: Optional[OutdoorBiasGate] = None


@dataclass(frozen=True)
class OutdoorHelper:
    """Effective outdoor template sensor.

    Attributes:
        entity_id: HA entity id.
        sensors: Readings (min of corrected).
    """

    entity_id: str
    sensors: Tuple[OutdoorSensorSpec, ...]


@dataclass(frozen=True)
class BandSettings:
    """Shared outdoor-band hold rules.

    Attributes:
        days: Forecast day indexes for templow hold.
        live_outdoor: Include corrected outdoor in the band test.
    """

    days: Tuple[int, ...]
    live_outdoor: bool


@dataclass(frozen=True)
class HelpersConfig:
    """Parsed helpers block.

    Attributes:
        forecast_sensor: Daily forecast list sensor.
        profile_sensor: Enum sensor entity id.
        heating_season: Heating-season entity for off gate.
        outdoor: Effective outdoor helper, if any.
        seasons: Season binaries.
        bands: Shared band settings, if any.
    """

    forecast_sensor: str
    profile_sensor: str
    heating_season: str
    outdoor: Optional[OutdoorHelper]
    seasons: Tuple[SeasonHelper, ...]
    bands: Optional[BandSettings]


@dataclass(frozen=True)
class TemplateHelperSpec:
    """One template helper to upsert.

    Attributes:
        entity_id: Target entity id.
        name: Display name.
        domain: binary_sensor or sensor.
        state: Jinja state template with braces.
        unit: Optional unit for sensors.
        device_class: Optional device class.
        delay_on: Optional duration for binary.
        delay_off: Optional duration for binary.
        labels: Extra labels.
    """

    entity_id: str
    name: str
    domain: str
    state: str
    unit: Optional[str] = None
    device_class: Optional[str] = None
    delay_on: Optional[str] = None
    delay_off: Optional[str] = None
    labels: Tuple[str, ...] = ()


def _parse_clause(raw: Any, path: str) -> ForecastClause:
    """Parse one forecast clause.

    Args:
        raw: Mapping.
        path: Error path.
    Returns:
        Clause.
    """
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: must be a mapping")
    day = int(raw.get("day", 0))
    field = str(raw.get("field") or "")
    if field not in ("low", "high"):
        raise ValueError(f"{path}: field must be low or high")
    if "below_c" in raw and "above_c" in raw:
        raise ValueError(f"{path}: set below_c or above_c, not both")
    if "below_c" in raw:
        return ForecastClause(day=day, field=field, op="below_c", threshold_c=float(raw["below_c"]))
    if "above_c" in raw:
        return ForecastClause(day=day, field=field, op="above_c", threshold_c=float(raw["above_c"]))
    raise ValueError(f"{path}: need below_c or above_c")


def _parse_season(key: str, raw: Any) -> SeasonHelper:
    """Parse one season helper.

    Args:
        key: Yaml key.
        raw: Mapping.
    Returns:
        Season helper.
    """
    if not isinstance(raw, dict):
        raise ValueError(f"helpers.seasons.{key}: must be a mapping")
    entity_id = str(raw.get("entity_id") or f"binary_sensor.{key}")
    if not entity_id.startswith("binary_sensor."):
        raise ValueError(f"helpers.seasons.{key}: entity_id must be binary_sensor.*")
    name = str(raw.get("name") or key.replace("_", " ").title())
    has_all = raw.get("all") is not None
    has_any = raw.get("any") is not None
    if has_all == has_any:
        raise ValueError(f"helpers.seasons.{key}: need exactly one of all/any")
    mode = "all" if has_all else "any"
    rows = raw.get("all") if has_all else raw.get("any")
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"helpers.seasons.{key}.{mode}: need a non-empty list")
    clauses = tuple(
        _parse_clause(row, f"helpers.seasons.{key}.{mode}[{i}]")
        for i, row in enumerate(rows)
    )
    labels = tuple(str(x) for x in (raw.get("labels") or []))
    return SeasonHelper(
        key=key,
        entity_id=entity_id,
        name=name,
        mode=mode,
        clauses=clauses,
        delay_on=str(raw["delay_on"]) if raw.get("delay_on") is not None else None,
        delay_off=str(raw["delay_off"]) if raw.get("delay_off") is not None else None,
        labels=labels,
    )


def _parse_outdoor(raw: Any) -> OutdoorHelper:
    """Parse helpers.outdoor.

    Args:
        raw: Mapping.
    Returns:
        Outdoor helper.
    """
    if not isinstance(raw, dict):
        raise ValueError("helpers.outdoor must be a mapping")
    entity_id = str(raw.get("entity_id") or "sensor.velair_outdoor_effective")
    if not entity_id.startswith("sensor."):
        raise ValueError("helpers.outdoor.entity_id must be sensor.*")
    sensors_raw = raw.get("sensors") or {}
    if not isinstance(sensors_raw, dict) or not sensors_raw:
        raise ValueError("helpers.outdoor.sensors must be a non-empty mapping")
    sensors: List[OutdoorSensorSpec] = []
    for eid, block in sensors_raw.items():
        key = str(eid)
        if not key.startswith("sensor."):
            raise ValueError(f"helpers.outdoor.sensors.{key}: must start with sensor.")
        cfg = block if isinstance(block, dict) else {}
        gate = None
        when = cfg.get("when_above")
        if when is not None:
            if not isinstance(when, dict):
                raise ValueError(f"helpers.outdoor.sensors.{key}.when_above: mapping")
            gate = OutdoorBiasGate(
                entity=str(when.get("entity") or ""),
                min_w=float(when.get("min_w") or 0.0),
                note=str(when.get("note") or ""),
            )
            if not gate.entity.startswith("sensor."):
                raise ValueError(
                    f"helpers.outdoor.sensors.{key}.when_above.entity must be sensor.*"
                )
        sensors.append(
            OutdoorSensorSpec(
                entity=key,
                bias_c=float(cfg.get("bias_c") or 0.0),
                when_above=gate,
            )
        )
    return OutdoorHelper(entity_id=entity_id, sensors=tuple(sensors))


def parse_helpers(cfg: ScheduleConfig) -> Optional[HelpersConfig]:
    """Parse helpers block or return None when absent.

    Args:
        cfg: Config.
    Returns:
        HelpersConfig or None.
    """
    raw = cfg.raw.get("helpers")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("helpers must be a mapping")
    forecast = str(raw.get("forecast_sensor") or "")
    if not forecast.startswith("sensor."):
        raise ValueError("helpers.forecast_sensor must be sensor.*")
    profile = str(raw.get("profile_sensor") or "sensor.velair_profile")
    if not profile.startswith("sensor."):
        raise ValueError("helpers.profile_sensor must be sensor.*")
    seasons_raw = raw.get("seasons") or {}
    if not isinstance(seasons_raw, dict) or not seasons_raw:
        raise ValueError("helpers.seasons must be a non-empty mapping")
    seasons = tuple(_parse_season(str(k), v) for k, v in seasons_raw.items())
    heating = ""
    for season in seasons:
        if season.key == "heating_season":
            heating = season.entity_id
            break
    if not heating:
        # Fall back to season_select heating_season entity.
        for auto in (cfg.automations or {}).values():
            if isinstance(auto, dict) and auto.get("type") == "season_select":
                heating = str(auto.get("heating_season") or "")
                break
    if not heating.startswith("binary_sensor."):
        raise ValueError("helpers: need heating_season binary_sensor")
    outdoor = None
    if raw.get("outdoor") is not None:
        outdoor = _parse_outdoor(raw.get("outdoor"))
    bands = None
    if raw.get("bands") is not None:
        b = raw["bands"]
        if not isinstance(b, dict):
            raise ValueError("helpers.bands must be a mapping")
        days = b.get("days")
        if not isinstance(days, list) or not days:
            raise ValueError("helpers.bands.days must be a non-empty list")
        bands = BandSettings(
            days=tuple(int(d) for d in days),
            live_outdoor=bool(b.get("live_outdoor", True)),
        )
        if bands.live_outdoor and outdoor is None:
            raise ValueError("helpers.bands.live_outdoor needs helpers.outdoor")
    return HelpersConfig(
        forecast_sensor=forecast,
        profile_sensor=profile,
        heating_season=heating,
        outdoor=outdoor,
        seasons=seasons,
        bands=bands,
    )


def helpers_schema_findings(cfg: ScheduleConfig) -> List[str]:
    """Validate helpers block and outdoor profile priorities.

    Args:
        cfg: Config.
    Returns:
        Error strings.
    """
    errs: List[str] = []
    try:
        helpers = parse_helpers(cfg)
    except ValueError as exc:
        return [str(exc)]
    if helpers is None:
        return []
    if helpers.bands is not None and cfg.climate_profiles:
        try:
            specs = parse_climate_profiles(cfg)
        except ValueError as exc:
            return [str(exc)]
        outdoor = [s for s in specs if s.when.get("outdoor_at_or_below_c") is not None]
        by_thr: Dict[float, ClimateProfileSpec] = {}
        for spec in outdoor:
            thr = float(spec.when["outdoor_at_or_below_c"])
            if thr in by_thr:
                errs.append(
                    f"climate_profiles: duplicate outdoor_at_or_below_c {thr}"
                )
            by_thr[thr] = spec
        for colder in outdoor:
            thr = float(colder.when["outdoor_at_or_below_c"])
            for warmer in outdoor:
                wthr = float(warmer.when["outdoor_at_or_below_c"])
                if thr >= wthr:
                    continue
                if colder.priority <= warmer.priority:
                    errs.append(
                        f"climate_profiles.{colder.key}: colder band needs "
                        f"priority above {warmer.key}"
                    )
    return errs


def _forecast_attr(field: str) -> str:
    """Map field name to forecast attribute.

    Args:
        field: low or high.
    Returns:
        Attribute name.
    """
    return "templow" if field == "low" else "temperature"


def _clause_expr(forecast: str, clause: ForecastClause) -> str:
    """Jinja for one forecast comparison.

    Args:
        forecast: Forecast sensor id.
        clause: Comparison.
    Returns:
        Expression without braces.
    """
    attr = _forecast_attr(clause.field)
    fc = _jinja_str(forecast)
    day = int(clause.day)
    thr = _fmt_num(clause.threshold_c)
    left = (
        f"(state_attr('{fc}', 'forecast')[{day}].{_jinja_str(attr)} "
        f"| float(none))"
    )
    if clause.op == "below_c":
        return f"({left} is number and {left} < {thr})"
    return f"({left} is number and {left} > {thr})"


def season_state_template(forecast: str, season: SeasonHelper) -> str:
    """Render a season binary state template.

    Args:
        forecast: Forecast sensor.
        season: Season helper.
    Returns:
        Template with braces. None when forecast missing.
    """
    parts = [_clause_expr(forecast, c) for c in season.clauses]
    joiner = " and " if season.mode == "all" else " or "
    body = joiner.join(parts)
    fc = _jinja_str(forecast)
    max_day = max(c.day for c in season.clauses)
    ready = (
        f"state_attr('{fc}', 'forecast') is iterable "
        f"and state_attr('{fc}', 'forecast') | length > {max_day}"
    )
    return "{{ " + f"({body}) if ({ready}) else none" + " }}"


def _reading_expr(sensor: OutdoorSensorSpec) -> str:
    """Jinja for one corrected outdoor reading.

    Args:
        sensor: Outdoor sensor.
    Returns:
        Expression without braces.
    """
    base = f"states('{_jinja_str(sensor.entity)}') | float(999)"
    if sensor.when_above is None or sensor.bias_c == 0:
        return f"({base})"
    gate = (
        f"(states('{_jinja_str(sensor.when_above.entity)}') | float(0)) "
        f">= {_fmt_num(sensor.when_above.min_w)}"
    )
    bias = _fmt_num(sensor.bias_c)
    return f"(({base}) - ({bias} if {gate} else 0.0))"


def outdoor_state_template(outdoor: OutdoorHelper) -> str:
    """Render effective outdoor sensor state.

    Args:
        outdoor: Outdoor helper.
    Returns:
        Template with braces.
    """
    parts = [_reading_expr(s) for s in outdoor.sensors]
    if len(parts) == 1:
        body = parts[0]
    else:
        body = f"([{', '.join(parts)}] | min)"
    return "{{ " + body + " }}"


def band_entity_id(profile_key: str) -> str:
    """Entity id for one outdoor band binary.

    Args:
        profile_key: climate_profiles key.
    Returns:
        binary_sensor id.
    """
    slug = "".join(ch if ch.isalnum() else "_" for ch in profile_key.lower())
    return f"binary_sensor.velair_band_{slug}"


def band_state_template(
    *,
    forecast: str,
    days: Sequence[int],
    thr_c: float,
    outdoor_entity: Optional[str],
    live_outdoor: bool,
) -> str:
    """Render an outdoor band binary state.

    Args:
        forecast: Forecast sensor.
        days: Day indexes for templow.
        thr_c: At-or-below threshold.
        outdoor_entity: Effective outdoor sensor, if used.
        live_outdoor: Include live outdoor.
    Returns:
        Template with braces.
    """
    fc = _jinja_str(forecast)
    thr = _fmt_num(thr_c)
    max_day = max(int(d) for d in days)
    ready = (
        f"state_attr('{fc}', 'forecast') is iterable "
        f"and state_attr('{fc}', 'forecast') | length > {max_day}"
    )
    fc_parts = []
    for day in days:
        left = (
            f"(state_attr('{fc}', 'forecast')[{int(day)}].templow | float(none))"
        )
        fc_parts.append(f"({left} is number and {left} <= {thr})")
    fc_expr = " or ".join(fc_parts)
    if live_outdoor and outdoor_entity:
        live = (
            f"(states('{_jinja_str(outdoor_entity)}') | float(none) is number "
            f"and (states('{_jinja_str(outdoor_entity)}') | float(999)) <= {thr})"
        )
        body = f"({fc_expr}) or ({live})"
    else:
        body = f"({fc_expr})"
    return "{{ " + f"({body}) if ({ready}) else none" + " }}"


def profile_state_template(
    *,
    heating_season: str,
    specs: Sequence[ClimateProfileSpec],
) -> str:
    """Render the profile enum from priority and band binaries.

    Args:
        heating_season: Heating season binary.
        specs: Climate profile specs.
    Returns:
        Template with braces.
    """
    ordered = sorted(specs, key=lambda s: s.priority, reverse=True)
    hs = _jinja_str(heating_season)
    lines = ["{% set ns = namespace(mode='Default') %}"]
    for spec in ordered:
        mode = _jinja_str(spec.mode)
        season = str(spec.when.get("heating_season"))
        if season == "off":
            lines.append(
                f"{{% if is_state('{hs}', 'off') %}}"
                f"{{% set ns.mode = '{mode}' %}}{{% endif %}}"
            )
            continue
        thr = spec.when.get("outdoor_at_or_below_c")
        if thr is None:
            continue
        band = _jinja_str(band_entity_id(spec.key))
        lines.append(
            f"{{% if is_state('{hs}', 'on') and is_state('{band}', 'on') "
            f"and ns.mode == 'Default' %}}"
            f"{{% set ns.mode = '{mode}' %}}{{% endif %}}"
        )
    # Prefer colder (higher priority outdoor) already handled by order + Default gate.
    # Off season checked first by priority order.
    lines.append("{{ ns.mode }}")
    return "".join(lines)


def choose_profile_mode(
    *,
    heating_on: bool,
    band_on: Mapping[str, bool],
    specs: Sequence[ClimateProfileSpec],
) -> str:
    """Python mirror of profile_state_template.

    Args:
        heating_on: Heating season state.
        band_on: profile key -> band binary on.
        specs: Profile specs.
    Returns:
        Mode name.
    """
    ordered = sorted(specs, key=lambda s: s.priority, reverse=True)
    for spec in ordered:
        season = str(spec.when.get("heating_season"))
        if season == "off":
            if not heating_on:
                return spec.mode
            continue
        if not heating_on:
            continue
        thr = spec.when.get("outdoor_at_or_below_c")
        if thr is None:
            continue
        if band_on.get(spec.key):
            return spec.mode
    return "Default"


def band_is_on(
    *,
    day_lows: Sequence[Optional[float]],
    days: Sequence[int],
    thr_c: float,
    outdoor_c: Optional[float],
    live_outdoor: bool,
) -> bool:
    """Python mirror of band_state_template.

    Args:
        day_lows: Indexed daily lows.
        days: Day indexes.
        thr_c: Threshold.
        outdoor_c: Corrected outdoor.
        live_outdoor: Include live.
    Returns:
        True when band is on.
    """
    for day in days:
        if day < 0 or day >= len(day_lows):
            continue
        low = day_lows[day]
        if low is not None and float(low) <= float(thr_c):
            return True
    if live_outdoor and outdoor_c is not None and float(outdoor_c) <= float(thr_c):
        return True
    return False


def effective_outdoor_c_helpers(
    readings: Dict[str, Optional[float]],
    power: Dict[str, Optional[float]],
    outdoor: OutdoorHelper,
) -> Optional[float]:
    """Python mirror of outdoor_state_template.

    Args:
        readings: Temperature entity -> C.
        power: Gate entity -> W.
        outdoor: Outdoor helper.
    Returns:
        Effective C or None.
    """
    vals: List[float] = []
    for sensor in outdoor.sensors:
        raw = readings.get(sensor.entity)
        if raw is None:
            continue
        val = float(raw)
        gate = sensor.when_above
        if gate is not None and sensor.bias_c:
            pw = power.get(gate.entity)
            if pw is not None and float(pw) >= float(gate.min_w):
                val -= float(sensor.bias_c)
        vals.append(val)
    if not vals:
        return None
    return min(vals)


def build_template_helpers(cfg: ScheduleConfig) -> List[TemplateHelperSpec]:
    """Build all managed template helper specs.

    Args:
        cfg: Config.
    Returns:
        Specs to upsert. Empty when helpers absent.
    """
    helpers = parse_helpers(cfg)
    if helpers is None:
        return []
    out: List[TemplateHelperSpec] = []
    for season in helpers.seasons:
        out.append(
            TemplateHelperSpec(
                entity_id=season.entity_id,
                name=season.name,
                domain="binary_sensor",
                state=season_state_template(helpers.forecast_sensor, season),
                delay_on=season.delay_on,
                delay_off=season.delay_off,
                labels=season.labels,
            )
        )
    if helpers.outdoor is not None:
        out.append(
            TemplateHelperSpec(
                entity_id=helpers.outdoor.entity_id,
                name="Velair outdoor effective",
                domain="sensor",
                state=outdoor_state_template(helpers.outdoor),
                unit="°C",
                device_class="temperature",
            )
        )
    specs = parse_climate_profiles(cfg) if cfg.climate_profiles else []
    if helpers.bands is not None:
        for spec in specs:
            thr = spec.when.get("outdoor_at_or_below_c")
            if thr is None:
                continue
            out.append(
                TemplateHelperSpec(
                    entity_id=band_entity_id(spec.key),
                    name=f"Velair band {spec.mode}",
                    domain="binary_sensor",
                    state=band_state_template(
                        forecast=helpers.forecast_sensor,
                        days=helpers.bands.days,
                        thr_c=float(thr),
                        outdoor_entity=(
                            helpers.outdoor.entity_id if helpers.outdoor else None
                        ),
                        live_outdoor=helpers.bands.live_outdoor,
                    ),
                )
            )
    if specs:
        out.append(
            TemplateHelperSpec(
                entity_id=helpers.profile_sensor,
                name="Velair profile",
                domain="sensor",
                state=profile_state_template(
                    heating_season=helpers.heating_season,
                    specs=specs,
                ),
            )
        )
    return out
