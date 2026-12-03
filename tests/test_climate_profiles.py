"""Climate profile derivation, priority, and schema tests."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from lib.climate_profiles import (
    choose_mode,
    expand_schedule_key,
    offset_nodes,
    parse_climate_profiles,
    resolve_climate_profile_day,
    schema_findings,
    season_select_automation,
    set_profile_body,
)
from lib.config import ScheduleConfig, load_config
from lib.lint import validate
from lib.resolve import resolve_day_nodes

ROOT = Path(__file__).resolve().parents[1]


_SEASON_SELECT = {
    "type": "season_select",
    "id": "velair_season_select",
    "alias": "Velair season profile select",
    "heating_season": "binary_sensor.heating_season",
    "outdoor": "sensor.outdoor_temperature",
    "labels": ["heating"],
}

# Synthetic offset profile keeps offset coverage after cold became a hold.
_OFFSET_COLD = {
    "mode": "Cold offset",
    "priority": 40,
    "when": {
        "heating_season": "on",
        "outdoor_at_or_below_c": -20,
        "for_minutes": 30,
    },
    "from": "default",
    "offset_c": -1,
    "entities": [
        "climate.hc2",
        "climate.hc3",
        "climate.hc4",
        "group:Kids",
    ],
}


@pytest.fixture
def cfg() -> ScheduleConfig:
    """Loaded schedule.yaml with climate_profiles forced on.

    Returns:
        ScheduleConfig.
    """
    loaded = load_config(ROOT / "schedule.yaml")
    raw_cp = dict(loaded.raw.get("climate_profiles") or {})
    raw_cp.pop("enabled", None)
    autos = dict(loaded.automations)
    # Force the plain measured-only block so forecast/sun fixtures stay local.
    autos["season_select"] = dict(_SEASON_SELECT)
    base = _with_profiles(loaded, raw_cp)
    return ScheduleConfig(
        path=base.path,
        raw=base.raw,
        version=base.version,
        context=base.context,
        specifiers=base.specifiers,
        rules=base.rules,
        reviews=base.reviews,
        schedules=base.schedules,
        profiles=base.profiles,
        climate_profiles=base.climate_profiles,
        groups=base.groups,
        automations=autos,
        legacy_disable=base.legacy_disable,
        backup=base.backup,
        collect=base.collect,
        scheduler=base.scheduler,
        expectations=base.expectations,
    )


def _with_profiles(cfg: ScheduleConfig, climate_profiles: dict) -> ScheduleConfig:
    """Clone config with replaced climate_profiles.

    Args:
        cfg: Base config.
        climate_profiles: New profiles mapping.
    Returns:
        ScheduleConfig.
    """
    return ScheduleConfig(
        path=cfg.path,
        raw=cfg.raw,
        version=1,
        context=cfg.context,
        specifiers=cfg.specifiers,
        rules=cfg.rules,
        reviews=cfg.reviews,
        schedules=cfg.schedules,
        profiles=cfg.profiles,
        climate_profiles=climate_profiles,
        groups=cfg.groups,
        automations=cfg.automations,
        legacy_disable=cfg.legacy_disable,
        backup=cfg.backup,
        collect=cfg.collect,
        scheduler=cfg.scheduler,
        expectations=cfg.expectations,
    )


def _with_offset_cold(cfg: ScheduleConfig) -> ScheduleConfig:
    """Config that also has a synthetic offset Cold profile.

    Args:
        cfg: Base config.
    Returns:
        ScheduleConfig with offset_cold.
    """
    profiles = copy.deepcopy(cfg.climate_profiles)
    profiles["offset_cold"] = copy.deepcopy(_OFFSET_COLD)
    return _with_profiles(cfg, profiles)


def test_cold_holds_hc1_only(cfg: ScheduleConfig) -> None:
    """Cold holds climate.hc1 at 10 C all day; other circuits stay Default."""
    nodes = resolve_climate_profile_day(cfg, "cold", "climate.hc1", "mon")
    assert len(nodes) == 1
    assert nodes[0].clock == "00:00"
    assert nodes[0].temp == 10.0
    assert nodes[0].hvac_mode == "heat"
    cold_spec = next(s for s in parse_climate_profiles(cfg) if s.key == "cold")
    assert list(cold_spec.zones.keys()) == ["climate.hc1"]
    with pytest.raises(KeyError):
        resolve_climate_profile_day(cfg, "cold", "climate.hc2", "mon")


def test_offset_snaps_and_skips_preset_only(cfg: ScheduleConfig) -> None:
    """Offset profile offsets temps, keeps clocks, leaves preset-only alone."""
    offset_cfg = _with_offset_cold(cfg)
    base = resolve_day_nodes(offset_cfg, "climate.hc2", "mon")
    cold = resolve_climate_profile_day(
        offset_cfg, "offset_cold", "climate.hc2", "mon"
    )
    assert [n.clock for n in cold] == [n.clock for n in base]
    for left, right in zip(base, cold):
        if left.temp is None:
            assert right.temp is None
            assert right.preset_mode == left.preset_mode
        else:
            assert right.temp == left.temp - 1.0
    cold_spec = next(
        s for s in parse_climate_profiles(offset_cfg) if s.key == "offset_cold"
    )
    assert "climate.hc1" not in (cold_spec.entities or [])


def test_hvac_preset_only_unchanged_on_offset(cfg: ScheduleConfig) -> None:
    """HVAC preset-only nodes stay without a forced temp."""
    base = resolve_day_nodes(cfg, "climate.hvac", "mon")
    out = offset_nodes(cfg, "climate.hvac", "mon", -1.0)
    for left, right in zip(base, out):
        if left.temp is None:
            assert right.temp is None
            assert right.preset_mode == left.preset_mode
        else:
            assert right.temp == left.temp - 1.0


def test_kids_expands_to_both_climates(cfg: ScheduleConfig) -> None:
    """group:Kids expands before Velair save on offset profiles."""
    assert expand_schedule_key(cfg, "group:Kids") == [
        "climate.heating_eh1",
        "climate.heating_eh2",
    ]
    offset_cfg = _with_offset_cold(cfg)
    body = set_profile_body(
        offset_cfg,
        next(s for s in parse_climate_profiles(offset_cfg) if s.key == "offset_cold"),
    )
    assert "climate.heating_eh1" in body["zones"]
    assert "climate.heating_eh2" in body["zones"]
    assert "group:Kids" not in body["zones"]
    assert "climate.hc1" not in body["zones"]


def test_cold_hold_body_only_hc1(cfg: ScheduleConfig) -> None:
    """Cold set_profile body contains only climate.hc1."""
    body = set_profile_body(
        cfg, next(s for s in parse_climate_profiles(cfg) if s.key == "cold")
    )
    assert list(body["zones"].keys()) == ["climate.hc1"]
    mon = body["zones"]["climate.hc1"]["schedule"]["monday"]
    assert len(mon) == 1
    assert mon[0]["temperature"] == 10.0


def test_off_season_hold_one_node(cfg: ScheduleConfig) -> None:
    """Off season is a single 00:00 hold."""
    nodes = resolve_climate_profile_day(cfg, "off_season", "climate.hc2", "mon")
    assert len(nodes) == 1
    assert nodes[0].clock == "00:00"
    assert nodes[0].temp == 15.5
    assert nodes[0].hvac_mode == "heat"


def test_hold_above_lowest_default_fails(cfg: ScheduleConfig) -> None:
    """Hold above the circuit floor is a schema error."""
    profiles = copy.deepcopy(cfg.climate_profiles)
    profiles["off_season"]["zones"]["climate.hc2"]["temp"] = 20
    msgs = schema_findings(_with_profiles(cfg, profiles))
    assert any("above lowest Default" in m for m in msgs)


def test_positive_offset_fails(cfg: ScheduleConfig) -> None:
    """Positive offset_c fails schema."""
    offset_cfg = _with_offset_cold(cfg)
    profiles = copy.deepcopy(offset_cfg.climate_profiles)
    profiles["offset_cold"]["offset_c"] = 1
    with pytest.raises(ValueError, match="negative"):
        parse_climate_profiles(_with_profiles(offset_cfg, profiles))


def test_two_off_season_profiles_fail(cfg: ScheduleConfig) -> None:
    """Exactly one heating_season off profile is required."""
    profiles = copy.deepcopy(cfg.climate_profiles)
    profiles["also_off"] = {
        "mode": "Also off",
        "priority": 90,
        "when": {"heating_season": "off"},
        "zones": {"climate.hc2": {"temp": 15.5, "hvac_mode": "heat"}},
    }
    msgs = schema_findings(_with_profiles(cfg, profiles))
    assert any("exactly one heating_season off" in m for m in msgs)


def test_reserved_mode_name_fails(cfg: ScheduleConfig) -> None:
    """Default mode name is rejected."""
    profiles = copy.deepcopy(cfg.climate_profiles)
    profiles["cold"]["mode"] = "Default"
    with pytest.raises(ValueError, match="reserved"):
        parse_climate_profiles(_with_profiles(cfg, profiles))


def test_choose_priority(cfg: ScheduleConfig) -> None:
    """Off season beats cold; cold beats Default at <= -5 C."""
    specs = parse_climate_profiles(cfg)
    assert choose_mode(specs, heating_season="off", outdoor_c=-30) == "Off season"
    assert choose_mode(specs, heating_season="on", outdoor_c=-5) == "Cold"
    assert choose_mode(specs, heating_season="on", outdoor_c=-5.1) == "Cold"
    assert choose_mode(specs, heating_season="on", outdoor_c=-4.9) == "Default"
    assert choose_mode(specs, heating_season="on", outdoor_c=5) == "Default"


def test_season_select_copies_profile_sensor(cfg: ScheduleConfig) -> None:
    """Picker mirrors sensor.velair_profile with no forecast variables."""
    auto = cfg.automations["season_select"]
    conf = season_select_automation(cfg, auto)
    triggers = conf["triggers"]
    assert conf["mode"] == "queued"
    assert any(
        t.get("trigger") == "state"
        and t.get("entity_id") == "sensor.velair_profile"
        and t.get("id") == "profile"
        for t in triggers
    )
    assert any(
        t.get("trigger") == "time_pattern" and t.get("id") == "poll" for t in triggers
    )
    assert not any(t.get("id") == "cold_stable" for t in triggers)
    assert not any(t.get("id") == "outdoor" for t in triggers)
    blob = str(conf["actions"])
    assert "weather.get_forecasts" not in blob
    assert "variables" not in blob
    assert "select.velair_mode" in blob
    assert "sensor.velair_profile" in blob


def test_colder_band_needs_higher_priority(cfg: ScheduleConfig) -> None:
    """A colder outdoor band below Cold priority is rejected."""
    profiles = copy.deepcopy(cfg.climate_profiles)
    profiles["polar"] = {
        "mode": "Polar",
        "priority": 40,
        "when": {
            "heating_season": "on",
            "outdoor_at_or_below_c": -20,
            "for_minutes": 60,
        },
        "zones": {"climate.hc1": {"temp": 15.5, "hvac_mode": "heat"}},
    }
    dual = _with_profiles(cfg, profiles)
    msgs = schema_findings(dual)
    assert any("colder band needs priority" in m for m in msgs)


def test_schedule_yaml_validates(cfg: ScheduleConfig) -> None:
    """House schedule with climate profiles validates."""
    findings = validate(cfg, strict=True)
    errors = [f for f in findings if f.severity == "error"]
    assert errors == [], "\n".join(f.format() for f in errors)


def test_season_select_ignores_forecast_block(cfg: ScheduleConfig) -> None:
    """Forecast yaml stays for notes; picker shape is unchanged."""
    auto = dict(cfg.automations["season_select"])
    plain = season_select_automation(cfg, auto)
    with_fc = dict(auto)
    with_fc["forecast"] = {
        "entity": "weather.forecast_home",
        "direction": "early_only",
        "strength": "medium",
        "strength_levels": {
            "off": {"lookahead_h": 0, "margin_c": 0},
            "medium": {"lookahead_h": 8, "margin_c": 1},
        },
    }
    assert season_select_automation(cfg, with_fc) == plain
    assert "weather.get_forecasts" not in str(plain)


def test_forecast_schema_errors(cfg: ScheduleConfig, tmp_path: Path) -> None:
    """Bad forecast values fail config_schema."""
    import copy

    import yaml

    from lib.config import load_config

    data = copy.deepcopy(cfg.raw)
    data["automations"]["season_select"]["forecast"] = {
        "entity": "sensor.outdoor_temperature",
        "direction": "both",
        "strength": "medium",
        "strength_levels": {"light": {"lookahead_h": 30, "margin_c": 4}},
    }
    path = tmp_path / "sched.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    loaded = load_config(path)
    text = "\n".join(f.format() for f in validate(loaded, strict=True))
    assert "weather." in text
    assert "direction" in text
