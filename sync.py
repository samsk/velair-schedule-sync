#!/usr/bin/env python3
"""Velair heating schedule sync CLI."""

from __future__ import annotations

import argparse
import copy
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import yaml

from lib import cs_api, velair_api
from lib.collect import (
    check_collect,
    compute_history_results,
    compute_results,
    history_entity_ids,
    stat_ids,
)
from lib.config import ScheduleConfig, climate_entities, load_config, save_config
from lib.ha import HaClient, load_connection
from lib.lint import exit_code, validate
from lib.paths import app_dir
from lib.resolve import (
    format_nodes,
    nodes_to_cs_payload,
    resolve_day_nodes,
    resolve_time_triggers,
    schedule_keys,
)
from lib.timeutil import DAYS, expand_days

def root() -> Path:
    """House directory beside the script or zipapp.

    Returns:
        App directory path.
    """
    return app_dir()


def default_config() -> Path:
    """Default schedule.yaml path.

    Returns:
        Path to schedule.yaml.
    """
    return root() / "schedule.yaml"
REQUIRED_SERVICES = [
    ("climate_scheduler", "get_schedule"),
    ("climate_scheduler", "set_schedule"),
    ("climate_scheduler", "set_group_schedule"),
    ("climate_scheduler", "list_groups"),
    ("climate_scheduler", "create_group"),
    ("climate_scheduler", "enable_schedule"),
    ("climate_scheduler", "sync_all"),
]
VELAIR_SERVICES = [
    ("velair", "apply_schedule"),
    ("velair", "set_daily_schedule"),
    ("velair", "activate_profile"),
]


def _service_names(raw: Any) -> set:
    """Service names from an HA domain entry.

    Args:
        raw: `services` field: dict of names or list of `{service: ...}`.
    Returns:
        Service name set.
    """
    if isinstance(raw, dict):
        return set(raw)
    names = set()
    if isinstance(raw, list):
        for svc in raw:
            if isinstance(svc, str):
                names.add(svc)
            elif isinstance(svc, dict) and svc.get("service"):
                names.add(str(svc["service"]))
    return names


def _services_by_domain(payload: Any) -> Dict[str, set]:
    """Map domain to service names from GET /api/services.

    Args:
        payload: HA services list.
    Returns:
        Domain -> names.
    """
    out: Dict[str, set] = {}
    if not isinstance(payload, list):
        return out
    for item in payload:
        if not isinstance(item, dict) or not item.get("domain"):
            continue
        out[str(item["domain"])] = _service_names(item.get("services"))
    return out


def _cfg(path: Optional[str]) -> ScheduleConfig:
    """Load config from path.

    Args:
        path: Optional schedule path.
    Returns:
        ScheduleConfig.
    """
    return load_config(Path(path) if path else default_config())


def cmd_test(args: argparse.Namespace) -> int:
    """Check HA connection and prerequisites.

    Args:
        args: Parsed CLI args.
    Returns:
        Exit code.
    """
    cfg = _cfg(args.config)
    client = load_connection(args.url, args.token, root())
    client.allow_writes = False
    info = client.get_config()
    print(f"HA version: {info.get('version') or info}")
    by_domain = _services_by_domain(client.get_services())
    required = REQUIRED_SERVICES
    if "climate_scheduler" not in by_domain and "velair" in by_domain:
        required = VELAIR_SERVICES
        print("scheduler: velair (climate_scheduler not installed)")
    missing = False
    for domain, service in required:
        ok = service in by_domain.get(domain, set())
        print(f"service {domain}.{service}: {'ok' if ok else 'MISSING'}")
        if not ok:
            missing = True
    if missing:
        return 1
    for ent in climate_entities(cfg):
        state = client.get_state(ent)
        if state is None:
            print(f"entity {ent}: MISSING")
            return 1
        step = (state.get("attributes") or {}).get("target_temp_step")
        print(f"entity {ent}: ok target_temp_step={step}")
    status_sensor = (cfg.scheduler or {}).get("status_sensor")
    if status_sensor:
        paused = (cfg.scheduler or {}).get("paused_state", "paused")
        status = client.get_state(str(status_sensor))
        if status:
            print(f"scheduler status: {status.get('state')}")
            if status.get("state") == paused:
                print("NOTE: scheduler paused; unpause before apply --yes")
        else:
            print(f"scheduler status sensor missing: {status_sensor}")
    print("test ok (0 writes)")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    """Validate schedule offline.

    Args:
        args: CLI args.
    Returns:
        Exit code.
    """
    cfg = _cfg(args.config)
    findings = validate(
        cfg,
        strict=args.strict,
        profile=args.profile,
        climate_profile=args.climate_profile,
    )
    for f in findings:
        print(f.format())
    code = exit_code(findings)
    if code == 0:
        print("validate ok")
    return code


def cmd_show(args: argparse.Namespace) -> int:
    """Print resolved schedule for entity/group and day.

    Args:
        args: CLI args.
    Returns:
        Exit code.
    """
    from lib.climate_profiles import resolve_climate_profile_day

    cfg = _cfg(args.config)
    if args.entity:
        key = args.entity
    elif args.group:
        key = f"group:{args.group}"
    else:
        print("need --entity or --group", file=sys.stderr)
        return 2
    if args.profile and args.climate_profile:
        print("use only one of --profile and --climate-profile", file=sys.stderr)
        return 2
    days = expand_days(args.day)
    for day in days:
        if args.climate_profile:
            nodes = resolve_climate_profile_day(cfg, args.climate_profile, key, day)
            label = f"climate_profile={args.climate_profile}"
        else:
            nodes = resolve_day_nodes(cfg, key, day, profile=args.profile)
            label = day
        print(f"# {key} {label if args.climate_profile else day}")
        if args.climate_profile:
            print(f"# day {day}")
        print(format_nodes(nodes, args.format), end="")
    return 0


def _backup_payload(cfg: ScheduleConfig, client: HaClient) -> Dict[str, Any]:
    """Collect backup snapshot.

    Args:
        cfg: Config.
        client: HA client.
    Returns:
        Snapshot dict.
    """
    snap: Dict[str, Any] = {
        "created": datetime.now(timezone.utc).isoformat(),
        "legacy_switches": {},
        "climate_schedules": {},
        "groups": None,
        "automations": {},
    }
    for sw in cfg.legacy_disable:
        st = client.get_state(sw)
        snap["legacy_switches"][sw] = st
    if _uses_velair(client):
        live = velair_api.fetch_schedule(client)
        snap["velair_revision"] = live.get("configuration_revision")
        snap["velair_global"] = live.get("global")
        snap["velair_schedules"] = {
            eid: (zone or {}).get("schedule")
            for eid, zone in (live.get("zones") or {}).items()
            if isinstance(zone, dict)
        }
        snap["profiles"] = live.get("profiles") or []
        snap["modes"] = live.get("modes") or []
        snap["active_profile_ids"] = velair_api.active_profile_ids(live)
    else:
        for key in schedule_keys(cfg):
            try:
                snap["climate_schedules"][key] = cs_api.get_schedule(client, key)
            except Exception as exc:
                snap["climate_schedules"][key] = {"error": str(exc)}
        try:
            snap["groups"] = cs_api.list_groups(client)
        except Exception as exc:
            snap["groups_error"] = str(exc)
    for name, auto in cfg.automations.items():
        aid = auto.get("id")
        if not aid:
            snap["automations"][name] = None
            continue
        try:
            snap["automations"][name] = client.get_automation_config(str(aid))
        except Exception as exc:
            snap["automations"][name] = {"error": str(exc)}
    return snap


def cmd_backup(args: argparse.Namespace) -> int:
    """Write backups/<timestamp>.yaml.

    Args:
        args: CLI args.
    Returns:
        Exit code.
    """
    cfg = _cfg(args.config)
    client = load_connection(args.url, args.token, root())
    client.allow_writes = False
    snap = _backup_payload(cfg, client)
    backups = root() / "backups"
    backups.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = backups / f"{stamp}.yaml"
    path.write_text(yaml.safe_dump(snap, sort_keys=False))
    cfg.raw.setdefault("backup", {})["last"] = str(path.relative_to(root()))
    save_config(cfg)
    print(f"backup written: {path}")
    print("0 writes")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    """Restore from a backup file.

    Args:
        args: CLI args.
    Returns:
        Exit code.
    """
    cfg = _cfg(args.config)
    path = Path(args.file)
    if not path.is_absolute():
        path = root() / path
    snap = yaml.safe_load(path.read_text())
    dry = not args.yes
    client = load_connection(args.url, args.token, root())
    client.allow_writes = not dry

    for sw, st in (snap.get("legacy_switches") or {}).items():
        state = (st or {}).get("state")
        print(f"legacy {sw} -> {state}")
        if not dry and state in ("on", "off"):
            client.call_service("switch", f"turn_{state}", {"entity_id": sw})

    for key, data in (snap.get("climate_schedules") or {}).items():
        payload = _normalize_get_schedule(data)
        if payload is None:
            print(f"skip {key}: no saved schedule")
            continue
        schedule = payload.get("schedule") or payload
        if not isinstance(schedule, dict):
            print(f"skip {key}: unexpected shape")
            continue
        print(f"restore schedule {key}: keys={list(schedule)}")
        if dry:
            continue
        is_group = key.startswith("group:")
        mode = "5/2"
        for day, nodes in schedule.items():
            if day in ("enabled", "schedule_mode", "active_profile"):
                if day == "schedule_mode":
                    mode = nodes
                continue
            if not isinstance(nodes, list):
                continue
            cs_api.set_day_schedule(client, key, day, nodes, mode, is_group=is_group)

    for name, conf in (snap.get("automations") or {}).items():
        if not conf or "error" in conf:
            print(f"skip automation {name}")
            continue
        aid = (cfg.automations.get(name) or {}).get("id") or conf.get("id")
        print(f"restore automation {name} id={aid}")
        if not dry and aid:
            client.set_automation_config(str(aid), conf)

    print("0 writes" if dry else f"writes={client.writes}")
    return 0


