"""MCP and agent tool handlers over the schedule CLI."""

from __future__ import annotations

import argparse
import contextlib
import io
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import sync as sync_mod
from lib.paths import app_dir, bundled_text

ALLOWED_READ = frozenset(
    {"schedule.yaml", "AGENTS.md", "SETUP.md", "schedule.example.yaml"}
)

SERVER_INSTRUCTIONS = (
    "Read AGENTS.md and schedule.yaml context before editing. "
    "Keep changes small. Live apply is not a tool; the person runs "
    "python velair-schedule-sync.py apply --yes after reviewing a dry-run."
)


def _capture(fn: Callable[[], int]) -> str:
    """Run a CLI command and capture stdout/stderr.

    Args:
        fn: Zero-arg callable returning exit code.
    Returns:
        Combined text with exit code line.
    """
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = fn()
    text = buf.getvalue()
    if text and not text.endswith("\n"):
        text += "\n"
    return f"{text}[exit {code}]"


def _ns(**kwargs: Any) -> argparse.Namespace:
    """Build CLI namespace with common defaults.

    Args:
        kwargs: Field overrides.
    Returns:
        Namespace for cmd_*.
    """
    base = {
        "config": str(app_dir() / "schedule.yaml"),
        "url": None,
        "token": None,
    }
    base.update(kwargs)
    return argparse.Namespace(**base)


def read_file(path: str) -> str:
    """Read an allowed house or bundled doc file.

    Args:
        path: Basename only.
    Returns:
        File text or error.
    """
    name = Path(path).name
    if path != name or name not in ALLOWED_READ or ".." in path:
        return f"error: path not allowed: {path!r}"
    if name == "schedule.yaml":
        target = app_dir() / name
        if not target.is_file():
            return f"error: missing {target}"
        return target.read_text(encoding="utf-8")
    try:
        return bundled_text(name)
    except FileNotFoundError:
        return f"error: missing {name}"


def edit_schedule(old_text: str, new_text: str) -> str:
    """Replace one unique snippet in schedule.yaml, then validate.

    Args:
        old_text: Exact text to find.
        new_text: Replacement text.
    Returns:
        Edit result plus validate output.
    """
    path = app_dir() / "schedule.yaml"
    if not path.is_file():
        return f"error: missing {path}"
    raw = path.read_text(encoding="utf-8")
    count = raw.count(old_text)
    if count == 0:
        return "error: old_text not found"
    if count > 1:
        return f"error: old_text matches {count} times; must be unique"
    path.write_text(raw.replace(old_text, new_text, 1), encoding="utf-8")
    out = _capture(
        lambda: sync_mod.cmd_validate(_ns(strict=True, profile=None, climate_profile=None))
    )
    return f"schedule.yaml updated\n{out}"


def validate(*, strict: bool = True, climate_profile: Optional[str] = None) -> str:
    """Lint the schedule.

    Args:
        strict: Promote warnings to errors.
        climate_profile: Optional profile key.
    Returns:
        Command output.
    """
    return _capture(
        lambda: sync_mod.cmd_validate(
            _ns(strict=strict, profile=None, climate_profile=climate_profile)
        )
    )


def show(
    *,
    entity: Optional[str] = None,
    group: Optional[str] = None,
    day: str = "all",
    climate_profile: Optional[str] = None,
) -> str:
    """Show resolved schedule nodes.

    Args:
        entity: Climate entity id.
        group: Group key.
        day: Day token.
        climate_profile: Optional profile key.
    Returns:
        Command output.
    """
    return _capture(
        lambda: sync_mod.cmd_show(
            _ns(
                entity=entity,
                group=group,
                day=day,
                format="ascii",
                profile=None,
                climate_profile=climate_profile,
            )
        )
    )


def compare(*, entity: str, day: str, date: str) -> str:
    """Compare schedule to HA history.

    Args:
        entity: Climate entity.
        day: Day token.
        date: YYYY-MM-DD.
    Returns:
        Command output.
    """
    return _capture(
        lambda: sync_mod.cmd_compare(
            _ns(entity=entity, day=day, date=date, format="ascii")
        )
    )


def test_connection() -> str:
    """Check HA connection read-only.

    Returns:
        Command output.
    """
    return _capture(lambda: sync_mod.cmd_test(_ns()))


def backup() -> str:
    """Backup live schedules.

    Returns:
        Command output.
    """
    return _capture(lambda: sync_mod.cmd_backup(_ns()))


def forecast_check(*, bias_days: int = 0) -> str:
    """Read-only forecast / outdoor check.

    Args:
        bias_days: Optional bias sample days.
    Returns:
        Command output.
    """
    return _capture(lambda: sync_mod.cmd_forecast_check(_ns(bias_days=bias_days)))


def collect(*, since: str, dry_run: bool = True) -> str:
    """Collect stats into reviews.

    Args:
        since: YYYY-MM-DD start.
        dry_run: Skip writing reviews when true.
    Returns:
        Command output.
    """
    return _capture(lambda: sync_mod.cmd_collect(_ns(since=since, dry_run=dry_run)))


def hc_profile(*, since: str, until: Optional[str] = None) -> str:
    """Read-only per-circuit demand table.

    Args:
        since: YYYY-MM-DD start.
        until: Optional end date.
    Returns:
        Command output. Does not write the schedule.
    """
    return _capture(
        lambda: sync_mod.cmd_hc_profile(_ns(since=since, until=until))
    )


def thermal(*, since: str, until: Optional[str] = None, dry_run: bool = True) -> str:
    """Fit UA and cool-down tau.

    Args:
        since: YYYY-MM-DD start.
        until: Optional end date.
        dry_run: Skip writing reviews when true.
    Returns:
        Command output.
    """
    return _capture(
        lambda: sync_mod.cmd_thermal(_ns(since=since, until=until, dry_run=dry_run))
    )


