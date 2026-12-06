"""Offline linter coverage."""

from __future__ import annotations

import copy
from pathlib import Path

import yaml

from lib.config import check_heating_curves, load_config
from lib.lint import validate


def _write_tmp(tmp_path: Path, data: dict) -> Path:
    """Write a temporary schedule yaml.

    Args:
        tmp_path: Pytest temp dir.
        data: Schedule mapping.
    Returns:
        Path to the written file.
    """
    path = tmp_path / "schedule.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


def test_schedule_validates_clean(root: Path) -> None:
    """House schedule has no lint errors."""
    cfg = load_config(root / "schedule.yaml")
    findings = validate(cfg)
    errors = [f for f in findings if f.severity == "error"]
    assert errors == []


def test_aku_big_step(schedule_raw: dict, tmp_path: Path) -> None:
    """AKU step larger than 2.5 C fails aku_step."""
    data = copy.deepcopy(schedule_raw)
    data["schedules"]["climate.hc1"]["weekday"] = [
        {"time": "LT+2:00", "temp": 15.5, "hvac_mode": "heat"},
        {"time": "LT-1:00", "temp": 19.0, "hvac_mode": "heat"},
        {"time": "LT.end", "temp": 15.5, "hvac_mode": "heat"},
    ]
    cfg = load_config(_write_tmp(tmp_path, data))
    text = "\n".join(f.format() for f in validate(cfg))
    assert "[user:aku_step]" in text


def test_threshold_sanity(schedule_raw: dict, tmp_path: Path) -> None:
    """Overlap threshold below hc2 hold fails rule_threshold_sanity."""
    data = copy.deepcopy(schedule_raw)
    for rule in data["rules"]["user"]:
        if rule["id"] == "no_hc1_hc2_dhw_hightemp_overlap":
            rule["above_c"] = 19
    cfg = load_config(_write_tmp(tmp_path, data))
    text = "\n".join(f.format() for f in validate(cfg))
    assert "[builtin:rule_threshold_sanity]" in text


def test_ramp_spill(schedule_raw: dict, tmp_path: Path) -> None:
    """Ramp past LT.end fails ramp_geometry."""
    data = copy.deepcopy(schedule_raw)
    data["schedules"]["climate.hc1"]["weekday"] = [
        {"time": "LT+2:00", "temp": 15.5, "hvac_mode": "heat"},
        {
            "ramp_to": 24,
            "by": "LT.end+1:00",
            "step_c": 2.5,
            "every": "0:30",
            "hvac_mode": "heat",
        },
        {"time": "LT.end+1:30", "temp": 15.5, "hvac_mode": "heat"},
    ]
    cfg = load_config(_write_tmp(tmp_path, data))
    text = "\n".join(f.format() for f in validate(cfg))
    assert "[builtin:ramp_geometry]" in text


def test_missing_midnight(schedule_raw: dict, tmp_path: Path) -> None:
    """Weekend without 00:00 fails midnight_transition."""
    data = copy.deepcopy(schedule_raw)
    data["schedules"]["climate.hc2"]["weekend"] = [
        n
        for n in data["schedules"]["climate.hc2"]["weekend"]
        if n.get("time") != "00:00"
    ]
    cfg = load_config(_write_tmp(tmp_path, data))
    text = "\n".join(f.format() for f in validate(cfg))
    assert "[builtin:midnight_transition]" in text


def test_dhw_overlap(schedule_raw: dict, tmp_path: Path) -> None:
    """DHW trigger during hc2 midday boost fails overlap rule."""
    data = copy.deepcopy(schedule_raw)
    # Midday 21.5 is above the overlap threshold; put DHW on top of it.
    data["automations"]["tuv_charge"]["triggers"] = [
        {"at": "midday.start", "weekday": ["mon", "tue", "wed", "thu", "fri"]},
        {"at": "LT_weekend_morning+3:00", "weekday": ["sat", "sun"]},
        {"at": "LT_weekend_afternoon+0:05", "weekday": ["sat", "sun"]},
    ]
    cfg = load_config(_write_tmp(tmp_path, data))
    text = "\n".join(f.format() for f in validate(cfg))
    assert "[user:no_hc1_hc2_dhw_hightemp_overlap]" in text


def test_missing_automation_type(schedule_raw: dict, tmp_path: Path) -> None:
    """Automation without type fails config_schema."""
    data = copy.deepcopy(schedule_raw)
    del data["automations"]["pool_gate"]["type"]
    cfg = load_config(_write_tmp(tmp_path, data))
    text = "\n".join(f.format() for f in validate(cfg))
    assert "[builtin:config_schema]" in text
    assert "missing or unknown type" in text