def _normalize_get_schedule(data: Any) -> Optional[Dict[str, Any]]:
    """Normalize get_schedule service response.

    Args:
        data: Raw service response.
    Returns:
        {schedule, enabled} or None.
    """
    if data is None:
        return None
    if isinstance(data, list):
        if not data:
            return None
        data = data[0]
    if not isinstance(data, dict):
        return None
    # sometimes wrapped under response
    if "schedule" in data:
        return data
    if "response" in data and isinstance(data["response"], dict):
        return data["response"]
    return None


def _desired_schedule_map(
    cfg: ScheduleConfig, key: str, profile: Optional[str]
) -> Dict[str, List[Dict[str, Any]]]:
    """Build day->nodes payload for set_schedule.

    Args:
        cfg: Config.
        key: Schedule key.
        profile: Optional profile.
    Returns:
        Day map for CS.
    """
    sched = cfg.schedules.get(key) or {}
    mode = sched.get("mode") or "5/2"
    out: Dict[str, List[Dict[str, Any]]] = {}
    if mode == "5/2":
        for label, rep in (("weekday", "mon"), ("weekend", "sat")):
            nodes = resolve_day_nodes(cfg, key, rep, profile=profile)
            out[label] = nodes_to_cs_payload(nodes)
    elif mode == "all_days":
        nodes = resolve_day_nodes(cfg, key, "mon", profile=profile)
        out["all_days"] = nodes_to_cs_payload(nodes)
    else:
        for day in DAYS:
            nodes = resolve_day_nodes(cfg, key, day, profile=profile)
            out[day] = nodes_to_cs_payload(nodes)
    return out


def _diff_nodes(desired: List[Dict[str, Any]], current: Any) -> List[str]:
    """Human-readable node diffs.

    Args:
        desired: Desired nodes.
        current: Current nodes from HA.
    Returns:
        Diff lines.
    """
    cur = current or []
    if not isinstance(cur, list):
        return [f"  current shape unexpected: {type(current)}"]
    lines = []
    # compare by time
    cur_by = {n.get("time"): n for n in cur if isinstance(n, dict)}
    des_by = {n.get("time"): n for n in desired}
    for t in sorted(set(cur_by) | set(des_by)):
        a = des_by.get(t)
        b = cur_by.get(t)
        if a != b:
            lines.append(f"  {t}: desired={a} current={b}")
    return lines


def _note_backup(cfg: ScheduleConfig, rel: str) -> None:
    """Record the latest backup path without rewriting the schedule file.

    Args:
        cfg: Config.
        rel: Backup path relative to the repo.
    """
    lines = cfg.path.read_text().splitlines(keepends=True)
    found = False
    for index, line in enumerate(lines):
        if line.startswith("  last:"):
            lines[index] = f"  last: {rel}\n"
            found = True
            break
    if not found:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.extend(["backup:\n", f"  last: {rel}\n"])
    cfg.path.write_text("".join(lines))
    cfg.raw.setdefault("backup", {})["last"] = rel


def _revision_from(result: Any) -> Optional[int]:
    """Read configuration_revision from a Velair service response.

    Args:
        result: HA service response.
    Returns:
        Revision, or None.
    """
    data = result
    if isinstance(result, dict) and isinstance(result.get("service_response"), dict):
        data = result["service_response"]
    if isinstance(data, dict) and isinstance(data.get("configuration_revision"), int):
        return int(data["configuration_revision"])
    return None


def _is_revision_conflict(exc: BaseException) -> bool:
    """True when Velair rejected a stale configuration_revision.

    Args:
        exc: Raised error.
    Returns:
        Whether the message is a revision conflict.
    """
    text = str(exc).lower()
    return "configuration changed" in text or "revision" in text


def _set_day_refreshing(
    client: HaClient,
    entity_id: str,
    day: str,
    blocks: List[Dict[str, Any]],
    revision: Optional[int],
) -> Optional[int]:
    """Write one day, refresh revision, retry once on conflict.

    Args:
        client: HA client.
        entity_id: Climate entity.
        day: Full weekday name.
        blocks: Velair blocks.
        revision: Expected configuration revision.
    Returns:
        Latest revision after the write.
    """
    try:
        result = velair_api.set_day(client, entity_id, day, blocks, revision)
        return _revision_from(result) or revision
    except Exception as exc:
        if not _is_revision_conflict(exc):
            raise
        live = velair_api.fetch_schedule(client)
        try:
            revision = int(live.get("configuration_revision"))
        except (TypeError, ValueError):
            revision = None
        result = velair_api.set_day(client, entity_id, day, blocks, revision)
        return _revision_from(result) or revision


def _temp_step(
    cfg: ScheduleConfig, key: str, desired: Dict[str, List[Dict[str, Any]]]
) -> Optional[float]:
    """Step Velair should use when snapping targets.

    Args:
        cfg: Config.
        key: Schedule key.
        desired: Day label -> nodes.
    Returns:
        Explicit temp_step, 0.5 when any target is fractional, or None.
    """
    raw = (cfg.schedules.get(key) or {}).get("temp_step")
    if raw is not None:
        return float(raw)
    for nodes in desired.values():
        for node in nodes:
            temp = node.get("temp")
            if isinstance(temp, (int, float)) and float(temp) % 1:
                return 0.5
    return None


def _uses_velair(client: HaClient) -> bool:
    """True when Velair is installed and Climate Scheduler is not.

    Args:
        client: HA client.
    Returns:
        Whether apply should use the Velair API.
    """
    domains = _services_by_domain(client.get_services())
    return "velair" in domains and "climate_scheduler" not in domains


def _velair_targets(cfg: ScheduleConfig, key: str, live: Dict[str, Any]) -> List[str]:
    """Climate entities that receive one yaml schedule key.

    Args:
        cfg: Config.
        key: climate.* or group:Name.
        live: Velair schedule.
    Returns:
        Entity ids.
    """
    if not key.startswith("group:"):
        return [key]
    name = key.split(":", 1)[1]
    members = velair_api.room_group_members(live, name)
    if members:
        print(f"group {name}: exists members={members}")
        return members
    members = list((cfg.groups.get(name) or {}).get("entities") or [])
    print(f"group {name}: no Velair room group; same blocks -> {members}")
    return members


def _apply_velair(
    cfg: ScheduleConfig, client: HaClient, dry: bool, profile: Optional[str]
) -> int:
    """Diff and push schedules through Velair.

    Args:
        cfg: Config.
        client: HA client.
        dry: Skip writes.
        profile: Optional profile name.
    Returns:
        Exit code.
    """
    live = velair_api.fetch_schedule(client)
    mode = (live.get("global") or {}).get("mode")
    print(f"velair scheduler: {mode} revision={live.get('configuration_revision')}")
    if mode == "paused":
        print("NOTE: scheduler is paused; saved blocks do not run until resumed")
    zones = live.get("zones") or {}
    revision: Optional[int] = None
    if live.get("configuration_revision") is not None:
        try:
            revision = int(live.get("configuration_revision"))
        except (TypeError, ValueError):
            revision = None

    for key in schedule_keys(cfg, profile):
        targets = _velair_targets(cfg, key, live)
        missing = [ent for ent in targets if ent not in zones]
        if missing:
            print(f"{key}: not managed by Velair: {missing}")
            return 1
        desired = _desired_schedule_map(cfg, key, profile)
        saved = [velair_api.zone_schedule(live, ent) for ent in targets]
        print(f"## {key}")
        if not dry:
            step = _temp_step(cfg, key, desired)
            if step is not None:
                for ent in targets:
                    zone = zones.get(ent) or {}
                    current = zone.get("target_temp_step_override")
                    if current is not None and float(current) == float(step):
                        print(f"{ent}: target_temp_step={step} (unchanged)")
                        continue
                    print(f"{ent}: target_temp_step={step}")
                    result = velair_api.set_temp_step(client, ent, float(step))
                    revision = _revision_from(result) or revision
        for label, nodes in desired.items():
            days = velair_api.days_for_label(label)
            blocks = velair_api.nodes_to_blocks(nodes)
            shared = velair_api.shared_nodes(saved, days)
            to_write: List[tuple[str, str]] = []
            if shared is None:
                for ent, sched in zip(targets, saved):
                    for day in days:
                        diffs = _diff_nodes(
                            nodes, velair_api.blocks_to_nodes(sched.get(day) or [])
                        )
                        print(f"{ent} {day}:")
                        print("\n".join(diffs) if diffs else "  unchanged")
                        if diffs:
                            to_write.append((ent, day))
            else:
                diffs = _diff_nodes(nodes, shared)
                shown = (
                    ",".join(days)
                    if label not in ("weekday", "weekend", "all_days")
                    else label
                )
                if diffs:
                    print(f"{shown}:")
                    print("\n".join(diffs))
                    for ent in targets:
                        for day in days:
                            to_write.append((ent, day))
                else:
                    print(f"{shown}: unchanged")
            if dry:
                continue
            for ent, day in to_write:
                revision = _set_day_refreshing(client, ent, day, blocks, revision)

    # Seasonal climate profiles only on a normal apply (not --profile overlay).
    if profile is None and cfg.climate_profiles:
        if not dry:
            live = velair_api.fetch_schedule(client)
            try:
                revision = int(live.get("configuration_revision"))
            except (TypeError, ValueError):
                revision = None
        code = _apply_climate_profiles(cfg, client, live, dry, revision)
        if code != 0:
            return code

    _apply_helpers(cfg, client, dry)
    _apply_automations(cfg, client, dry)
    for sw in cfg.legacy_disable:
        st = client.get_state(sw)
        cur = (st or {}).get("state")
        if cur == "on":
            print(f"legacy {sw}: on -> off")
            if not dry:
                client.call_service("switch", "turn_off", {"entity_id": sw})
        else:
            print(f"legacy {sw}: {cur or 'missing'}")
    print("0 writes" if dry else f"writes={client.writes}")
    return 0


