"""Season helper templates and profile enum tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from lib.climate_profiles import parse_climate_profiles
from lib.config import ScheduleConfig, load_config
from lib.helpers import (
    band_entity_id,
    band_is_on,
    build_template_helpers,
    choose_profile_mode,
    effective_outdoor_c_helpers,
    outdoor_state_template,
    parse_helpers,
    season_state_template,
)


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def cfg() -> ScheduleConfig:
    """Loaded house schedule.

    Returns:
        ScheduleConfig.
    """
    return load_config(ROOT / "schedule.yaml")


def test_parse_helpers(cfg: ScheduleConfig) -> None:
    """House helpers block parses."""
    helpers = parse_helpers(cfg)
    assert helpers is not None
    assert helpers.forecast_sensor == "sensor.legacy_forecasts"
    assert helpers.profile_sensor == "sensor.velair_profile"
    assert helpers.outdoor is not None
    assert helpers.bands is not None
    assert len(helpers.seasons) == 3


def test_heating_season_template(cfg: ScheduleConfig) -> None:
    """Heating Season keeps the legacy forecast comparisons."""
    helpers = parse_helpers(cfg)
    assert helpers is not None
    season = next(s for s in helpers.seasons if s.key == "heating_season")
    tmpl = season_state_template(helpers.forecast_sensor, season)
    assert "templow" in tmpl
    assert "< 16.0" in tmpl
    assert "< 18.0" in tmpl
    assert "< 20.0" in tmpl
    assert "else none" in tmpl


def test_cold_hold_through_mild_afternoon(cfg: ScheduleConfig) -> None:
    """Day low -8 with live -1.5 keeps Cold on."""
    helpers = parse_helpers(cfg)
    assert helpers is not None and helpers.bands is not None
    assert band_is_on(
        day_lows=[-8.0, -1.5],
        days=helpers.bands.days,
        thr_c=-5.0,
        outdoor_c=-1.5,
        live_outdoor=True,
    )
    assert not band_is_on(
        day_lows=[0.0, 1.0],
        days=helpers.bands.days,
        thr_c=-5.0,
        outdoor_c=-1.5,
        live_outdoor=True,
    )
    assert not band_is_on(
        day_lows=[0.0, 1.0],
        days=helpers.bands.days,
        thr_c=-5.0,
        outdoor_c=0.0,
        live_outdoor=True,
    )


def test_jv_solar_gate(cfg: ScheduleConfig) -> None:
    """Outdoor bias applies only when JV power is above min_w."""
    helpers = parse_helpers(cfg)
    assert helpers is not None and helpers.outdoor is not None
    tmpl = outdoor_state_template(helpers.outdoor)
    assert "power_production_now_2" in tmpl
    assert "100.0" in tmpl
    assert "4.0" in tmpl
    assert "sun.sun" not in tmpl
    with_bias = effective_outdoor_c_helpers(
        {"sensor.outdoor_temperature": -1.5},
        {"sensor.power_production_now_2": 358.0},
        helpers.outdoor,
    )
    assert with_bias == pytest.approx(-5.5)
    no_bias = effective_outdoor_c_helpers(
        {"sensor.outdoor_temperature": -1.5},
        {"sensor.power_production_now_2": 50.0},
        helpers.outdoor,
    )
    assert no_bias == pytest.approx(-1.5)


def test_profile_enum_and_second_band(cfg: ScheduleConfig) -> None:
    """Enum picks Off/Cold/Default; a -20 band wins when its day low is cold."""
    helpers = parse_helpers(cfg)
    assert helpers is not None
    specs = parse_climate_profiles(cfg)
    assert (
        choose_profile_mode(heating_on=False, band_on={"cold": True}, specs=specs)
        == "Off season"
    )
    assert (
        choose_profile_mode(heating_on=True, band_on={"cold": True}, specs=specs)
        == "Cold"
    )
    assert (
        choose_profile_mode(heating_on=True, band_on={"cold": False}, specs=specs)
        == "Default"
    )

    raw = dict(cfg.raw)
    profiles = dict(cfg.climate_profiles)
    profiles["polar"] = {
        "mode": "Polar",
        "priority": 60,
        "when": {
            "heating_season": "on",
            "outdoor_at_or_below_c": -20,
            "for_minutes": 60,
        },
        "zones": {"climate.hc1": {"temp": 15.5, "hvac_mode": "heat"}},
    }
    dual = ScheduleConfig(
        path=cfg.path,
        raw=raw,
        version=cfg.version,
        context=cfg.context,
        specifiers=cfg.specifiers,
        rules=cfg.rules,
        reviews=cfg.reviews,
        schedules=cfg.schedules,
        profiles=cfg.profiles,
        climate_profiles=profiles,
        groups=cfg.groups,
        automations=cfg.automations,
        legacy_disable=cfg.legacy_disable,
        backup=cfg.backup,
        collect=cfg.collect,
        scheduler=cfg.scheduler,
        expectations=cfg.expectations,
    )
    dual_specs = parse_climate_profiles(dual)
    assert (
        choose_profile_mode(
            heating_on=True,
            band_on={"polar": True, "cold": True},
            specs=dual_specs,
        )
        == "Polar"
    )
    assert (
        choose_profile_mode(
            heating_on=True,
            band_on={"polar": False, "cold": True},
            specs=dual_specs,
        )
        == "Cold"
    )
    assert band_entity_id("polar") == "binary_sensor.velair_band_polar"
    assert band_is_on(
        day_lows=[-22.0, -10.0],
        days=(0, 1),
        thr_c=-20.0,
        outdoor_c=-1.5,
        live_outdoor=True,
    )
    assert not band_is_on(
        day_lows=[-8.0, -1.0],
        days=(0, 1),
        thr_c=-20.0,
        outdoor_c=-1.5,
        live_outdoor=True,
    )


def test_build_helpers_includes_bands(cfg: ScheduleConfig) -> None:
    """Managed helper list includes seasons, outdoor, cold band, and enum."""
    specs = build_template_helpers(cfg)
    ids = {s.entity_id for s in specs}
    assert "binary_sensor.heating_season" in ids
    assert "binary_sensor.velair_band_cold" in ids
    assert "sensor.velair_outdoor_effective" in ids
    assert "sensor.velair_profile" in ids
    cold = next(s for s in specs if s.entity_id == "binary_sensor.velair_band_cold")
    assert "<= -1.0" in cold.state
    assert "velair_outdoor_effective" in cold.state