def apply_dry_run(*, profile: Optional[str] = None) -> str:
    """Dry-run apply only. Never writes to HA.

    Args:
        profile: Optional overlay profile.
    Returns:
        Command output.
    """
    return _capture(
        lambda: sync_mod.cmd_apply(_ns(yes=False, dry_run=True, profile=profile))
    )


def heat_hours(
    *,
    diff: bool = True,
    record: bool = False,
    mode: Optional[str] = None,
    entity: Optional[str] = None,
) -> str:
    """Compute or diff schedule heat-hours.

    Args:
        diff: Diff against baseline when true.
        record: Write baseline when true.
        mode: Optional mode filter.
        entity: Optional schedule key filter.
    Returns:
        Command output.
    """
    return _capture(
        lambda: sync_mod.cmd_heat_hours(
            _ns(
                mode=mode,
                entity=entity,
                diff=diff,
                record=record,
                baseline=None,
            )
        )
    )


def tool_defs() -> List[Dict[str, Any]]:
    """MCP tools/list payload.

    Returns:
        Tool descriptors.
    """
    return [
        {
            "name": "read_file",
            "description": "Read schedule.yaml or bundled AGENTS.md / SETUP.md / schedule.example.yaml",
            "inputSchema": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
        {
            "name": "edit_schedule",
            "description": "Exact unique replace in schedule.yaml, then validate --strict",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"},
                },
                "required": ["old_text", "new_text"],
            },
        },
        {
            "name": "validate",
            "description": "Lint schedule.yaml",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "strict": {"type": "boolean", "default": True},
                    "climate_profile": {"type": "string"},
                },
            },
        },
        {
            "name": "show",
            "description": "Show resolved schedule clocks",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "entity": {"type": "string"},
                    "group": {"type": "string"},
                    "day": {"type": "string", "default": "all"},
                    "climate_profile": {"type": "string"},
                },
            },
        },
        {
            "name": "compare",
            "description": "Compare schedule to HA history for one day",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "entity": {"type": "string"},
                    "day": {"type": "string"},
                    "date": {"type": "string"},
                },
                "required": ["entity", "day", "date"],
            },
        },
        {
            "name": "test",
            "description": "Check Home Assistant connection (read-only)",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "backup",
            "description": "Backup live schedules to backups/",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "forecast_check",
            "description": "Read-only forecast / outdoor decision check",
            "inputSchema": {
                "type": "object",
                "properties": {"bias_days": {"type": "integer", "default": 0}},
            },
        },
        {
            "name": "collect",
            "description": "Collect stats; dry_run defaults true",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "since": {"type": "string"},
                    "dry_run": {"type": "boolean", "default": True},
                },
                "required": ["since"],
            },
        },
        {
            "name": "hc_profile",
            "description": "Read-only circuit demand table; does not write the schedule",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "since": {"type": "string"},
                    "until": {"type": "string"},
                },
                "required": ["since"],
            },
        },
        {
            "name": "thermal",
            "description": "Fit UA/tau; dry_run defaults true",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "since": {"type": "string"},
                    "until": {"type": "string"},
                    "dry_run": {"type": "boolean", "default": True},
                },
                "required": ["since"],
            },
        },
        {
            "name": "apply",
            "description": "Dry-run apply only; never writes to Home Assistant",
            "inputSchema": {
                "type": "object",
                "properties": {"profile": {"type": "string"}},
            },
        },
        {
            "name": "heat_hours",
            "description": "Schedule heat-hours / degree-hours; diff defaults true",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "diff": {"type": "boolean", "default": True},
                    "record": {"type": "boolean", "default": False},
                    "mode": {"type": "string"},
                    "entity": {"type": "string"},
                },
            },
        },
    ]


def call_tool(name: str, arguments: Optional[Dict[str, Any]] = None) -> str:
    """Dispatch one tool call.

    Args:
        name: Tool name.
        arguments: Tool arguments.
    Returns:
        Text result.
    """
    args = arguments or {}
    if name == "read_file":
        return read_file(str(args.get("path", "")))
    if name == "edit_schedule":
        return edit_schedule(str(args.get("old_text", "")), str(args.get("new_text", "")))
    if name == "validate":
        return validate(
            strict=bool(args.get("strict", True)),
            climate_profile=args.get("climate_profile"),
        )
    if name == "show":
        return show(
            entity=args.get("entity"),
            group=args.get("group"),
            day=str(args.get("day", "all")),
            climate_profile=args.get("climate_profile"),
        )
    if name == "compare":
        return compare(
            entity=str(args["entity"]),
            day=str(args.get("day", "all")),
            date=str(args["date"]),
        )
    if name == "test":
        return test_connection()
    if name == "backup":
        return backup()
    if name == "forecast_check":
        return forecast_check(bias_days=int(args.get("bias_days", 0)))
    if name == "collect":
        return collect(
            since=str(args["since"]),
            dry_run=bool(args.get("dry_run", True)),
        )
    if name == "hc_profile":
        return hc_profile(since=str(args["since"]), until=args.get("until"))
    if name == "thermal":
        return thermal(
            since=str(args["since"]),
            until=args.get("until"),
            dry_run=bool(args.get("dry_run", True)),
        )
    if name == "apply":
        return apply_dry_run(profile=args.get("profile"))
    if name == "heat_hours":
        return heat_hours(
            diff=bool(args.get("diff", True)),
            record=bool(args.get("record", False)),
            mode=args.get("mode"),
            entity=args.get("entity"),
        )
    return f"error: unknown tool {name!r}"