def _apply_climate_profiles(
    cfg: ScheduleConfig,
    client: HaClient,
    live: Dict[str, Any],
    dry: bool,
    revision: Optional[int],
) -> int:
    """Upsert Velair climate profiles and modes without activating.

    Args:
        cfg: Config.
        client: HA client.
        live: Current get_schedule payload.
        dry: Dry-run flag.
        revision: Expected configuration revision.
    Returns:
        Exit code.
    """
    from lib.climate_profiles import (
        parse_climate_profiles,
        set_mode_body,
        set_profile_body,
    )

    try:
        specs = parse_climate_profiles(cfg)
    except ValueError as exc:
        print(f"climate_profiles: {exc}")
        return 1
    known = set(velair_api.known_profile_keys(live))
    active = set(velair_api.active_profile_ids(live))
    yaml_keys = {s.key for s in specs}
    for orphan in sorted(known - yaml_keys):
        print(f"climate_profile {orphan}: in Velair but not yaml; left in place")
    zones = live.get("zones") or {}
    for spec in specs:
        body = set_profile_body(cfg, spec)
        zone_ids = sorted(body["zones"].keys())
        missing = [z for z in zone_ids if z not in zones]
        if missing:
            print(f"climate_profile {spec.key}: not managed by Velair: {missing}")
            return 1
        action = "update" if spec.key in known else "create"
        print(
            f"climate_profile {spec.key}: {action} zones={zone_ids} "
            f"mode={spec.mode!r} priority={spec.priority}"
        )
        if spec.key in active:
            print(
                f"climate_profile {spec.key}: ACTIVE; saving changes the running week"
            )
        if dry:
            continue
        try:
            result = velair_api.set_profile(
                client, body, expected_revision=revision
            )
        except Exception as exc:
            print(f"climate_profile {spec.key}: set_profile failed: {exc}")
            return 1
        revision = _revision_from(result) or revision
        try:
            mode_result = velair_api.set_mode(client, set_mode_body(spec))
        except Exception as exc:
            print(f"climate_profile {spec.key}: set_mode failed: {exc}")
            return 1
        revision = _revision_from(mode_result) or revision
    return 0


def _heat_hours_base_c(cfg: ScheduleConfig) -> Optional[float]:
    """Read collect.heat_hours.base_c when set.

    Args:
        cfg: Config.
    Returns:
        Base temperature or None.
    """
    block = (cfg.collect or {}).get("heat_hours")
    if not isinstance(block, dict) or block.get("base_c") is None:
        return None
    return float(block["base_c"])


def _print_heat_hours_diff(cfg: ScheduleConfig) -> None:
    """Print heat-hours diff vs baseline, or a hint if missing.

    Args:
        cfg: Config.
    """
    from lib.heat_hours import (
        baseline_to_stats,
        compute,
        default_baseline_path,
        diff,
        format_diff,
        load_baseline,
    )

    base_c = _heat_hours_base_c(cfg)
    if base_c is None:
        print("heat-hours: set collect.heat_hours.base_c to enable")
        return
    path = default_baseline_path(root())
    baseline = load_baseline(path)
    if baseline is None:
        print("heat-hours: no baseline; run heat-hours --record")
        return
    if abs(float(baseline.get("base_c")) - base_c) > 1e-9:
        print("heat-hours: baseline base_c differs; run heat-hours --record")
        return
    current = compute(cfg, base_c)
    old = baseline_to_stats(baseline)
    rows = diff(old, current)
    print(
        format_diff(
            rows,
            recorded=str(baseline.get("recorded") or "?"),
            source=str(baseline.get("source") or "?"),
            new_data=current,
            old_data=old,
        ),
        end="",
    )


def _record_heat_hours(cfg: ScheduleConfig, source: str) -> None:
    """Write heat-hours baseline from the current schedule.

    Args:
        cfg: Config.
        source: manual or apply.
    """
    from lib.heat_hours import compute, default_baseline_path, save_baseline

    base_c = _heat_hours_base_c(cfg)
    if base_c is None:
        print("heat-hours: skipped record (set collect.heat_hours.base_c)")
        return
    path = default_baseline_path(root())
    save_baseline(path, compute(cfg, base_c), base_c, source)
    print(f"heat-hours baseline: {path}")


def cmd_heat_hours(args: argparse.Namespace) -> int:
    """Print or record schedule heat-hours.

    Args:
        args: CLI args.
    Returns:
        Exit code.
    """
    from lib.heat_hours import (
        baseline_to_stats,
        compute,
        default_baseline_path,
        diff,
        format_diff,
        format_table,
        load_baseline,
        save_baseline,
    )

    if args.diff and args.record:
        print("use only one of --diff and --record", file=sys.stderr)
        return 2
    cfg = _cfg(args.config)
    base_c = _heat_hours_base_c(cfg)
    if base_c is None:
        print("set collect.heat_hours.base_c", file=sys.stderr)
        return 1
    path = Path(args.baseline) if args.baseline else default_baseline_path(root())
    try:
        current = compute(cfg, base_c, mode=args.mode, key=args.entity)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.record:
        save_baseline(path, current, base_c, "manual")
        print(f"heat-hours baseline: {path}")
        print(format_table(current, base_c), end="")
        return 0
    if args.diff:
        baseline = load_baseline(path)
        if baseline is None:
            print("no baseline; run heat-hours --record", file=sys.stderr)
            return 1
        if abs(float(baseline.get("base_c")) - base_c) > 1e-9:
            print(
                "baseline base_c differs; run heat-hours --record",
                file=sys.stderr,
            )
            return 1
        old = baseline_to_stats(baseline)
        # Restrict old to the same modes/keys as current for a focused diff.
        old_f = {
            m: {
                k: days
                for k, days in keys.items()
                if k in (current.get(m) or {})
            }
            for m, keys in old.items()
            if m in current
        }
        rows = diff(old_f, current)
        print(
            format_diff(
                rows,
                recorded=str(baseline.get("recorded") or "?"),
                source=str(baseline.get("source") or "?"),
                new_data=current,
                old_data=old_f,
            ),
            end="",
        )
        return 0
    print(format_table(current, base_c), end="")
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    """Apply schedule to Climate Scheduler.

    Args:
        args: CLI args.
    Returns:
        Exit code.
    """
    cfg = _cfg(args.config)
    findings = validate(cfg, strict=False, profile=args.profile)
    errors = [f for f in findings if f.severity == "error"]
    for f in findings:
        print(f.format())
    if errors:
        print("validate failed; abort apply")
        return 1
    _print_heat_hours_diff(cfg)
    if args.profile and cfg.climate_profiles:
        print("NOTE: --profile skips climate_profiles push")

    dry = not args.yes
    client = load_connection(args.url, args.token, root())
    client.allow_writes = not dry

    if args.yes:
        # backup first
        snap = _backup_payload(cfg, client)
        backups = root() / "backups"
        backups.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = backups / f"{stamp}.yaml"
        # temporary allow reads only already; backup uses write=False
        path.write_text(yaml.safe_dump(snap, sort_keys=False))
        rel = str(path.relative_to(root()))
        _note_backup(cfg, rel)
        print(f"backup: {path}")

    if _uses_velair(client):
        code = _apply_velair(cfg, client, dry, args.profile)
        if code == 0 and not dry:
            if args.profile:
                print("heat-hours: skipped record (--profile overlay)")
            else:
                _record_heat_hours(cfg, "apply")
        return code

    try:
        existing_groups = cs_api.list_groups(client)
    except Exception as exc:
        print(f"list_groups failed: {exc}")
        existing_groups = []
    for name, gdef in cfg.groups.items():
        if name not in existing_groups:
            print(f"group {name}: to create entities={gdef.get('entities')}")
            if not dry:
                cs_api.create_group(client, name, list(gdef.get("entities") or []))
        else:
            print(f"group {name}: exists")

    for key in schedule_keys(cfg, args.profile):
        desired = _desired_schedule_map(cfg, key, args.profile)
        try:
            raw = cs_api.get_schedule(client, key)
            current = _normalize_get_schedule(raw) or raw
        except Exception as exc:
            print(f"{key}: get_schedule failed ({exc}); local desired:")
            for day, nodes in desired.items():
                if day == "schedule_mode":
                    continue
                print(f"  {day}: {nodes}")
            print("read API changed or unavailable; abort")
            return 1

        cur_sched = cs_api.parse_schedule_nodes(current)
        print(f"## {key}")
        for day, nodes in desired.items():
            diffs = _diff_nodes(nodes, cur_sched.get(day))
            if diffs:
                print(f"{day}:")
                print("\n".join(diffs))
            else:
                print(f"{day}: unchanged")

        if dry:
            continue

        mode = (cfg.schedules.get(key) or {}).get("mode") or "5/2"
        is_group = key.startswith("group:")
        profile = cs_api.profile_name_for(key)
        for day, nodes in desired.items():
            cs_api.set_day_schedule(
                client, key, day, nodes, mode, is_group=is_group, profile=profile
            )
        cs_api.enable_schedule(client, key, is_group=is_group)

        step = (cfg.schedules.get(key) or {}).get("temp_step")
        if step is not None and not key.startswith("group:"):
            print(f"{key}: temp_step={step} (snap only; no settable helper found)")

    _apply_helpers(cfg, client, dry)
    _apply_automations(cfg, client, dry)

    for sw in cfg.legacy_disable:
        st = client.get_state(sw)
        cur = (st or {}).get("state")
        if cur == "on":
            print(f"legacy {sw}: on -> off")
            if not dry:
                client.call_service("switch", "turn_off", {"entity_id": sw})
        else:
            print(f"legacy {sw}: {cur or 'missing'}")

    if not dry:
        cs_api.sync_all(client)
        if args.profile:
            print("heat-hours: skipped record (--profile overlay)")
        else:
            _record_heat_hours(cfg, "apply")

    print("0 writes" if dry else f"writes={client.writes}")
    return 0


# Always attached to automations this tool upserts.
MANAGED_AUTOMATION_LABELS = ("managed", "velair-sync")


def _yaml_label_specs(auto: Dict[str, Any]) -> List[Any]:
    """Read optional labels list from an automation block.

    Args:
        auto: Automation yaml dict.
    Returns:
        Label specs (strings or maps).
    """
    return list(auto.get("labels") or [])


