#!/usr/bin/env python3
"""Build the platform-neutral zipapp dist/velair-schedule-sync.py."""

from __future__ import annotations

import shutil
import stat
import sys
import zipapp
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
OUT = DIST / "velair-schedule-sync.py"

LIB_MODULES = [
    "__init__.py",
    "agent_tools.py",
    "climate_profiles.py",
    "collect.py",
    "config.py",
    "cs_api.py",
    "ha.py",
    "hc_profile.py",
    "heat_hours.py",
    "helpers.py",
    "history.py",
    "lint.py",
    "mcp_stdio.py",
    "outdoor_bias.py",
    "paths.py",
    "resolve.py",
    "thermal.py",
    "timeutil.py",
    "velair_api.py",
]

DOCS = ["AGENTS.md", "SETUP.md", "schedule.example.yaml"]
YAML_SKIP = {"cyaml.py", "LICENSE"}


def build(dest: Path = OUT) -> Path:
    """Create the zipapp.

    Args:
        dest: Output path.
    Returns:
        Path to the written zipapp.
    """
    stage = ROOT / "dist" / "_stage"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    (stage / "__main__.py").write_text(
        'from sync import main\n\nraise SystemExit(main())\n',
        encoding="utf-8",
    )
    shutil.copy2(ROOT / "sync.py", stage / "sync.py")

    lib_dest = stage / "lib"
    lib_dest.mkdir()
    for name in LIB_MODULES:
        shutil.copy2(ROOT / "lib" / name, lib_dest / name)

    yaml_src = ROOT / "yaml"
    yaml_dest = stage / "yaml"
    yaml_dest.mkdir()
    for path in yaml_src.iterdir():
        if path.name in YAML_SKIP or path.suffix != ".py":
            continue
        shutil.copy2(path, yaml_dest / path.name)
    shutil.copy2(yaml_src / "LICENSE", stage / "PyYAML-LICENSE")

    for name in DOCS:
        shutil.copy2(ROOT / name, stage / name)

    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    zipapp.create_archive(
        stage,
        dest,
        interpreter="/usr/bin/env python3",
        main=None,
    )
    dest.chmod(dest.stat().st_mode | stat.S_IEXEC)
    shutil.rmtree(stage)

    # Guard: no binary archive members, no cyaml.
    with zipfile.ZipFile(dest) as zf:
        names = zf.namelist()
        bad = [
            n
            for n in names
            if n.endswith((".so", ".pyd", ".dll", ".dylib")) or n.endswith("cyaml.py")
        ]
        if bad:
            raise SystemExit(f"binary or cyaml members: {bad}")
        if "yaml/__init__.py" not in names:
            raise SystemExit("missing yaml package in zipapp")
        if "lib/mcp_stdio.py" not in names:
            raise SystemExit("missing mcp_stdio in zipapp")
    print(f"wrote {dest}")
    return dest


def main(argv: list[str] | None = None) -> int:
    """CLI entry.

    Args:
        argv: Optional args.
    Returns:
        Exit code.
    """
    build()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