def test_missing_duration_minutes(schedule_raw: dict, tmp_path: Path) -> None:
    """no_overlap_above without duration_minutes errors."""
    data = copy.deepcopy(schedule_raw)
    for rule in data["rules"]["user"]:
        if rule.get("id") == "no_hc1_hc2_dhw_hightemp_overlap":
            for auto in rule.get("automations") or []:
                auto.pop("duration_minutes", None)
    cfg = load_config(_write_tmp(tmp_path, data))
    text = "\n".join(f.format() for f in validate(cfg))
    assert "missing duration_minutes" in text


def test_bad_collect_ratio(schedule_raw: dict, tmp_path: Path) -> None:
    """Collect ratio pointing at unknown metric fails."""
    data = copy.deepcopy(schedule_raw)
    data["collect"]["ratios"]["bad"] = {"num": "missing", "den": "consumed_kwh"}
    cfg = load_config(_write_tmp(tmp_path, data))
    text = "\n".join(f.format() for f in validate(cfg))
    assert "[builtin:config_schema]" in text
    assert "unknown num" in text


def test_heating_curves_live_house_ok(root: Path) -> None:
    """Live context.heating_curves passes schema."""
    cfg = load_config(root / "schedule.yaml")
    curves = (cfg.context or {}).get("heating_curves")
    assert check_heating_curves(curves) == []
    assert curves["climate.hc1"]["room_offset_k"] == 0
    assert curves["climate.hc2"]["room_offset_k"] == -2


def test_heating_curves_unknown_key(schedule_raw: dict, tmp_path: Path) -> None:
    """Unknown heating_curves field fails config_schema."""
    data = copy.deepcopy(schedule_raw)
    data.setdefault("context", {})["heating_curves"] = {
        "climate.hc1": {"design_supply_c": 46, "bogus": 1}
    }
    cfg = load_config(_write_tmp(tmp_path, data))
    text = "\n".join(f.format() for f in validate(cfg))
    assert "[builtin:config_schema]" in text
    assert "unknown key 'bogus'" in text


def test_heating_curves_non_numeric(schedule_raw: dict, tmp_path: Path) -> None:
    """Non-numeric heating_curves value fails config_schema."""
    data = copy.deepcopy(schedule_raw)
    data.setdefault("context", {})["heating_curves"] = {
        "climate.hc2": {"room_offset_k": "warm"}
    }
    cfg = load_config(_write_tmp(tmp_path, data))
    text = "\n".join(f.format() for f in validate(cfg))
    assert "must be numeric" in text


def test_min_temp_at_warns_empty_night(schedule_raw: dict, tmp_path: Path) -> None:
    """Weekend hc3 at 15.5 through morning LT fails morning_hc3_weekend."""
    data = copy.deepcopy(schedule_raw)
    data["schedules"]["climate.hc3"]["weekend"] = [
        {"time": "00:00", "temp": 15.5, "hvac_mode": "heat"},
        {"time": "midday.start", "temp": 21, "hvac_mode": "heat"},
        {"time": "midday.end", "temp": 15.5, "hvac_mode": "heat"},
    ]
    data["rules"]["user"] = [
        r
        for r in (data.get("rules") or {}).get("user") or []
        if r.get("id") != "morning_hc3_weekend"
    ] + [
        {
            "id": "morning_hc3_weekend",
            "type": "min_temp_at",
            "entities": ["climate.hc3"],
            "at": ["LT_weekend_morning-0:15"],
            "min_c": 21.5,
            "severity": "warn",
            "reason": "test",
        }
    ]
    cfg = load_config(_write_tmp(tmp_path, data))
    text = "\n".join(f.format() for f in validate(cfg))
    assert "[user:morning_hc3_weekend]" in text
    assert "climate.hc3 sat" in text or "climate.hc3 sun" in text


def test_min_temp_at_cold_profile_clock(root: Path) -> None:
    """Cold morning_hc3_cold_weekday checks the patched week, not Default."""
    cfg = load_config(root / "schedule.yaml")
    findings = validate(cfg, strict=True)
    cold = [f for f in findings if f.rule_id == "morning_hc3_cold_weekday"]
    assert cold == [], "\n".join(f.format() for f in cold)


def test_cold_patch_morning_rule_reads_patched_day(
    schedule_raw: dict, tmp_path: Path
) -> None:
    """Cold min_temp_at passes on the patched 21.5 and fails if the tail is cut."""
    data = copy.deepcopy(schedule_raw)
    cfg = load_config(_write_tmp(tmp_path, data))
    ok = [f for f in validate(cfg, strict=True) if f.rule_id == "morning_hc3_cold_weekday"]
    assert ok == []
    # Drop the 05:00 tail node too; morning rule at 05:45 must fail.
    data["climate_profiles"]["cold"]["patch"]["climate.hc3"]["weekday"]["disable"] = [
        {"from": "LT+1:00", "to": "LT.end"}
    ]
    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    bad_cfg = load_config(_write_tmp(bad_dir, data))
    text = "\n".join(f.format() for f in validate(bad_cfg))
    assert "[user:morning_hc3_cold_weekday]" in text