def _ensure_label_id(client: HaClient, spec: Any, known: Dict[str, Dict[str, Any]]) -> str:
    """Resolve one yaml label spec to a registry label_id, creating if needed.

    Args:
        client: HA client.
        spec: String label_id or {name, icon} map.
        known: label_id -> registry entry (updated in place).
    Returns:
        label_id.
    """
    if isinstance(spec, str):
        label_id = spec
        if label_id in known:
            return label_id
        by_name = {str(e.get("name") or ""): e for e in known.values()}
        if label_id in by_name:
            return str(by_name[label_id]["label_id"])
        created = client.create_label(label_id)
        lid = str(created.get("label_id") or label_id)
        known[lid] = created
        return lid

    if isinstance(spec, dict):
        name = str(spec.get("name") or "").strip()
        if not name:
            raise RuntimeError(f"label map needs name: {spec}")
        icon = spec.get("icon")
        by_name = {str(e.get("name") or ""): e for e in known.values()}
        if name in by_name:
            return str(by_name[name]["label_id"])
        if name in known:
            return name
        created = client.create_label(name, icon=str(icon) if icon else None)
        lid = str(created.get("label_id") or name)
        known[lid] = created
        return lid

    raise RuntimeError(f"unsupported label spec: {spec!r}")


def _apply_automation_labels(
    client: HaClient,
    automation_id: str,
    auto: Dict[str, Any],
    dry: bool,
) -> None:
    """Union existing, managed, velair-sync, and yaml labels onto an automation.

    Args:
        client: HA client.
        automation_id: Automation unique id.
        auto: Automation yaml block.
        dry: Dry-run flag.
    """
    wanted_specs: List[Any] = [
        *MANAGED_AUTOMATION_LABELS,
        *_yaml_label_specs(auto),
    ]
    entity_id = client.find_automation_entity(str(automation_id))
    existing: List[str] = []
    if entity_id:
        try:
            existing = client.get_entity_labels(entity_id)
        except Exception as exc:
            print(f"labels {automation_id}: entity read failed: {exc}")
            existing = []
    else:
        print(f"labels {automation_id}: entity not found yet")

    if dry:
        print(
            f"labels {automation_id} entity={entity_id or '?'} "
            f"existing={existing} add={wanted_specs}"
        )
        return

    if not entity_id:
        return

    known = {str(e.get("label_id")): e for e in client.list_labels()}
    resolved = [str(x) for x in existing]
    for spec in wanted_specs:
        lid = _ensure_label_id(client, spec, known)
        if lid not in resolved:
            resolved.append(lid)
    print(f"labels {automation_id} entity={entity_id} -> {resolved}")
    client.set_entity_labels(entity_id, resolved)


def _apply_outdoor_gate(
    name: str, auto: Dict[str, Any], client: HaClient, dry: bool
) -> None:
    """Upsert an outdoor_gate automation.

    Args:
        name: Automation key in yaml.
        auto: Automation block.
        client: HA client.
        dry: Dry-run flag.
    """
    entity = auto["entity"]
    sensor = auto["outdoor_sensor"]
    min_c = auto["min_outdoor_c"]
    alias = auto.get("alias") or name
    fallback = auto.get("fallback_script")
    conf = {
        "alias": alias,
        "mode": "single",
        "triggers": [
            {"trigger": "state", "entity_id": entity},
            {
                "trigger": "numeric_state",
                "entity_id": sensor,
                "below": min_c,
            },
        ],
        "conditions": [
            {
                "condition": "numeric_state",
                "entity_id": sensor,
                "below": min_c,
            },
            {
                "condition": "not",
                "conditions": [
                    {"condition": "state", "entity_id": entity, "state": "off"}
                ],
            },
        ],
        "actions": [
            {
                "action": "climate.set_hvac_mode",
                "target": {"entity_id": entity},
                "data": {"hvac_mode": "off"},
            }
        ],
    }
    if fallback:
        conf["actions"].append(
            {
                "action": "script.turn_on",
                "target": {"entity_id": fallback},
            }
        )
    aid = auto.get("id")
    print(f"automation {name} id={aid}")
    if not dry:
        if not aid:
            aid = f"{name}_{int(datetime.now().timestamp())}"
            conf["id"] = aid
            client.set_automation_config(str(aid), conf)
            print(f"created {name} id={aid}; set automations.{name}.id")
        else:
            try:
                existing = client.get_automation_config(str(aid))
            except Exception:
                existing = {}
            merged = existing if isinstance(existing, dict) else {}
            for old in ("trigger", "condition", "action"):
                merged.pop(old, None)
            merged.update(conf)
            client.set_automation_config(str(aid), merged)
        _apply_automation_labels(client, str(aid), auto, dry=False)
    else:
        _apply_automation_labels(client, str(aid or name), auto, dry=True)


def _apply_time_switch(
    cfg: ScheduleConfig,
    name: str,
    auto: Dict[str, Any],
    client: HaClient,
    dry: bool,
) -> None:
    """Upsert a time_switch automation.

    Args:
        cfg: Config.
        name: Automation key in yaml.
        auto: Automation block.
        client: HA client.
        dry: Dry-run flag.
    """
    aid = auto.get("id")
    if not aid:
        print(f"automation {name}: missing id; skip")
        return
    print(f"automation {name} id={aid}")
    new_triggers = resolve_time_triggers(cfg, auto)
    print(f"{name} triggers -> {new_triggers}")
    entity = auto.get("entity")
    temp_sensor = auto.get("temp_sensor")
    below_c = auto.get("below_c")
    alias = auto.get("alias") or name
    full = entity and temp_sensor is not None and below_c is not None
    if full:
        domain = str(entity).split(".", 1)[0]
        conditions = [
            {
                "condition": "numeric_state",
                "entity_id": temp_sensor,
                "below": below_c,
            }
        ]
        actions = [
            {
                "action": f"{domain}.turn_on",
                "target": {"entity_id": entity},
            }
        ]
        print(f"{name} condition -> {conditions}")
        print(f"{name} action -> {actions}")
    else:
        conditions = None
        actions = None
    if not dry:
        try:
            existing = client.get_automation_config(str(aid))
        except Exception:
            existing = None
        if not isinstance(existing, dict):
            existing = {"id": str(aid), "mode": "single"}
            print(f"created {name} id={aid}")
        for old in ("trigger", "condition", "action"):
            existing.pop(old, None)
        existing["alias"] = alias
        existing["mode"] = existing.get("mode") or "single"
        existing["triggers"] = new_triggers
        if conditions is not None:
            existing["conditions"] = conditions
        if actions is not None:
            existing["actions"] = actions
        client.set_automation_config(str(aid), existing)
        _apply_automation_labels(client, str(aid), auto, dry=False)
    else:
        _apply_automation_labels(client, str(aid), auto, dry=True)


def _suggested_from_schema(schema: Any) -> Dict[str, Any]:
    """Pull suggested_value fields from an options-flow schema.

    Args:
        schema: data_schema list from HA.
    Returns:
        Name -> suggested value, including nested additional_options.
    """
    out: Dict[str, Any] = {}
    if not isinstance(schema, list):
        return out
    for item in schema:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        desc = item.get("description") or {}
        if name and "suggested_value" in desc:
            out[str(name)] = desc["suggested_value"]
        nested = item.get("schema")
        if name and isinstance(nested, list):
            child: Dict[str, Any] = {}
            for sub in nested:
                if not isinstance(sub, dict):
                    continue
                sn = sub.get("name")
                sd = sub.get("description") or {}
                if sn and "suggested_value" in sd:
                    child[str(sn)] = sd["suggested_value"]
            if child:
                out[str(name)] = child
    return out


def _template_user_input(spec: Any, *, include_name: bool) -> Dict[str, Any]:
    """Build template helper form input.

    Args:
        spec: TemplateHelperSpec.
        include_name: True on create (name is config-only).
    Returns:
        user_input mapping.
    """
    data: Dict[str, Any] = {"state": spec.state}
    if include_name:
        data["name"] = spec.name
    if spec.device_class:
        data["device_class"] = spec.device_class
    if spec.unit:
        data["unit_of_measurement"] = spec.unit
    extra: Dict[str, Any] = {}
    if spec.delay_on:
        extra["delay_on"] = spec.delay_on
    if spec.delay_off:
        extra["delay_off"] = spec.delay_off
    if extra:
        data["additional_options"] = extra
    return data


def _apply_entity_labels(
    client: HaClient,
    entity_id: str,
    extra: Sequence[Any],
    dry: bool,
) -> None:
    """Union managed labels onto any entity.

    Args:
        client: HA client.
        entity_id: Entity id.
        extra: Extra label specs.
        dry: Dry-run flag.
    """
    wanted_specs: List[Any] = [*MANAGED_AUTOMATION_LABELS, *list(extra)]
    existing: List[str] = []
    try:
        existing = client.get_entity_labels(entity_id)
    except Exception:
        existing = []
    if dry:
        print(f"labels {entity_id} existing={existing} add={wanted_specs}")
        return
    if client.get_entity_registry(entity_id) is None:
        print(f"labels {entity_id}: entity not found yet")
        return
    known = {str(e.get("label_id")): e for e in client.list_labels()}
    resolved = list(existing)
    for spec in wanted_specs:
        lid = _ensure_label_id(client, spec, known)
        if lid not in resolved:
            resolved.append(lid)
    print(f"labels {entity_id} -> {resolved}")
    client.set_entity_labels(entity_id, resolved)


