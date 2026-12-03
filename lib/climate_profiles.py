"""Derive and validate Velair climate profiles from yaml."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .config import ScheduleConfig
from .resolve import (
    DAYS,
    ResolvedNode,
    _snap_temp,
    nodes_to_cs_payload,
    resolve_day_nodes,
)
from .velair_api import DAY_NAME, node_to_block

RESERVED_MODE_NAMES = frozenset(
    {"default", "manual", "unknown", "unavailable", "predeterminado"}
)
PROTECTED_AUTOMATION_IDS = frozenset(
    {"1726390292836", "pool_gate_velair", "1760162526412"}
)
SEASON_SELECT_ID = "velair_season_select"


@dataclass
class ClimateProfileSpec:
    """One climate_profiles entry after schema normalize.

    Attributes:
        key: Stable profile id.
        mode: Visible Velair mode name.
        priority: Descending select priority.
        when: Condition mapping.
        kind: hold or offset.
        zones: Hold temps by schedule key.
        offset_c: Offset for derived week.
        entities: Schedule keys for offset profile.
        for_minutes: Outdoor stability delay.
    """

    key: str
    mode: str
    priority: int
    when: Dict[str, Any]
    kind: str
    zones: Dict[str, Dict[str, Any]]
    offset_c: Optional[float] = None
    entities: Optional[List[str]] = None
    for_minutes: int = 1


def expand_schedule_key(cfg: ScheduleConfig, key: str) -> List[str]:
    """Expand a schedule key to climate entity ids.

    Args:
        cfg: Config.
        key: climate.* or group:Name.
    Returns:
        Entity ids.
    """
    if key.startswith("group:"):
        name = key.split(":", 1)[1]
        return [str(e) for e in (cfg.groups.get(name) or {}).get("entities") or []]
    return [key]


def parse_climate_profiles(cfg: ScheduleConfig) -> List[ClimateProfileSpec]:
    """Parse climate_profiles into specs.

    Args:
        cfg: Config.
    Returns:
        Spec list.
    Raises:
        ValueError: On invalid schema.
    """
    raw = cfg.climate_profiles or {}
    if not isinstance(raw, dict):
        raise ValueError("climate_profiles must be a mapping")
    out: List[ClimateProfileSpec] = []
    for key, block in raw.items():
        if not isinstance(block, dict):
            raise ValueError(f"climate_profiles.{key} must be a mapping")
        mode = str(block.get("mode") or "").strip()
        if not mode:
            raise ValueError(f"climate_profiles.{key}: missing mode")
        if mode.casefold() in RESERVED_MODE_NAMES or len(mode) > 255:
            raise ValueError(f"climate_profiles.{key}: reserved or long mode {mode!r}")
        if "priority" not in block:
            raise ValueError(f"climate_profiles.{key}: missing priority")
        priority = int(block["priority"])
        when = dict(block.get("when") or {})
        if not when:
            raise ValueError(f"climate_profiles.{key}: missing when")
        has_zones = "zones" in block
        has_offset = block.get("from") == "default" or "offset_c" in block
        if has_zones and has_offset:
            raise ValueError(f"climate_profiles.{key}: hold and offset together")
        if has_zones:
            zones = dict(block.get("zones") or {})
            if not zones:
                raise ValueError(f"climate_profiles.{key}: empty zones")
            out.append(
                ClimateProfileSpec(
                    key=str(key),
                    mode=mode,
                    priority=priority,
                    when=when,
                    kind="hold",
                    zones=zones,
                    for_minutes=int(when.get("for_minutes") or 1),
                )
            )
            continue
        if not has_offset:
            raise ValueError(f"climate_profiles.{key}: need zones or from:default")
        if block.get("from") != "default":
            raise ValueError(f"climate_profiles.{key}: from must be default")
        offset = float(block["offset_c"])
        if offset >= 0:
            raise ValueError(f"climate_profiles.{key}: offset_c must be negative")
        entities = [str(e) for e in (block.get("entities") or [])]
        if not entities:
            raise ValueError(f"climate_profiles.{key}: empty entities")
        for_minutes = int(when.get("for_minutes") or block.get("for_minutes") or 1)
        if for_minutes < 1:
            raise ValueError(f"climate_profiles.{key}: for_minutes must be >= 1")
        out.append(
            ClimateProfileSpec(
                key=str(key),
                mode=mode,
                priority=priority,
                when=when,
                kind="offset",
                zones={},
                offset_c=offset,
                entities=entities,
                for_minutes=for_minutes,
            )
        )
    return out


def schema_findings(cfg: ScheduleConfig) -> List[str]:
    """Validate climate_profiles schema.

    Args:
        cfg: Config.
    Returns:
        Error messages.
    """
    if not cfg.climate_profiles:
        return []
    try:
        specs = parse_climate_profiles(cfg)
    except ValueError as exc:
        return [str(exc)]
    errs: List[str] = []
    priorities = [s.priority for s in specs]
    if len(set(priorities)) != len(priorities):
        errs.append("climate_profiles: duplicate priority")
    off = [s for s in specs if str(s.when.get("heating_season")) == "off"]
    if len(off) != 1:
        errs.append("climate_profiles: need exactly one heating_season off profile")
    elif any(s.priority > off[0].priority for s in specs):
        errs.append("climate_profiles: off season must have highest priority")
    for spec in specs:
        season = str(spec.when.get("heating_season") or "")
        if season not in ("on", "off"):
            errs.append(f"climate_profiles.{spec.key}: when.heating_season must be on/off")
        if season == "on" and spec.when.get("outdoor_at_or_below_c") is None:
            errs.append(f"climate_profiles.{spec.key}: missing outdoor_at_or_below_c")
        if season == "off" and spec.when.get("outdoor_at_or_below_c") is not None:
            errs.append(f"climate_profiles.{spec.key}: off season cannot set outdoor")
        if spec.kind == "hold":
            for key, zone in spec.zones.items():
                ents = expand_schedule_key(cfg, key)
                if not ents:
                    errs.append(f"climate_profiles.{spec.key}: unknown {key}")
                if not isinstance(zone, dict) or zone.get("temp") is None:
                    errs.append(f"climate_profiles.{spec.key}.{key}: need temp")
                else:
                    try:
                        floor = lowest_default_temp(cfg, key)
                    except Exception as exc:
                        errs.append(f"climate_profiles.{spec.key}.{key}: {exc}")
                        continue
                    if float(zone["temp"]) > floor:
                        errs.append(
                            f"climate_profiles.{spec.key}.{key}: "
                            f"hold {zone['temp']} above lowest Default {floor}"
                        )
        else:
            for key in spec.entities or []:
                if key not in cfg.schedules:
                    errs.append(f"climate_profiles.{spec.key}: unknown entity {key}")
                if not expand_schedule_key(cfg, key):
                    errs.append(f"climate_profiles.{spec.key}: empty expand {key}")
    return errs


def lowest_default_temp(cfg: ScheduleConfig, key: str) -> float:
    """Lowest temperature node on Default for a schedule key.

    Args:
        cfg: Config.
        key: Schedule key.
    Returns:
        Lowest temp.
    """
    temps: List[float] = []
    for day in DAYS:
        for node in resolve_day_nodes(cfg, key, day):
            if node.temp is not None:
                temps.append(float(node.temp))
    if not temps:
        raise ValueError(f"no Default temps for {key}")
    return min(temps)


def hold_nodes(zone: Dict[str, Any], temp_step: float) -> List[ResolvedNode]:
    """Build an all-day hold node list.

    Args:
        zone: {temp, hvac_mode?}.
        temp_step: Snap step.
    Returns:
        One 00:00 node.
    """
    temp = _snap_temp(float(zone["temp"]), temp_step)
    return [
        ResolvedNode(
            minutes=0,
            clock="00:00",
            source="hold",
            temp=temp,
            hvac_mode=zone.get("hvac_mode"),
            preset_mode=zone.get("preset_mode"),
        )
    ]


def offset_nodes(
    cfg: ScheduleConfig, key: str, day: str, offset_c: float
) -> List[ResolvedNode]:
    """Offset Default nodes for one key and day.

    Args:
        cfg: Config.
        key: Schedule key.
        day: mon..sun.
        offset_c: Negative offset.
    Returns:
        Offset nodes.
    """
    sched = cfg.schedules.get(key) or {}
    step = float(sched.get("temp_step") or 0.5)
    out: List[ResolvedNode] = []
    for node in resolve_day_nodes(cfg, key, day):
        temp = node.temp
        if temp is not None:
            temp = _snap_temp(float(temp) + offset_c, step)
        out.append(
            ResolvedNode(
                minutes=node.minutes,
                clock=node.clock,
                source=node.source,
                temp=temp,
                hvac_mode=node.hvac_mode,
                preset_mode=node.preset_mode,
                fan_mode=node.fan_mode,
                swing_mode=node.swing_mode,
                is_end_setback=node.is_end_setback,
            )
        )
    return out


def resolve_climate_profile_day(
    cfg: ScheduleConfig, profile_key: str, entity_key: str, day: str
) -> List[ResolvedNode]:
    """Resolve one climate profile day for show/validate.

    Args:
        cfg: Config.
        profile_key: climate_profiles key.
        entity_key: Schedule key.
        day: mon..sun.
    Returns:
        Resolved nodes.
    """
    specs = {s.key: s for s in parse_climate_profiles(cfg)}
    spec = specs.get(profile_key)
    if spec is None:
        raise KeyError(f"unknown climate profile {profile_key}")
    if spec.kind == "hold":
        if entity_key not in spec.zones:
            raise KeyError(f"{profile_key} has no zone {entity_key}")
        step = float((cfg.schedules.get(entity_key) or {}).get("temp_step") or 0.5)
        return hold_nodes(spec.zones[entity_key], step)
    if entity_key not in (spec.entities or []):
        raise KeyError(f"{profile_key} has no entity {entity_key}")
    return offset_nodes(cfg, entity_key, day, float(spec.offset_c))


def climate_profile_keys(cfg: ScheduleConfig, profile_key: str) -> List[str]:
    """Schedule keys owned by a climate profile.

    Args:
        cfg: Config.
        profile_key: Profile key.
    Returns:
        Keys.
    """
    specs = {s.key: s for s in parse_climate_profiles(cfg)}
    spec = specs[profile_key]
    if spec.kind == "hold":
        return list(spec.zones.keys())
    return list(spec.entities or [])


def choose_mode(
    specs: Sequence[ClimateProfileSpec],
    *,
    heating_season: str,
    outdoor_c: Optional[float],
) -> str:
    """Pick mode name from current states by priority.

    Args:
        specs: Profile specs.
        heating_season: on/off.
        outdoor_c: Outdoor temperature or None.
    Returns:
        Mode name or Default.
    """
    ordered = sorted(specs, key=lambda s: s.priority, reverse=True)
    for spec in ordered:
        want = str(spec.when.get("heating_season"))
        if want != heating_season:
            continue
        if want == "off":
            return spec.mode
        thr = float(spec.when["outdoor_at_or_below_c"])
        if outdoor_c is not None and outdoor_c <= thr:
            return spec.mode
    return "Default"


def outdoor_thresholds(specs: Sequence[ClimateProfileSpec]) -> List[float]:
    """Distinct outdoor thresholds for triggers.

    Args:
        specs: Profile specs.
    Returns:
        Sorted thresholds ascending.
    """
    values = []
    for spec in specs:
        if spec.when.get("outdoor_at_or_below_c") is not None:
            values.append(float(spec.when["outdoor_at_or_below_c"]))
    return sorted(set(values))


def velair_zone_payload(
    cfg: ScheduleConfig, spec: ClimateProfileSpec
) -> Dict[str, Any]:
    """Build Velair set_profile zones mapping.

    Args:
        cfg: Config.
        spec: Profile spec.
    Returns:
        entity_id -> zone behavior.
    """
    zones: Dict[str, Any] = {}
    if spec.kind == "hold":
        for key, zone in spec.zones.items():
            step = float((cfg.schedules.get(key) or {}).get("temp_step") or 0.5)
            nodes = hold_nodes(zone, step)
            blocks = [node_to_block(n) for n in nodes_to_cs_payload(nodes)]
            schedule = {DAY_NAME[d]: list(blocks) for d in DAYS}
            for ent in expand_schedule_key(cfg, key):
                zones[ent] = {
                    "behavior": "schedule",
                    "day_layout_key": "all",
                    "schedule": schedule,
                    "template_links": {},
                }
        return zones

    for key in spec.entities or []:
        sched = cfg.schedules.get(key) or {}
        mode = sched.get("mode") or "5/2"
        schedule: Dict[str, List[Dict[str, Any]]] = {}
        if mode == "5/2":
            weekday = [
                node_to_block(n)
                for n in nodes_to_cs_payload(
                    offset_nodes(cfg, key, "mon", float(spec.offset_c))
                )
            ]
            weekend = [
                node_to_block(n)
                for n in nodes_to_cs_payload(
                    offset_nodes(cfg, key, "sat", float(spec.offset_c))
                )
            ]
            for d in ("monday", "tuesday", "wednesday", "thursday", "friday"):
                schedule[d] = list(weekday)
            for d in ("saturday", "sunday"):
                schedule[d] = list(weekend)
            layout = "weekdays_weekend"
        elif mode == "all_days":
            blocks = [
                node_to_block(n)
                for n in nodes_to_cs_payload(
                    offset_nodes(cfg, key, "mon", float(spec.offset_c))
                )
            ]
            schedule = {DAY_NAME[d]: list(blocks) for d in DAYS}
            layout = "all"
        else:
            for day in DAYS:
                schedule[DAY_NAME[day]] = [
                    node_to_block(n)
                    for n in nodes_to_cs_payload(
                        offset_nodes(cfg, key, day, float(spec.offset_c))
                    )
                ]
            layout = "individual"
        for ent in expand_schedule_key(cfg, key):
            zones[ent] = {
                "behavior": "schedule",
                "day_layout_key": layout,
                "schedule": schedule,
                "template_links": {},
            }
    return zones


def set_profile_body(cfg: ScheduleConfig, spec: ClimateProfileSpec) -> Dict[str, Any]:
    """Body for velair/set_profile.

    Args:
        cfg: Config.
        spec: Profile spec.
    Returns:
        Profile payload.
    """
    return {
        "key": spec.key,
        "name": spec.mode,
        "zones": velair_zone_payload(cfg, spec),
    }


def set_mode_body(spec: ClimateProfileSpec) -> Dict[str, Any]:
    """Body for velair/set_mode.

    Args:
        spec: Profile spec.
    Returns:
        Mode payload.
    """
    return {"key": spec.key, "name": spec.mode, "profile_ids": [spec.key]}


FORECAST_DIRECTIONS = frozenset({"early_only", "forecast_only"})
MAX_OUTDOOR_SENSORS = 6


@dataclass(frozen=True)
class OutdoorSensor:
    """One outdoor temperature sensor with optional sun correction.

    Attributes:
        entity: Sensor entity id.
        sun_exposed: Apply sun bias while the sun is up.
        sun_bias_c: K subtracted while exposed.
        sun_min_elevation_deg: Elevation above which sun counts as up.
        note: Optional human note.
        is_primary: True for automations.season_select.outdoor.
    """

    entity: str
    sun_exposed: bool = False
    sun_bias_c: float = 0.0
    sun_min_elevation_deg: float = 5.0
    note: str = ""
    is_primary: bool = False


@dataclass(frozen=True)
class ForecastSettings:
    """Normalized season_select.forecast block.

    Attributes:
        entity: weather.* entity.
        direction: early_only or forecast_only.
        strength: Level name.
        lookahead_h: Hourly items to scan.
        margin_c: Threshold margin K.
    """

    entity: str
    direction: str
    strength: str
    lookahead_h: int
    margin_c: float


def _jinja_str(value: str) -> str:
    """Escape a string for use inside a Jinja single-quoted literal.

    Args:
        value: Raw string.
    Returns:
        Escaped string.
    """
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _fmt_num(value: float) -> str:
    """Format a number for Jinja literals (one decimal when needed).

    Args:
        value: Number.
    Returns:
        Literal text.
    """
    if float(value).is_integer():
        return f"{int(value)}.0"
    return f"{float(value):.1f}"


def outdoor_sensors(auto: Dict[str, Any]) -> List[OutdoorSensor]:
    """Parse outdoor sensors (primary first).

    Args:
        auto: season_select automation block.
    Returns:
        Sensor list; always includes the primary outdoor entity.
    """
    primary = str(auto.get("outdoor") or "")
    raw = auto.get("outdoor_sensors") or {}
    if not isinstance(raw, dict):
        raw = {}
    out: List[OutdoorSensor] = []
    seen = set()

    def _one(eid: str, block: Any, *, is_primary: bool) -> OutdoorSensor:
        cfg = block if isinstance(block, dict) else {}
        exposed = bool(cfg.get("sun_exposed") or False)
        return OutdoorSensor(
            entity=eid,
            sun_exposed=exposed,
            sun_bias_c=float(cfg.get("sun_bias_c") or 0.0),
            sun_min_elevation_deg=float(cfg.get("sun_min_elevation_deg") or 5.0),
            note=str(cfg.get("note") or ""),
            is_primary=is_primary,
        )

    if primary:
        out.append(_one(primary, raw.get(primary), is_primary=True))
        seen.add(primary)
    for eid, block in raw.items():
        key = str(eid)
        if key in seen:
            continue
        out.append(_one(key, block, is_primary=False))
        seen.add(key)
    return out


def outdoor_schema_findings(auto: Dict[str, Any]) -> List[str]:
    """Validate outdoor_sensors / sun_entity on a season_select block.

    Args:
        auto: Automation mapping.
    Returns:
        Error strings.
    """
    errors: List[str] = []
    primary = str(auto.get("outdoor") or "")
    raw = auto.get("outdoor_sensors")
    if raw is None:
        return []
    if not isinstance(raw, dict):
        return ["outdoor_sensors must be a mapping"]
    if len(raw) > MAX_OUTDOOR_SENSORS:
        errors.append(f"outdoor_sensors: at most {MAX_OUTDOOR_SENSORS} sensors")
    allowed = {"sun_exposed", "sun_bias_c", "sun_min_elevation_deg", "note"}
    any_exposed = False
    for eid, block in raw.items():
        key = str(eid)
        if not key.startswith("sensor."):
            errors.append(f"outdoor_sensors.{key}: must start with sensor.")
        if not isinstance(block, dict):
            errors.append(f"outdoor_sensors.{key}: must be a mapping")
            continue
        for field in block:
            if str(field) not in allowed:
                errors.append(
                    f"outdoor_sensors.{key}: unknown field {field!r}; "
                    f"allowed {sorted(allowed)}"
                )
        exposed = bool(block.get("sun_exposed") or False)
        if exposed:
            any_exposed = True
            if block.get("sun_bias_c") is None:
                errors.append(f"outdoor_sensors.{key}: sun_exposed needs sun_bias_c")
            else:
                try:
                    bias = float(block["sun_bias_c"])
                except (TypeError, ValueError):
                    errors.append(f"outdoor_sensors.{key}: sun_bias_c must be numeric")
                    bias = 0.0
                if bias < 0 or bias > 10:
                    errors.append(f"outdoor_sensors.{key}: sun_bias_c must be 0..10")
            if block.get("sun_min_elevation_deg") is None:
                errors.append(
                    f"outdoor_sensors.{key}: sun_exposed needs sun_min_elevation_deg"
                )
            else:
                try:
                    elev = float(block["sun_min_elevation_deg"])
                except (TypeError, ValueError):
                    errors.append(
                        f"outdoor_sensors.{key}: sun_min_elevation_deg must be numeric"
                    )
                    elev = 0.0
                if elev < 0 or elev > 30:
                    errors.append(
                        f"outdoor_sensors.{key}: sun_min_elevation_deg must be 0..30"
                    )
    sun = auto.get("sun_entity")
    if any_exposed:
        if not sun:
            errors.append("sun_entity required when any outdoor sensor is sun_exposed")
        elif not str(sun).startswith("sun."):
            errors.append(f"sun_entity must start with sun.; got {sun!r}")
    elif sun is not None and not str(sun).startswith("sun."):
        errors.append(f"sun_entity must start with sun.; got {sun!r}")
    return errors


def _sensor_reading_expr(sensor: OutdoorSensor, sun_entity: str) -> str:
    """Jinja for one corrected outdoor reading.

    Args:
        sensor: Sensor spec.
        sun_entity: sun.* entity id.
    Returns:
        Expression without braces.
    """
    base = f"states('{_jinja_str(sensor.entity)}') | float(999)"
    if not sensor.sun_exposed:
        return f"({base})"
    elev = f"(state_attr('{_jinja_str(sun_entity)}', 'elevation') | float(-90))"
    bias = _fmt_num(sensor.sun_bias_c)
    min_el = _fmt_num(sensor.sun_min_elevation_deg)
    return f"(({base}) - ({bias} if {elev} > {min_el} else 0.0))"


def outdoor_expr(auto: Dict[str, Any]) -> str:
    """Jinja expression for the effective outdoor temperature.

    Args:
        auto: season_select automation block.
    Returns:
        Expression without braces. Plain primary-only matches today's form.
    """
    sensors = outdoor_sensors(auto)
    primary = str(auto.get("outdoor") or "")
    if (
        len(sensors) == 1
        and sensors[0].entity == primary
        and not sensors[0].sun_exposed
    ):
        return f"states('{_jinja_str(primary)}') | float(999)"
    sun = str(auto.get("sun_entity") or "sun.sun")
    parts = [_sensor_reading_expr(s, sun) for s in sensors]
    if len(parts) == 1:
        return parts[0]
    return f"([{', '.join(parts)}] | min)"


def outdoor_trigger_entity(auto: Dict[str, Any]) -> Any:
    """entity_id value for the outdoor state trigger.

    Args:
        auto: Automation block.
    Returns:
        String when only the primary is used; list when extras exist.
    """
    sensors = outdoor_sensors(auto)
    primary = str(auto.get("outdoor") or "")
    ids = [s.entity for s in sensors]
    if len(ids) == 1 and ids[0] == primary:
        return primary
    return ids


def effective_outdoor_c(
    readings: Mapping[str, Optional[float]],
    sun_elevation: Optional[float],
    sensors: Sequence[OutdoorSensor],
) -> Optional[float]:
    """Python mirror of outdoor_expr for forecast-check.

    Args:
        readings: entity -> temperature or None if unavailable.
        sun_elevation: Current sun elevation degrees, or None.
        sensors: Parsed sensors.
    Returns:
        Effective outdoor C, or None when all unavailable.
    """
    elev = -90.0 if sun_elevation is None else float(sun_elevation)
    vals: List[float] = []
    for sensor in sensors:
        raw = readings.get(sensor.entity)
        if raw is None:
            continue
        val = float(raw)
        if sensor.sun_exposed and elev > float(sensor.sun_min_elevation_deg):
            val -= float(sensor.sun_bias_c)
        vals.append(val)
    if not vals:
        return None
    return min(vals)


def _normalize_strength_levels(raw_levels: Any) -> Dict[str, Any]:
    """Normalize strength_levels keys (YAML may parse off as False).

    Args:
        raw_levels: Mapping or other.
    Returns:
        Name -> level mapping.
    """
    if not isinstance(raw_levels, dict):
        return {}
    out: Dict[str, Any] = {}
    for name, level in raw_levels.items():
        key = "off" if name is False or str(name) == "False" else str(name)
        out[key] = level
    return out


def forecast_settings(auto: Dict[str, Any]) -> Optional[ForecastSettings]:
    """Normalize season_select.forecast or return None when off/absent.

    Args:
        auto: Automation block.
    Returns:
        Settings or None.
    """
    raw = auto.get("forecast")
    if raw is None or not isinstance(raw, dict):
        return None
    strength = str(raw.get("strength") or "off").strip()
    if strength in ("off", "False"):
        return None
    levels = _normalize_strength_levels(raw.get("strength_levels"))
    level = levels.get(strength)
    if not isinstance(level, dict):
        return None
    lookahead = int(level.get("lookahead_h") or 0)
    if lookahead <= 0:
        return None
    return ForecastSettings(
        entity=str(raw.get("entity") or ""),
        direction=str(raw.get("direction") or "early_only"),
        strength=strength,
        lookahead_h=lookahead,
        margin_c=float(level.get("margin_c") or 0.0),
    )


def forecast_schema_findings(auto: Dict[str, Any]) -> List[str]:
    """Validate season_select.forecast block.

    Args:
        auto: Automation mapping.
    Returns:
        Error strings.
    """
    raw = auto.get("forecast")
    if raw is None:
        return []
    if not isinstance(raw, dict):
        return ["forecast must be a mapping"]
    errors: List[str] = []
    allowed = {"entity", "direction", "strength", "strength_levels"}
    for key in raw:
        if str(key) not in allowed:
            errors.append(f"forecast: unknown key {key!r}; allowed {sorted(allowed)}")
    strength = str(raw.get("strength") or "off").strip()
    levels = _normalize_strength_levels(raw.get("strength_levels"))
    if strength in ("off", "False"):
        return errors
    entity = str(raw.get("entity") or "")
    if not entity.startswith("weather."):
        errors.append(f"forecast.entity must start with weather.; got {entity!r}")
    direction = str(raw.get("direction") or "")
    if direction not in FORECAST_DIRECTIONS:
        errors.append(
            f"forecast.direction must be one of {sorted(FORECAST_DIRECTIONS)}; "
            f"got {direction!r}"
        )
    if not levels:
        errors.append("forecast.strength_levels required when strength is not off")
        return errors
    if strength not in levels:
        errors.append(f"forecast.strength {strength!r} missing from strength_levels")
    for name, level in levels.items():
        if not isinstance(level, dict):
            errors.append(f"forecast.strength_levels.{name}: must be a mapping")
            continue
        for field in level:
            if str(field) not in {"lookahead_h", "margin_c"}:
                errors.append(
                    f"forecast.strength_levels.{name}: unknown field {field!r}"
                )
        if name == "off":
            continue
        try:
            lookahead = int(level.get("lookahead_h"))
        except (TypeError, ValueError):
            errors.append(
                f"forecast.strength_levels.{name}: lookahead_h must be int 1..24"
            )
            lookahead = -1
        if lookahead != -1 and not 1 <= lookahead <= 24:
            errors.append(
                f"forecast.strength_levels.{name}: lookahead_h must be 1..24"
            )
        try:
            margin = float(level.get("margin_c"))
        except (TypeError, ValueError):
            errors.append(
                f"forecast.strength_levels.{name}: margin_c must be numeric 0..3"
            )
            margin = -1.0
        if margin != -1.0 and not 0 <= margin <= 3:
            errors.append(f"forecast.strength_levels.{name}: margin_c must be 0..3")
    return errors


def forecast_fmin(
    temps: Sequence[Optional[float]], lookahead_h: int
) -> Optional[float]:
    """Minimum of the first lookahead_h temperatures.

    Args:
        temps: Hourly temperatures (None skipped).
        lookahead_h: How many items to consider.
    Returns:
        Min C or None when empty.
    """
    values = [
        float(t)
        for t in list(temps)[: max(0, int(lookahead_h))]
        if t is not None
    ]
    if not values:
        return None
    return min(values)


def _outdoor_thr(spec: ClimateProfileSpec) -> Optional[float]:
    """Outdoor at-or-below threshold for a profile, if any.

    Args:
        spec: Profile spec.
    Returns:
        Threshold C or None.
    """
    raw = spec.when.get("outdoor_at_or_below_c")
    if raw is None:
        return None
    return float(raw)


def _stable_trigger_id(spec: ClimateProfileSpec) -> str:
    """Template trigger id for a profile outdoor wait.

    Args:
        spec: Profile spec.
    Returns:
        Trigger id.
    """
    return f"{spec.key}_stable"


def _duration_gate_expr(
    spec: ClimateProfileSpec, outdoor_specs: Sequence[ClimateProfileSpec]
) -> str:
    """Duration-gate expression without braces.

    Args:
        spec: Profile being considered.
        outdoor_specs: All outdoor-threshold profiles.
    Returns:
        Jinja expression.
    """
    thr = _outdoor_thr(spec)
    assert thr is not None
    own_id = _stable_trigger_id(spec)
    colder = [o for o in outdoor_specs if (_outdoor_thr(o) or 999) < thr]
    parts = [
        f"trigger.id == '{_jinja_str(own_id)}'",
        f"states('select.velair_mode') == '{_jinja_str(spec.mode)}'",
    ]
    if colder:
        modes = ", ".join(f"'{_jinja_str(o.mode)}'" for o in colder)
        ids = ", ".join(f"'{_jinja_str(_stable_trigger_id(o))}'" for o in colder)
        parts.append(f"states('select.velair_mode') in [{modes}]")
        parts.append(f"trigger.id in [{ids}]")
    return " or ".join(parts)


def _duration_gate_template(
    spec: ClimateProfileSpec, outdoor_specs: Sequence[ClimateProfileSpec]
) -> str:
    """Jinja for first-entry wait, stay, or step-down from a colder band.

    Args:
        spec: Profile being considered.
        outdoor_specs: All outdoor-threshold profiles.
    Returns:
        Template expression wrapped in {{ }}.
    """
    return "{{ " + _duration_gate_expr(spec, outdoor_specs) + " }}"


def _fmin_variable_template(settings: ForecastSettings) -> str:
    """Jinja that sets fmin from weather.get_forecasts response.

    Args:
        settings: Forecast settings.
    Returns:
        Template string.
    """
    entity = _jinja_str(settings.entity)
    n = int(settings.lookahead_h)
    return (
        f"{{% set e = '{entity}' %}}"
        "{% set items = fc[e].forecast "
        "if fc is defined and fc is mapping and e in fc else [] %}"
        f"{{% set t = items[:{n}] | map(attribute='temperature') | list %}}"
        "{{ (t | min) if t | length > 0 else none }}"
    )


def _band_condition_template(
    *,
    outdoor_expr_text: str,
    thr: float,
    gate_expr: str,
    settings: Optional[ForecastSettings],
) -> str:
    """Cold-band outdoor condition template.

    Args:
        outdoor_expr_text: Effective outdoor Jinja expr.
        thr: Band threshold C.
        gate_expr: Duration gate expression.
        settings: Forecast settings or None.
    Returns:
        Wrapped template.
    """
    thr_txt = _fmt_num(thr)
    measured = f"({outdoor_expr_text}) <= {thr_txt} and ({gate_expr})"
    if settings is None:
        return "{{ " + measured + " }}"
    hit = f"fmin is number and fmin <= {_fmt_num(thr + settings.margin_c)}"
    if settings.direction == "forecast_only":
        return "{{ " + f"({hit}) if fmin is number else ({measured})" + " }}"
    return "{{ " + f"({measured}) or ({hit})" + " }}"


def season_select_automation(
    cfg: ScheduleConfig, auto: Dict[str, Any]
) -> Dict[str, Any]:
    """Build season_select automation for every climate_profiles mode.

    Always re-evaluates (season/outdoor/poll) and pick by priority. Each
    outdoor band waits its own for_minutes via a {key}_stable template
    trigger before first entry; warmer step-down skips a new wait.
    Optional outdoor_sensors and forecast blocks adjust the outdoor
    expression and Cold choose conditions.

    Args:
        cfg: Config.
        auto: Automation block.
    Returns:
        HA automation mapping.
    """
    specs = parse_climate_profiles(cfg)
    season = str(auto["heating_season"])
    outdoor_specs = [s for s in specs if _outdoor_thr(s) is not None]
    out_expr = outdoor_expr(auto)
    outdoor_entity = outdoor_trigger_entity(auto)
    settings = forecast_settings(auto)

    triggers: List[Dict[str, Any]] = [
        {
            "trigger": "state",
            "entity_id": season,
            "for": {"hours": 0, "minutes": 1, "seconds": 0},
        },
        {
            "trigger": "state",
            "entity_id": outdoor_entity,
            "id": "outdoor",
        },
        {
            "trigger": "time_pattern",
            "minutes": "/15",
            "id": "poll",
        },
    ]
    for spec in outdoor_specs:
        thr = _outdoor_thr(spec)
        assert thr is not None
        triggers.append(
            {
                "trigger": "template",
                "id": _stable_trigger_id(spec),
                "value_template": (
                    "{{ " + out_expr + " <= " + _fmt_num(thr) + " }}"
                ),
                "for": {
                    "hours": 0,
                    "minutes": int(spec.for_minutes),
                    "seconds": 0,
                },
            }
        )

    choose: List[Dict[str, Any]] = []
    for spec in sorted(specs, key=lambda s: s.priority, reverse=True):
        conditions: List[Dict[str, Any]] = [
            {
                "condition": "state",
                "entity_id": season,
                "state": str(spec.when["heating_season"]),
            }
        ]
        thr = _outdoor_thr(spec)
        if thr is not None:
            gate = _duration_gate_expr(spec, outdoor_specs)
            if settings is None:
                conditions.append(
                    {
                        "condition": "template",
                        "value_template": (
                            "{{ " + out_expr + " <= " + _fmt_num(thr) + " }}"
                        ),
                    }
                )
                conditions.append(
                    {
                        "condition": "template",
                        "value_template": "{{ " + gate + " }}",
                    }
                )
            else:
                conditions.append(
                    {
                        "condition": "template",
                        "value_template": _band_condition_template(
                            outdoor_expr_text=out_expr,
                            thr=thr,
                            gate_expr=gate,
                            settings=settings,
                        ),
                    }
                )
        choose.append(
            {
                "conditions": conditions,
                "sequence": [
                    {
                        "action": "select.select_option",
                        "target": {"entity_id": "select.velair_mode"},
                        "data": {"option": spec.mode},
                    }
                ],
            }
        )

    actions: List[Dict[str, Any]] = []
    if settings is not None:
        actions.append(
            {
                "action": "weather.get_forecasts",
                "data": {"type": "hourly"},
                "target": {"entity_id": settings.entity},
                "response_variable": "fc",
                "continue_on_error": True,
            }
        )
        actions.append(
            {
                "variables": {
                    "fmin": _fmin_variable_template(settings),
                }
            }
        )
    actions.append(
        {
            "choose": choose,
            "default": [
                {
                    "action": "select.select_option",
                    "target": {"entity_id": "select.velair_mode"},
                    "data": {"option": "Default"},
                }
            ],
        }
    )

    return {
        "id": str(auto.get("id") or SEASON_SELECT_ID),
        "alias": auto.get("alias") or "Velair season profile select",
        "mode": "queued",
        "max": 10,
        "triggers": triggers,
        "conditions": [],
        "actions": actions,
    }


def protected_ids() -> frozenset:
    """Automation ids this tool must never overwrite for season_select.

    Returns:
        Id set.
    """
    return PROTECTED_AUTOMATION_IDS
