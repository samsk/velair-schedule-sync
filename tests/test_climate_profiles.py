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
    patch_nodes,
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

# Synthetic patch profile over Default hc3.
_PATCH_COLD = {
    "mode": "Cold patch",
    "priority": 45,
    "when": {
        "heating_season": "on",
        "outdoor_at_or_below_c": -15,
        "for_minutes": 30,
    },
    "zones": {"climate.hc1": {"temp": 10, "hvac_mode": "heat"}},
    "patch": {
        "climate.hc3": {
            "weekday": {
                "disable": [{"from": "LT+1:00", "to": "LT+6:00"}],
                "override": [{"time": "midday.start", "temp": 21.5}],
            },
            "weekend": {
                "disable": [
                    {
                        "from": "LT_weekend_morning.start",
                        "to": "LT_weekend_morning+4:00",
                    },
                    {"time": "midday.end"},
                    {"time": "LT_weekend_afternoon.start"},
                ],
                "override": [{"time": "midday.start", "temp": 21.5}],
            },
        }
    },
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


def test_cold_hold_hc1_patch_hc2_hc3(cfg: ScheduleConfig) -> None:
    """Cold holds hc1 at 10 C and patches hc2/hc3."""
    nodes = resolve_climate_profile_day(cfg, "cold", "climate.hc1", "mon")
    assert len(nodes) == 1
    assert nodes[0].clock == "00:00"
    assert nodes[0].temp == 10.0
    assert nodes[0].hvac_mode == "heat"
    cold_spec = next(s for s in parse_climate_profiles(cfg) if s.key == "cold")
    assert cold_spec.kind == "hybrid"
    assert list(cold_spec.zones.keys()) == ["climate.hc1"]
    assert list(cold_spec.patch.keys()) == ["climate.hc2", "climate.hc3"]
    assert not cold_spec.entities
    cold_hc2 = resolve_climate_profile_day(cfg, "cold", "climate.hc2", "mon")
    assert [(n.clock, n.temp) for n in cold_hc2] == [
        ("00:00", 20.0),
        ("02:00", 20.5),
        ("11:00", 21.5),
        ("15:00", 20.5),
        ("22:00", 20.0),
    ]
    cold_hc3 = resolve_climate_profile_day(cfg, "cold", "climate.hc3", "mon")
    assert [(n.clock, n.temp) for n in cold_hc3] == [
        ("02:00", 20.5),
        ("04:00", 21.0),
        ("05:00", 21.5),
        ("06:00", 20.5),
        ("10:00", 21.5),
        ("17:00", 15.5),
    ]
    cold_sat = resolve_climate_profile_day(cfg, "cold", "climate.hc3", "sat")
    assert [(n.clock, n.temp) for n in cold_sat] == [
        ("00:00", 15.5),
        ("04:00", 20.5),
        ("06:30", 21.5),
        ("08:15", 20.5),
        ("10:00", 21.5),
        ("18:00", 15.5),
    ]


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


def test_cold_hybrid_body_hc1_hc2_hc3(cfg: ScheduleConfig) -> None:
    """Cold set_profile body has hc1 hold plus hc2/hc3 patched weeks."""
    body = set_profile_body(
        cfg, next(s for s in parse_climate_profiles(cfg) if s.key == "cold")
    )
    assert set(body["zones"].keys()) == {"climate.hc1", "climate.hc2", "climate.hc3"}
    mon = body["zones"]["climate.hc1"]["schedule"]["monday"]
    assert len(mon) == 1
    assert mon[0]["temperature"] == 10.0
    assert "monday" in body["zones"]["climate.hc2"]["schedule"]
    assert "monday" in body["zones"]["climate.hc3"]["schedule"]
    assert "saturday" in body["zones"]["climate.hc3"]["schedule"]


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
    """Off season beats cold; cold beats Default at <= -1 C."""
    specs = parse_climate_profiles(cfg)
    assert choose_mode(specs, heating_season="off", outdoor_c=-30) == "Off season"
    assert choose_mode(specs, heating_season="on", outdoor_c=-1) == "Cold"
    assert choose_mode(specs, heating_season="on", outdoor_c=-1.1) == "Cold"
    assert choose_mode(specs, heating_season="on", outdoor_c=-0.9) == "Default"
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


def _with_patch_cold(cfg: ScheduleConfig) -> ScheduleConfig:
    """Config that also has a synthetic patch Cold profile.

    Args:
        cfg: Base config.
    Returns:
        ScheduleConfig with patch_cold.
    """
    profiles = copy.deepcopy(cfg.climate_profiles)
    profiles["patch_cold"] = copy.deepcopy(_PATCH_COLD)
    return _with_profiles(cfg, profiles)


def test_patch_disable_time(cfg: ScheduleConfig) -> None:
    """A time disable drops only that clock."""
    base = resolve_day_nodes(cfg, "climate.hc3", "mon")
    patch = {"weekday": {"disable": [{"time": "00:00"}]}}
    out = patch_nodes(cfg, "climate.hc3", "mon", patch)
    assert all(n.clock != "00:00" for n in out)
    assert len(out) == len(base) - 1


def test_patch_disable_window_keeps_end(cfg: ScheduleConfig) -> None:
    """A [from, to) window keeps the end clock."""
    patch = {"weekday": {"disable": [{"from": "00:00", "to": "17:00"}]}}
    out = patch_nodes(cfg, "climate.hc3", "mon", patch)
    clocks = [n.clock for n in out]
    assert "00:00" not in clocks
    assert "17:00" in clocks


def test_patch_disable_wraps_midnight(cfg: ScheduleConfig) -> None:
    """A from>to window wraps midnight."""
    # Current Default hc3 weekday has 00:00 22 and 22:00 22; drop both via wrap.
    patch = {"weekday": {"disable": [{"from": "22:00", "to": "11:00"}]}}
    out = patch_nodes(cfg, "climate.hc3", "mon", patch)
    clocks = [n.clock for n in out]
    assert "00:00" not in clocks
    assert "22:00" not in clocks
    assert "17:00" in clocks


def test_patch_disable_no_match_fails(cfg: ScheduleConfig) -> None:
    """A disable that hits nothing is an error."""
    patch = {"weekday": {"disable": [{"time": "12:00"}]}}
    with pytest.raises(ValueError, match="matches no node"):
        patch_nodes(cfg, "climate.hc3", "mon", patch)


def test_patch_override_merges_hvac_mode(cfg: ScheduleConfig) -> None:
    """Override keeps inherited hvac_mode when omitted."""
    patch = {"weekday": {"override": [{"time": "00:00", "temp": 20.0}]}}
    out = patch_nodes(cfg, "climate.hc3", "mon", patch)
    zero = next(n for n in out if n.clock == "00:00")
    assert zero.temp == 20.0
    assert zero.hvac_mode == "heat"


def test_patch_override_inserts_new_minute(cfg: ScheduleConfig) -> None:
    """Override can insert a new clock."""
    patch = {
        "weekday": {
            "override": [{"time": "12:00", "temp": 21.0, "hvac_mode": "heat"}]
        }
    }
    out = patch_nodes(cfg, "climate.hc3", "mon", patch)
    assert any(n.clock == "12:00" and n.temp == 21.0 for n in out)


def test_patch_bad_day_block_fails(cfg: ScheduleConfig) -> None:
    """Unknown day block on a patch is a schema error."""
    profiles = copy.deepcopy(cfg.climate_profiles)
    profiles["patch_cold"] = copy.deepcopy(_PATCH_COLD)
    profiles["patch_cold"]["patch"]["climate.hc3"]["midday"] = {
        "disable": [{"time": "00:00"}]
    }
    msgs = schema_findings(_with_profiles(cfg, profiles))
    assert any("bad day block" in m for m in msgs)


def test_patch_token_missing_day_fails(cfg: ScheduleConfig) -> None:
    """Weekend token in a weekday block fails schema."""
    profiles = copy.deepcopy(cfg.climate_profiles)
    profiles["patch_cold"] = {
        "mode": "Cold patch",
        "priority": 45,
        "when": {
            "heating_season": "on",
            "outdoor_at_or_below_c": -15,
            "for_minutes": 30,
        },
        "patch": {
            "climate.hc3": {
                "weekday": {
                    "disable": [{"time": "LT_weekend_morning.start"}],
                }
            }
        },
    }
    msgs = schema_findings(_with_profiles(cfg, profiles))
    assert any("climate.hc3 mon" in m or "does not cover" in m for m in msgs)


def test_patch_payload_weekdays_weekend(cfg: ScheduleConfig) -> None:
    """Patch set_profile body has weekday/weekend layout for hc3."""
    patch_cfg = _with_patch_cold(cfg)
    body = set_profile_body(
        patch_cfg,
        next(s for s in parse_climate_profiles(patch_cfg) if s.key == "patch_cold"),
    )
    assert set(body["zones"].keys()) == {"climate.hc1", "climate.hc3"}
    assert body["zones"]["climate.hc3"]["day_layout_key"] == "weekdays_weekend"
    assert "monday" in body["zones"]["climate.hc3"]["schedule"]
    assert "saturday" in body["zones"]["climate.hc3"]["schedule"]


def test_schedules_own_week_ignores_default(cfg: ScheduleConfig) -> None:
    """Own-week schedules do not follow Default clocks."""
    profiles = copy.deepcopy(cfg.climate_profiles)
    profiles["own"] = {
        "mode": "Own",
        "priority": 35,
        "when": {
            "heating_season": "on",
            "outdoor_at_or_below_c": -25,
            "for_minutes": 30,
        },
        "schedules": {
            "climate.hc3": {
                "mode": "5/2",
                "temp_step": 0.5,
                "weekday": [
                    {"time": "00:00", "temp": 16.0, "hvac_mode": "heat"},
                    {"time": "12:00", "temp": 19.0, "hvac_mode": "heat"},
                ],
                "weekend": [
                    {"time": "00:00", "temp": 16.0, "hvac_mode": "heat"},
                ],
            }
        },
    }
    own = _with_profiles(cfg, profiles)
    nodes = resolve_climate_profile_day(own, "own", "climate.hc3", "mon")
    assert [(n.clock, n.temp) for n in nodes] == [("00:00", 16.0), ("12:00", 19.0)]
    base = resolve_day_nodes(cfg, "climate.hc3", "mon")
    assert [n.clock for n in nodes] != [n.clock for n in base]


def test_schedules_payload_without_entities(cfg: ScheduleConfig) -> None:
    """Own-week payload is written even with no offset entities."""
    profiles = copy.deepcopy(cfg.climate_profiles)
    profiles["own"] = {
        "mode": "Own",
        "priority": 35,
        "when": {
            "heating_season": "on",
            "outdoor_at_or_below_c": -25,
            "for_minutes": 30,
        },
        "schedules": {
            "climate.hc3": {
                "mode": "5/2",
                "temp_step": 0.5,
                "weekday": [
                    {"time": "00:00", "temp": 16.0, "hvac_mode": "heat"},
                ],
                "weekend": [
                    {"time": "00:00", "temp": 16.0, "hvac_mode": "heat"},
                ],
            }
        },
    }
    own = _with_profiles(cfg, profiles)
    body = set_profile_body(
        own, next(s for s in parse_climate_profiles(own) if s.key == "own")
    )
    assert "climate.hc3" in body["zones"]
    assert body["zones"]["climate.hc3"]["schedule"]["monday"]


def test_key_in_two_forms_fails(cfg: ScheduleConfig) -> None:
    """A key in both zones and patch is rejected."""
    profiles = copy.deepcopy(cfg.climate_profiles)
    profiles["bad"] = {
        "mode": "Bad",
        "priority": 35,
        "when": {
            "heating_season": "on",
            "outdoor_at_or_below_c": -25,
            "for_minutes": 30,
        },
        "zones": {"climate.hc3": {"temp": 15.5, "hvac_mode": "heat"}},
        "patch": {
            "climate.hc3": {"weekday": {"disable": [{"time": "00:00"}]}}
        },
    }
    with pytest.raises(ValueError, match="in both"):
        parse_climate_profiles(_with_profiles(cfg, profiles))


def test_kind_single_vs_hybrid(cfg: ScheduleConfig) -> None:
    """Single form is named; two forms are hybrid."""
    patch_cfg = _with_patch_cold(cfg)
    specs = {s.key: s for s in parse_climate_profiles(patch_cfg)}
    assert specs["patch_cold"].kind == "hybrid"
    profiles = copy.deepcopy(cfg.climate_profiles)
    profiles["only_patch"] = {
        "mode": "Only patch",
        "priority": 35,
        "when": {
            "heating_season": "on",
            "outdoor_at_or_below_c": -25,
            "for_minutes": 30,
        },
        "patch": {
            "climate.hc3": {"weekday": {"disable": [{"time": "00:00"}]}}
        },
    }
    only = parse_climate_profiles(_with_profiles(cfg, profiles))
    assert next(s for s in only if s.key == "only_patch").kind == "patch"