def _apply_one_template_helper(
    client: HaClient, spec: Any, dry: bool
) -> None:
    """Create or update one template helper.

    Args:
        client: HA client.
        spec: TemplateHelperSpec.
        dry: Dry-run flag.
    """
    reg = client.get_entity_registry(spec.entity_id)
    entry_id = str((reg or {}).get("config_entry_id") or "") if reg else ""
    platform = str((reg or {}).get("platform") or "") if reg else ""

    if reg and platform == "template" and entry_id:
        flow = client.start_options_flow(entry_id, write=False)
        fid = str(flow.get("flow_id") or "")
        current = _suggested_from_schema(flow.get("data_schema"))
        cur_state = str(current.get("state") or "")
        changed = cur_state.strip() != str(spec.state).strip()
        print(f"helper {spec.entity_id}: {'update' if changed else 'unchanged'}")
        if cur_state and cur_state.strip() != str(spec.state).strip():
            print(f"  state was: {cur_state[:120]}")
            print(f"  state now: {str(spec.state)[:120]}")
        if dry:
            if fid:
                try:
                    client.abort_options_flow(fid)
                except Exception:
                    pass
            _apply_entity_labels(client, spec.entity_id, spec.labels, dry=True)
            return
        if fid:
            try:
                client.abort_options_flow(fid)
            except Exception:
                pass
        if changed:
            flow = client.start_options_flow(entry_id, write=True)
            fid = str(flow.get("flow_id") or "")
            payload = _template_user_input(spec, include_name=False)
            # Keep existing device_class / additional when unset in spec.
            if "device_class" not in payload and current.get("device_class"):
                payload["device_class"] = current["device_class"]
            if "additional_options" not in payload and isinstance(
                current.get("additional_options"), dict
            ):
                payload["additional_options"] = current["additional_options"]
            result = client.continue_options_flow(fid, payload, write=True)
            if result.get("type") not in ("create_entry", "abort"):
                print(f"helper {spec.entity_id}: unexpected {result.get('type')}")
        _apply_entity_labels(client, spec.entity_id, spec.labels, dry=False)
        return

    print(f"helper {spec.entity_id}: create ({spec.domain})")
    if dry:
        print(f"  state: {str(spec.state)[:160]}")
        _apply_entity_labels(client, spec.entity_id, spec.labels, dry=True)
        return
    flow = client.start_config_flow("template", write=True)
    fid = str(flow.get("flow_id") or "")
    try:
        step = client.continue_config_flow(
            fid, {"next_step_id": spec.domain}, write=True
        )
        fid = str(step.get("flow_id") or fid)
        result = client.continue_config_flow(
            fid, _template_user_input(spec, include_name=True), write=True
        )
        if result.get("type") != "create_entry":
            print(f"helper {spec.entity_id}: create result {result.get('type')}")
    except Exception as exc:
        if fid:
            try:
                client.abort_config_flow(fid)
            except Exception:
                pass
        raise RuntimeError(f"helper {spec.entity_id}: create failed: {exc}") from exc

    # Template create picks its own entity_id from the name; rename if needed.
    created_eid = spec.entity_id
    st = client.get_state(spec.entity_id)
    if st is None:
        # Look up by friendly name / newest matching domain.
        states = client.get("/api/states")
        if isinstance(states, list):
            for row in states:
                if not isinstance(row, dict):
                    continue
                eid = str(row.get("entity_id") or "")
                if not eid.startswith(f"{spec.domain}."):
                    continue
                attrs = row.get("attributes") or {}
                if str(attrs.get("friendly_name") or "") == spec.name:
                    created_eid = eid
                    break
        if created_eid != spec.entity_id:
            print(
                f"helper created as {created_eid}; wanted {spec.entity_id} "
                "(rename in HA entity registry if needed)"
            )
            created_eid = created_eid
    _apply_entity_labels(client, created_eid, spec.labels, dry=False)


def _apply_helpers(cfg: ScheduleConfig, client: HaClient, dry: bool) -> None:
    """Upsert managed template helpers before season_select.

    Args:
        cfg: Config.
        client: HA client.
        dry: Dry-run flag.
    """
    from lib.helpers import build_template_helpers

    specs = build_template_helpers(cfg)
    if not specs:
        return
    print(f"## helpers ({len(specs)})")
    for spec in specs:
        _apply_one_template_helper(client, spec, dry)


def _apply_season_select(
    cfg: ScheduleConfig,
    name: str,
    auto: Dict[str, Any],
    client: HaClient,
    dry: bool,
) -> None:
    """Upsert season_select automation.

    Args:
        cfg: Config.
        name: Automation key.
        auto: Automation block.
        client: HA client.
        dry: Dry-run flag.
    """
    from lib.climate_profiles import (
        PROTECTED_AUTOMATION_IDS,
        SEASON_SELECT_ID,
        season_select_automation,
    )
    from lib.helpers import parse_helpers

    aid = str(auto.get("id") or SEASON_SELECT_ID)
    if aid in PROTECTED_AUTOMATION_IDS:
        raise RuntimeError(f"automations.{name}: refuses protected id {aid}")

    conf = season_select_automation(cfg, auto)
    helpers = parse_helpers(cfg)
    profile = helpers.profile_sensor if helpers else "sensor.velair_profile"
    print(f"automation {name} id={aid}")
    print(f"{name} triggers -> {conf['triggers']}")
    print(f"{name} actions -> copy {profile} to select.velair_mode")
    if not dry:
        try:
            existing = client.get_automation_config(str(aid))
        except Exception:
            existing = None
        if not isinstance(existing, dict):
            existing = {"id": str(aid), "mode": "single"}
            print(f"created {name} id={aid}")
        for old in ("trigger", "condition", "action"):
            existing.pop(old, None)
        existing.update(conf)
        client.set_automation_config(str(aid), existing)
        _apply_automation_labels(client, str(aid), auto, dry=False)
    else:
        _apply_automation_labels(client, str(aid or name), auto, dry=True)


def _apply_automations(cfg: ScheduleConfig, client: HaClient, dry: bool) -> None:
    """Upsert typed automations plus labels.

    Args:
        cfg: Config.
        client: HA client.
        dry: Dry-run flag.
    """
    for name, auto in (cfg.automations or {}).items():
        if not isinstance(auto, dict):
            continue
        atype = auto.get("type")
        if atype == "outdoor_gate":
            _apply_outdoor_gate(name, auto, client, dry)
        elif atype == "time_switch":
            _apply_time_switch(cfg, name, auto, client, dry)
        elif atype == "season_select":
            _apply_season_select(cfg, name, auto, client, dry)
        else:
            raise RuntimeError(f"automations.{name}: unknown type {atype!r}")


def cmd_compare(args: argparse.Namespace) -> int:
    """Compare resolved schedule temps to HA history.

    Args:
        args: CLI args.
    Returns:
        Exit code.
    """
    from lib.history import (
        DEFAULT_ACTUAL_ATTR,
        DEFAULT_SETPT_ATTR,
        compare_day,
        compare_override,
        day_window,
        format_compare_table,
        history_entity_id,
        local_tz,
        parse_date,
        parse_history,
    )

    cfg = _cfg(args.config)
    if not args.entity:
        print("need --entity", file=sys.stderr)
        return 2
    key = args.entity
    on_date = parse_date(args.date)
    day = args.day
    if day == "all":
        # Map calendar weekday to mon..sun token.
        day = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[on_date.weekday()]
    days = expand_days(day)
    if len(days) != 1:
        print("compare needs one day (mon..sun or weekday/weekend alias of one)", file=sys.stderr)
        return 2
    day = days[0]

    override = compare_override(cfg, key)
    hist_entity = str(override.get("entity") or history_entity_id(cfg, key))
    actual_attr = str(override.get("actual_attr") or DEFAULT_ACTUAL_ATTR)
    setpt_attr = str(override.get("setpt_attr") or DEFAULT_SETPT_ATTR)
    tz_name = override.get("timezone")
    zone = local_tz(str(tz_name) if tz_name else None)
    start, end = day_window(on_date, tz=zone, end_now_if_today=True)

    client = load_connection(args.url, args.token, root())
    client.allow_writes = False
    try:
        raw = client.history(
            hist_entity,
            start.isoformat(),
            end.isoformat(),
        )
    except Exception as exc:
        print(f"history error: {exc}", file=sys.stderr)
        return 1
    samples = parse_history(raw, actual_attr=actual_attr, setpt_attr=setpt_attr)
    rows = compare_day(cfg, key, day, on_date, samples, tz=zone)
    print(f"# compare {key} {day} {on_date.isoformat()} history={hist_entity}")
    print(format_compare_table(rows, fmt=args.format), end="")
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    """Pull stats and append a reviews entry.

    Args:
        args: CLI args.
    Returns:
        Exit code.
    """
    from zoneinfo import ZoneInfo

    from lib.history import local_tz, parse_date

    cfg = _cfg(args.config)
    collect = cfg.collect or {}
    errors = check_collect(collect, known_specifiers=list(cfg.specifiers))
    if errors:
        for err in errors:
            print(f"collect schema: {err}")
        return 1
    statistic_ids = stat_ids(collect)
    hist_ids = history_entity_ids(collect)
    if not statistic_ids and not hist_ids:
        print("no collect.metrics or history_metrics defined; nothing to collect")
        return 1
    client = load_connection(args.url, args.token, root())
    client.allow_writes = False
    since = args.since
    now_utc = datetime.now(timezone.utc)
    end = now_utc.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    start = f"{since}T00:00:00+00:00"
    period = str(collect.get("period") or "hour")
    stats: Dict[str, Any] = {}
    if statistic_ids:
        try:
            stats = client.statistics(statistic_ids, start, end, period=period)
        except Exception as exc:
            print(f"statistics error: {exc}")
            stats = {}

    results = compute_results(collect, stats)

    if hist_ids:
        try:
            ha_tz = str((client.get_config() or {}).get("time_zone") or "")
        except Exception:
            ha_tz = ""
        zone = ZoneInfo(ha_tz) if ha_tz else local_tz()
        since_d = parse_date(since)
        until_d = now_utc.astimezone(zone).date()
        bound_start = datetime.combine(since_d, datetime.min.time(), tzinfo=zone)
        bound_end = now_utc.astimezone(zone)
        histories: Dict[str, Any] = {}
        for eid in hist_ids:
            try:
                histories[eid] = client.history(
                    eid, bound_start.isoformat(), bound_end.isoformat()
                )
            except Exception as exc:
                print(f"history error {eid}: {exc}")
                histories[eid] = []
        hist_results = compute_history_results(
            cfg,
            collect,
            histories,
            since=since_d,
            until=until_d,
            bound_start=bound_start,
            bound_end=bound_end,
            tz=zone,
        )
        results.update(hist_results)

    entry = {
        "date": now_utc.strftime("%Y-%m-%d"),
        "period": f"{since}/{now_utc.strftime('%Y-%m-%d')}",
        "results": results,
        "verdict": None,
        "changes": None,
    }
    print(yaml.safe_dump(entry, sort_keys=False))
    if args.dry_run:
        print("dry-run: reviews not written")
        return 0
    reviews = list(cfg.raw.get("reviews") or [])
    reviews.append(entry)
    cfg.raw["reviews"] = reviews
    save_config(cfg)
    print(f"appended reviews entry ({len(reviews)} total)")
    return 0


def cmd_thermal(args: argparse.Namespace) -> int:
    """Fit UA and cool-down tau from HA stats/history (read-only).

    Args:
        args: CLI args with since/until/dry-run.
    Returns:
        Exit code.
    """
    from zoneinfo import ZoneInfo

    from lib.history import local_tz, parse_date, parse_history
    from lib.thermal import (
        build_daily_points,
        extract_cooldown_segments,
        fit_tau,
        fit_ua,
        format_daily_table,
        format_tau_summary,
        format_ua_summary,
        mean_indoor_by_hour,
        results_payload,
    )

    cfg = _cfg(args.config)
    collect = cfg.collect or {}
    errors = check_collect(collect, known_specifiers=list(cfg.specifiers))
    if errors:
        for err in errors:
            print(f"collect schema: {err}")
        return 1
    thermal = collect.get("thermal")
    if not isinstance(thermal, dict):
        print("collect.thermal missing; add the block first")
        return 1
    metrics = collect.get("metrics") or {}
    produced_name = str(thermal.get("produced_metric") or "produced_kwh")
    outdoor_name = str(thermal.get("outdoor_metric") or "outdoor_c")
    produced_spec = metrics.get(produced_name) or {}
    outdoor_spec = metrics.get(outdoor_name) or {}
    produced_stat = str(produced_spec.get("stat") or "")
    outdoor_stat = str(outdoor_spec.get("stat") or "")
    if not produced_stat or not outdoor_stat:
        print("collect.thermal metrics lack stat ids")
        return 1
    rooms = [str(x) for x in (thermal.get("rooms") or [])]
    tau_rooms = [str(x) for x in (thermal.get("tau_rooms") or rooms)]
    if not rooms:
        print("collect.thermal.rooms is empty")
        return 1
    reference = float(thermal.get("reference_indoor_c") or 21.0)
    min_days = int(thermal.get("min_days") or 5)
    min_cooldown = float(thermal.get("min_cooldown_hours") or 3)

    client = load_connection(args.url, args.token, root())
    client.allow_writes = False
    since_d = parse_date(args.since)
    try:
        ha_tz = str((client.get_config() or {}).get("time_zone") or "")
    except Exception:
        ha_tz = ""
    zone = ZoneInfo(ha_tz) if ha_tz else local_tz()
    now_local = datetime.now(timezone.utc).astimezone(zone)
    until_d = parse_date(args.until) if args.until else now_local.date()
    if until_d < since_d:
        print("--until must be on or after --since")
        return 1
    bound_start = datetime.combine(since_d, datetime.min.time(), tzinfo=zone)
    bound_end = datetime.combine(until_d, datetime.max.time(), tzinfo=zone)
    if until_d >= now_local.date():
        bound_end = now_local
    start_iso = bound_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    end_iso = bound_end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")

    try:
        stats = client.statistics(
            [produced_stat, outdoor_stat], start_iso, end_iso, period="hour"
        )
    except Exception as exc:
        print(f"statistics error: {exc}")
        return 1
    produced_rows = stats.get(produced_stat) or []
    outdoor_rows = stats.get(outdoor_stat) or []

    histories: Dict[str, Any] = {}
    for eid in sorted(set(rooms + tau_rooms)):
        try:
            histories[eid] = client.history(
                eid, bound_start.isoformat(), bound_end.isoformat()
            )
        except Exception as exc:
            print(f"history error {eid}: {exc}")
            histories[eid] = []

    indoor_lists: Dict[Any, List[float]] = {}
    room_samples: Dict[str, Any] = {}
    for eid in rooms:
        samples = parse_history(
            histories.get(eid) or [],
            actual_attr="current_temperature",
            setpt_attr="temperature",
        )
        room_samples[eid] = samples
        hourly = mean_indoor_by_hour(
            samples, bound_start=bound_start, bound_end=bound_end, tz=zone
        )
        for hour, value in hourly.items():
            indoor_lists.setdefault(hour, []).append(float(value))
    indoor_mean = {
        hour: float(sum(vals) / len(vals)) for hour, vals in indoor_lists.items()
    }

    days = build_daily_points(
        produced_rows=produced_rows,
        outdoor_rows=outdoor_rows,
        indoor_by_hour=indoor_mean,
        reference_indoor_c=reference,
        tz=zone,
    )
    ua = fit_ua(days, min_days=min_days)
    print("# thermal daily")
    print(format_daily_table(days))
    print()
    if ua is None:
        print(f"UA: insufficient days (need >= {min_days})")
    else:
        print(format_ua_summary(ua))
    print()

    from lib.thermal import hour_values_from_stats

    produced_by_hour = hour_values_from_stats(
        produced_rows, tz=zone, field="state", fallback_field="change"
    )
    outdoor_by_hour = hour_values_from_stats(
        outdoor_rows, tz=zone, field="mean", fallback_field="state"
    )

    tau_fits = []
    ua_w = None if ua is None else ua.ua_zero_w_k
    for eid in tau_rooms:
        samples = room_samples.get(eid)
        if samples is None:
            samples = parse_history(
                histories.get(eid) or [],
                actual_attr="current_temperature",
                setpt_attr="temperature",
            )
        segments = extract_cooldown_segments(
            entity=eid,
            samples=samples,
            produced_by_hour=produced_by_hour,
            outdoor_by_hour=outdoor_by_hour,
            tz=zone,
            min_hours=min_cooldown,
        )
        fit = fit_tau(segments, ua_w_k=ua_w, min_hours=min_cooldown)
        if fit is not None:
            tau_fits.append(fit)
        else:
            print(f"tau {eid}: no usable cool-down segments")
    if tau_fits:
        print(format_tau_summary(tau_fits, ua_w_k=ua_w))
    house = (cfg.context or {}).get("house") or {}
    aku_liters = house.get("aku_liters")
    if aku_liters is not None:
        from lib.thermal import buffer_capacity_kwh_per_k

        print(
            f"\nbuffer {aku_liters} l -> "
            f"{buffer_capacity_kwh_per_k(float(aku_liters)):.3f} kWh/K"
        )

    payload = results_payload(
        ua=ua,
        tau_fits=tau_fits,
        aku_liters=None if aku_liters is None else float(aku_liters),
    )
    entry = {
        "date": now_local.strftime("%Y-%m-%d"),
        "period": f"{since_d.isoformat()}/{until_d.isoformat()}",
        "results": {"thermal": payload},
        "verdict": "read-only UA/tau fit; no schedule change",
        "changes": None,
    }
    print()
    print(yaml.safe_dump({"thermal_review": entry}, sort_keys=False))
    if args.dry_run:
        print("dry-run: reviews not written")
        return 0
    reviews = list(cfg.raw.get("reviews") or [])
    reviews.append(entry)
    cfg.raw["reviews"] = reviews
    save_config(cfg)
    print(f"appended reviews entry ({len(reviews)} total)")
    return 0



def cmd_hc_profile(args: argparse.Namespace) -> int:
    """Print a read-only per-circuit demand table. Does not write yaml.

    Args:
        args: CLI args with since/until.
    Returns:
        Exit code.
    """
    from zoneinfo import ZoneInfo

    from lib.hc_profile import (
        day_rise_after_minutes,
        first_day_rise,
        format_profile_table,
        mean_hour_values,
        mean_in_clock_window,
        post_window,
        pre_window,
        sensor_map,
        span_minutes,
        supply_add_k,
        weekday_dates,
        ProfileRow,
    )
    from lib.history import local_tz, parse_date, parse_history
    from lib.thermal import (
        build_daily_points,
        extract_cooldown_segments,
        fit_tau,
        fit_ua,
        hour_values_from_stats,
    )

    cfg = _cfg(args.config)
    collect = cfg.collect or {}
    thermal = collect.get("thermal") if isinstance(collect.get("thermal"), dict) else {}
    circuits = [str(x) for x in (thermal.get("tau_rooms") or thermal.get("rooms") or [])]
    if not circuits:
        print("collect.thermal.tau_rooms is empty")
        return 1
    client = load_connection(args.url, args.token, root())
    client.allow_writes = False
    since_d = parse_date(args.since)
    try:
        ha_tz = str((client.get_config() or {}).get("time_zone") or "")
    except Exception:
        ha_tz = ""
    zone = ZoneInfo(ha_tz) if ha_tz else local_tz()
    now_local = datetime.now(timezone.utc).astimezone(zone)
    until_d = parse_date(args.until) if args.until else now_local.date()
    if until_d < since_d:
        print("--until must be on or after --since")
        return 1
    bound_start = datetime.combine(since_d, datetime.min.time(), tzinfo=zone)
    bound_end = datetime.combine(until_d, datetime.max.time(), tzinfo=zone)
    if until_d >= now_local.date():
        bound_end = now_local
    days = weekday_dates(since_d, until_d)
    after = day_rise_after_minutes(collect)
    pre_span = span_minutes(collect, "pre_minutes", 60)
    post_span = span_minutes(collect, "post_minutes", 60)
    min_rise = 0.5

    rises = {}
    for entity in circuits:
        if entity not in cfg.schedules:
            print(f"skip {entity}: no schedule")
            continue
        rise = first_day_rise(
            resolve_day_nodes(cfg, entity, "mon"),
            after_minutes=after,
            min_rise_c=min_rise,
        )
        rises[entity] = rise
    if not rises:
        print("no circuits")
        return 1
    known = [r.minutes for r in rises.values() if r is not None]
    if not known:
        print("no daytime rise at or after the configured clock")
        return 1
    earliest = min(known)
    look_start, look_end = pre_window(earliest, pre_span)

    metrics = collect.get("metrics") or {}
    outdoor_name = str(thermal.get("outdoor_metric") or "outdoor_c")
    produced_name = str(thermal.get("produced_metric") or "produced_kwh")
    outdoor_stat = str((metrics.get(outdoor_name) or {}).get("stat") or "")
    produced_stat = str((metrics.get(produced_name) or {}).get("stat") or "")
    start_iso = bound_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    end_iso = bound_end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    stat_ids = [sid for sid in (outdoor_stat, produced_stat) if sid]
    stats: Dict[str, Any] = {}
    if stat_ids:
        try:
            stats = client.statistics(stat_ids, start_iso, end_iso, period="hour")
        except Exception as exc:
            print(f"statistics error: {exc}")
            stats = {}

    def fetch(entity_id: str) -> List[Any]:
        try:
            return client.history(entity_id, bound_start.isoformat(), bound_end.isoformat())
        except Exception as exc:
            print(f"history error {entity_id}: {exc}")
            return []

    def samples_of(entity_id: str) -> List[Any]:
        return parse_history(fetch(entity_id))

    def pairs(samples: Sequence[Any]) -> List[Tuple[datetime, float]]:
        return [(s.when, float(s.actual)) for s in samples if s.actual is not None]

    curves = (cfg.context or {}).get("heating_curves") or {}
    areas = ((cfg.context or {}).get("house") or {}).get("areas_m2") or {}
    outdoor_by_hour = hour_values_from_stats(
        stats.get(outdoor_stat) or [], tz=zone, field="mean", fallback_field="state"
    )
    produced_by_hour = hour_values_from_stats(
        stats.get(produced_stat) or [], tz=zone, field="state", fallback_field="change"
    )
    outdoor_mean = mean_hour_values(outdoor_by_hour, days, look_start, look_end)

    ua_w = None
    if produced_stat and outdoor_stat:
        # Tau only. Indoor mean is not required for the printed deficit.
        days_fit = build_daily_points(
            produced_rows=stats.get(produced_stat) or [],
            outdoor_rows=stats.get(outdoor_stat) or [],
            indoor_by_hour={},
            reference_indoor_c=float(thermal.get("reference_indoor_c") or 21.0),
            tz=zone,
        )
        ua = fit_ua(days_fit, min_days=int(thermal.get("min_days") or 5))
        if ua is not None:
            ua_w = ua.ua_zero_w_k

    rows = []
    for entity, rise in rises.items():
        mapped = sensor_map(collect, entity)
        room_id = mapped.get("room") or entity
        room_samples = samples_of(room_id)
        tau_h = None
        c_val = None
        if produced_stat:
            segments = extract_cooldown_segments(
                entity=entity,
                samples=samples_of(entity),
                produced_by_hour=produced_by_hour,
                outdoor_by_hour=outdoor_by_hour,
                tz=zone,
                min_hours=float(thermal.get("min_cooldown_hours") or 3),
            )
            fit = fit_tau(
                segments,
                ua_w_k=ua_w,
                min_hours=float(thermal.get("min_cooldown_hours") or 3),
            )
            if fit is not None:
                tau_h = fit.tau_h
                c_val = fit.c_kwh_per_k
        t_room = None
        t_set = None
        deficit = None
        step = None
        sup_pre = sup_post = pump_pre = pump_post = None
        if rise is not None:
            t_room = mean_in_clock_window(
                pairs(room_samples), days, look_start, look_end, zone
            )
            t_set = rise.temp_c
            step = rise.step_k
            if t_room is not None:
                deficit = t_set - t_room
            post_start, post_end = post_window(rise.minutes, post_span)
            if mapped.get("supply"):
                supply_pairs = pairs(samples_of(mapped["supply"]))
                sup_pre = mean_in_clock_window(
                    supply_pairs, days, look_start, look_end, zone
                )
                sup_post = mean_in_clock_window(
                    supply_pairs, days, post_start, post_end, zone
                )
            if mapped.get("pump"):
                pump_pairs = pairs(samples_of(mapped["pump"]))
                pump_pre = mean_in_clock_window(
                    pump_pairs, days, look_start, look_end, zone
                )
                pump_post = mean_in_clock_window(
                    pump_pairs, days, post_start, post_end, zone
                )
        influence = None
        curve = curves.get(entity) if isinstance(curves, dict) else None
        if isinstance(curve, dict) and curve.get("room_influence_k") is not None:
            influence = float(curve["room_influence_k"])
        area = None
        if isinstance(areas, dict) and areas.get(entity) is not None:
            area = float(areas[entity])
        rows.append(
            ProfileRow(
                entity=entity,
                sensor_id=room_id,
                tau_h=tau_h,
                c_kwh_per_k=c_val,
                area_m2=area,
                t_room_c=t_room,
                t_set_c=t_set,
                deficit_k=deficit,
                step_k=step,
                supply_pre_c=sup_pre,
                supply_post_c=sup_post,
                pump_pre=pump_pre,
                pump_post=pump_post,
                supply_add_k=supply_add_k(influence, deficit),
            )
        )

    print(
        f"# hc-profile weekdays {since_d.isoformat()}..{until_d.isoformat()} "
        f"pre {look_start // 60:02d}:{look_start % 60:02d}-"
        f"{look_end // 60:02d}:{look_end % 60:02d} "
        f"outdoor_mean={outdoor_mean if outdoor_mean is None else round(outdoor_mean, 2)}"
    )
    print(format_profile_table(rows))
    print("read-only: schedule not written")
    return 0


def cmd_forecast_check(args: argparse.Namespace) -> int:
    """Read-only forecast and outdoor decision check.

    Args:
        args: CLI args with optional --bias-days.
    Returns:
        Exit code.
    """
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from lib.climate_profiles import (
        _outdoor_thr,
        effective_outdoor_c,
        forecast_fmin,
        forecast_settings,
        outdoor_expr,
        outdoor_sensors,
        parse_climate_profiles,
    )
    from lib.helpers import (
        band_entity_id,
        band_is_on,
        build_template_helpers,
        choose_profile_mode,
        effective_outdoor_c_helpers,
        outdoor_state_template,
        parse_helpers,
    )
    from lib.history import local_tz, parse_history
    from lib.outdoor_bias import hourly_bias, suggest_sun_bias

    cfg = _cfg(args.config)
    auto = None
    for name, block in (cfg.automations or {}).items():
        if isinstance(block, dict) and block.get("type") == "season_select":
            auto = block
            break
    if not isinstance(auto, dict):
        print("no season_select automation")
        return 1
    client = load_connection(args.url, args.token, root())
    client.allow_writes = False
    helpers = parse_helpers(cfg)
    settings = forecast_settings(auto)
    try:
        ha_tz = str((client.get_config() or {}).get("time_zone") or "")
    except Exception:
        ha_tz = ""
    zone = ZoneInfo(ha_tz) if ha_tz else local_tz()

    readings: Dict[str, Optional[float]] = {}
    power: Dict[str, Optional[float]] = {}
    print("# outdoor sensors")
    if helpers is not None and helpers.outdoor is not None:
        for sensor in helpers.outdoor.sensors:
            st = client.get_state(sensor.entity)
            raw = None
            if st is not None:
                try:
                    raw = float(st.get("state"))
                except (TypeError, ValueError):
                    raw = None
            readings[sensor.entity] = raw
            gate = sensor.when_above
            pw = None
            if gate is not None:
                gst = client.get_state(gate.entity)
                if gst is not None:
                    try:
                        pw = float(gst.get("state"))
                    except (TypeError, ValueError):
                        pw = None
                power[gate.entity] = pw
                print(
                    f"  {sensor.entity}: raw={raw} bias={sensor.bias_c} "
                    f"gate={gate.entity}>={gate.min_w}W now={pw}"
                )
            else:
                print(f"  {sensor.entity}: raw={raw} bias=0")
        eff = effective_outdoor_c_helpers(readings, power, helpers.outdoor)
        print(f"  effective_outdoor_c={eff}")
        out_expr = outdoor_state_template(helpers.outdoor)
        try:
            rendered_out = client.render_template(out_expr)
            print(f"  ha_render outdoor={rendered_out}")
        except Exception as exc:
            print(f"  outdoor render error: {exc}")
        # Profile decision from helpers.
        specs = parse_climate_profiles(cfg) if cfg.climate_profiles else []
        hs_st = client.get_state(helpers.heating_season)
        heating_on = str((hs_st or {}).get("state") or "") == "on"
        day_lows: List[Optional[float]] = []
        fc_st = client.get_state(helpers.forecast_sensor)
        fc_rows = ((fc_st or {}).get("attributes") or {}).get("forecast") or []
        if isinstance(fc_rows, list):
            for row in fc_rows[:3]:
                try:
                    day_lows.append(float(row.get("templow")))
                except (TypeError, ValueError, AttributeError):
                    day_lows.append(None)
        band_on: Dict[str, bool] = {}
        if helpers.bands is not None:
            for spec in specs:
                thr = spec.when.get("outdoor_at_or_below_c")
                if thr is None:
                    continue
                on = band_is_on(
                    day_lows=day_lows,
                    days=helpers.bands.days,
                    thr_c=float(thr),
                    outdoor_c=eff,
                    live_outdoor=helpers.bands.live_outdoor,
                )
                band_on[spec.key] = on
                print(
                    f"  band {spec.key} ({spec.mode}) thr={thr} on={on} "
                    f"entity={band_entity_id(spec.key)}"
                )
        mode = choose_profile_mode(
            heating_on=heating_on, band_on=band_on, specs=specs
        )
        print(
            f"  heating_season={heating_on} day_lows={day_lows} "
            f"profile={mode}"
        )
        for helper in build_template_helpers(cfg):
            if helper.entity_id == helpers.profile_sensor:
                try:
                    rendered = client.render_template(helper.state)
                    print(f"  ha_render profile={rendered}")
                except Exception as exc:
                    print(f"  profile render error: {exc}")
    else:
        sensors = outdoor_sensors(auto)
        for sensor in sensors:
            st = client.get_state(sensor.entity)
            raw = None
            if st is not None:
                try:
                    raw = float(st.get("state"))
                except (TypeError, ValueError):
                    raw = None
            readings[sensor.entity] = raw
            flag = "sun" if sensor.sun_exposed else "shade"
            print(
                f"  {sensor.entity}: raw={raw} {flag} "
                f"bias={sensor.sun_bias_c} min_el={sensor.sun_min_elevation_deg}"
            )
        sun_el = None
        sun_entity = str(auto.get("sun_entity") or "sun.sun")
        sun_st = client.get_state(sun_entity)
        if sun_st is not None:
            try:
                sun_el = float((sun_st.get("attributes") or {}).get("elevation"))
            except (TypeError, ValueError):
                sun_el = None
        print(f"  {sun_entity} elevation={sun_el}")
        eff = effective_outdoor_c(readings, sun_el, sensors)
        print(f"  effective_outdoor_c={eff}")
        out_expr = outdoor_expr(auto)
        try:
            rendered_out = client.render_template("{{ " + out_expr + " }}")
            print(f"  ha_render outdoor={rendered_out}")
            try:
                rend_f = float(rendered_out)
                if eff is not None and abs(rend_f - eff) > 0.15:
                    print("  MISMATCH outdoor python vs HA render")
            except ValueError:
                print("  MISMATCH outdoor HA render not numeric")
        except Exception as exc:
            print(f"  outdoor render error: {exc}")

    temps: List[Optional[float]] = []
    if settings is not None:
        print(
            f"# forecast {settings.entity} {settings.direction} "
            f"{settings.strength} lookahead={settings.lookahead_h}"
        )
        try:
            resp = client.call_service(
                "weather",
                "get_forecasts",
                {"entity_id": settings.entity, "type": "hourly"},
                write=False,
                return_response=True,
            )
            payload = resp.get("service_response", resp) if isinstance(resp, dict) else {}
            items = (
                (payload.get(settings.entity) or {}).get("forecast")
                if isinstance(payload, dict)
                else []
            ) or []
            temps = []
            for item in items:
                try:
                    temps.append(float(item.get("temperature")))
                except (TypeError, ValueError):
                    temps.append(None)
            show = [t for t in temps[:12]]
            print(f"  first12={show}")
            fmin = forecast_fmin(temps, settings.lookahead_h)
            print(f"  fmin_python={fmin}")
            # Render fmin template with fc variable.
            from lib.climate_profiles import _fmin_variable_template

            fc_map = {settings.entity: {"forecast": items}}
            try:
                rendered = client.render_template(
                    _fmin_variable_template(settings), {"fc": fc_map}
                )
                print(f"  fmin_ha={rendered}")
                try:
                    rend = None if rendered in ("None", "none", "") else float(rendered)
                    if (fmin is None) != (rend is None) or (
                        fmin is not None and rend is not None and abs(fmin - rend) > 0.05
                    ):
                        print("  MISMATCH fmin python vs HA render")
                except ValueError:
                    print("  MISMATCH fmin HA render not numeric")
            except Exception as exc:
                print(f"  fmin render error: {exc}")
        except Exception as exc:
            print(f"  forecast fetch error: {exc}")
            fmin = None
    else:
        print("# forecast off")
        fmin = None

    mode_st = client.get_state("select.velair_mode")
    mode = None if mode_st is None else mode_st.get("state")
    print(f"# select.velair_mode={mode}")
    specs = parse_climate_profiles(cfg)
    print("# band decisions")
    for spec in sorted(specs, key=lambda s: s.priority, reverse=True):
        thr = _outdoor_thr(spec)
        if thr is None:
            continue
        measured = eff is not None and eff <= thr
        margin = 0.0 if settings is None else settings.margin_c
        hit = fmin is not None and fmin <= thr + margin
        early = measured or hit
        only = hit if fmin is not None else measured
        print(
            f"  {spec.key} thr={thr}: measured={measured} forecast_hit={hit} "
            f"early_only={early} forecast_only={only}"
        )

    if args.bias_days and args.bias_days > 0:
        print(f"# bias last {args.bias_days} days")
        now = datetime.now(timezone.utc)
        start = now - timedelta(days=int(args.bias_days))
        weather_entity = (
            settings.entity
            if settings is not None
            else str((auto.get("forecast") or {}).get("entity") or "weather.forecast_home")
        )
        try:
            raw_w = client.history(
                weather_entity, start.isoformat(), now.isoformat()
            )
            samples = parse_history(
                raw_w, actual_attr="temperature", setpt_attr="temperature"
            )
            weather_pts = [
                (s.when, float(s.actual))
                for s in samples
                if s.actual is not None
            ]
            print(f"  weather samples={len(weather_pts)}")
            if len(weather_pts) < 100:
                print("  WARNING: sample count below 100; bias is indicative")
            for sensor in sensors:
                try:
                    rows = client.statistics(
                        [sensor.entity],
                        start.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                        now.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                        period="hour",
                    ).get(sensor.entity) or []
                except Exception:
                    # outdoor may only have mean via sensor.outdoor_temperature
                    rows = client.statistics(
                        [sensor.entity],
                        start.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                        now.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                        period="hour",
                    ).get(sensor.entity) or []
                bias = hourly_bias(weather_pts, rows, tz=zone)
                print(f"  {sensor.entity} hourly bias (weather-sensor):")
                for hour in sorted(bias):
                    print(f"    {hour:02d}: {bias[hour]:+.2f} K")
                print(
                    f"    suggested_sun_bias_c={suggest_sun_bias(bias)}"
                )
        except Exception as exc:
            print(f"  bias error: {exc}")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    """Write schedule.yaml and .env beside the script when missing.

    Args:
        args: CLI args.
    Returns:
        Exit code.
    """
    from lib.paths import bundled_text

    base = root()
    wrote = False
    schedule = base / "schedule.yaml"
    if schedule.exists():
        print(f"keep existing {schedule}")
    else:
        schedule.write_text(bundled_text("schedule.example.yaml"), encoding="utf-8")
        print(f"wrote {schedule}")
        wrote = True
    env_path = base / ".env"
    if env_path.exists():
        print(f"keep existing {env_path}")
    else:
        env_path.write_text("HA_URL=\nHA_TOKEN=\n", encoding="utf-8")
        print(f"wrote {env_path}")
        wrote = True
    if not wrote:
        print("nothing to create")
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    """Run local stdio MCP server.

    Args:
        args: CLI args.
    Returns:
        Exit code.
    """
    from lib.mcp_stdio import serve

    return serve()


def build_parser() -> argparse.ArgumentParser:
    """Build CLI parser.

    Returns:
        ArgumentParser.
    """
    p = argparse.ArgumentParser(
        prog="velair-schedule-sync", description="Velair heating schedule sync"
    )
    p.add_argument("--config", default=None, help="schedule.yaml path")
    p.add_argument("--url", default=None, help="HA URL override")
    p.add_argument("--token", default=None, help="HA token override")
    sub = p.add_subparsers(dest="cmd", required=True)

    init_p = sub.add_parser("init", help="Create schedule.yaml and .env if missing")
    init_p.set_defaults(func=cmd_init)

    mcp_p = sub.add_parser("mcp", help="Local stdio MCP server")
    mcp_p.set_defaults(func=cmd_mcp)

    t = sub.add_parser("test", help="Check HA connection")
    t.set_defaults(func=cmd_test)

    v = sub.add_parser("validate", help="Lint schedule offline")
    v.add_argument("--strict", action="store_true")
    v.add_argument("--profile", default=None)
    v.add_argument("--climate-profile", default=None)
    v.set_defaults(func=cmd_validate)

    s = sub.add_parser("show", help="Show resolved schedule")
    s.add_argument("--entity", default=None)
    s.add_argument("--group", default=None)
    s.add_argument("--day", default="all")
    s.add_argument("--format", choices=["ascii", "csv"], default="ascii")
    s.add_argument("--profile", default=None)
    s.add_argument("--climate-profile", default=None)
    s.set_defaults(func=cmd_show)

    cmp_ = sub.add_parser("compare", help="Compare schedule temps to HA history")
    cmp_.add_argument("--entity", required=True)
    cmp_.add_argument("--day", default="all", help="mon..sun, or all to use --date weekday")
    cmp_.add_argument("--date", required=True, help="YYYY-MM-DD")
    cmp_.add_argument("--format", choices=["ascii", "csv"], default="ascii")
    cmp_.set_defaults(func=cmd_compare)

    b = sub.add_parser("backup", help="Backup live schedules")
    b.set_defaults(func=cmd_backup)

    r = sub.add_parser("restore", help="Restore from backup")
    r.add_argument("file")
    r.add_argument("--yes", action="store_true")
    r.add_argument("--dry-run", action="store_true", default=True)
    r.set_defaults(func=cmd_restore)

    a = sub.add_parser("apply", help="Apply schedule to HA")
    a.add_argument("--yes", action="store_true")
    a.add_argument("--dry-run", action="store_true", default=True)
    a.add_argument("--profile", default=None)
    a.set_defaults(func=cmd_apply)

    c = sub.add_parser("collect", help="Collect stats into reviews")
    c.add_argument("--since", required=True)
    c.add_argument("--dry-run", action="store_true")
    c.set_defaults(func=cmd_collect)

    hh = sub.add_parser(
        "heat-hours",
        help="Schedule heat-hours / degree-hours per mode and day",
    )
    hh.add_argument("--mode", default=None, help="default or climate profile key")
    hh.add_argument("--entity", default=None, help="schedule key filter")
    hh.add_argument("--diff", action="store_true", help="diff vs baseline")
    hh.add_argument("--record", action="store_true", help="write baseline")
    hh.add_argument(
        "--baseline",
        default=None,
        help="baseline file (default backups/heat_hours.yaml)",
    )
    hh.set_defaults(func=cmd_heat_hours)

    th = sub.add_parser("thermal", help="Fit UA and cool-down tau (read-only)")
    th.add_argument("--since", required=True)
    th.add_argument("--until", default=None, help="YYYY-MM-DD (default: today)")
    th.add_argument("--dry-run", action="store_true")
    th.set_defaults(func=cmd_thermal)

    hp = sub.add_parser(
        "hc-profile",
        help="Read-only circuit demand table (room, supply, pump)",
    )
    hp.add_argument("--since", required=True)
    hp.add_argument("--until", default=None, help="YYYY-MM-DD (default: today)")
    hp.set_defaults(func=cmd_hc_profile)

    fc = sub.add_parser(
        "forecast-check", help="Read-only forecast / outdoor decision check"
    )
    fc.add_argument(
        "--bias-days",
        type=int,
        default=0,
        help="If >0, print hourly weather-minus-sensor bias for N days",
    )
    fc.set_defaults(func=cmd_forecast_check)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entry.

    Args:
        argv: Optional arg list.
    Returns:
        Exit code.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
