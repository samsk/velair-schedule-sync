"""Build the standalone Windows console executable."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
NAME = "velair-schedule-sync"
DATA = ("AGENTS.md", "SETUP.md", "schedule.example.yaml", "yaml/LICENSE")


def build() -> Path:
    """Freeze the CLI and return the validated artifact path."""
    if sys.platform != "win32":
        raise SystemExit("Run with Windows Python or make pack-windows.")
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=dist) as temp:
        command = [
            sys.executable, "-m", "PyInstaller", "--onefile", "--console",
            "--name", NAME, "--noconfirm", "--distpath", temp,
            "--workpath", str(Path(temp) / "build"), "--specpath", temp,
            "--python-option", "X utf8",
            "--collect-all", "tzdata", "--exclude-module", "yaml.cyaml",
        ]
        for item in DATA:
            command.extend(("--add-data", f"{ROOT / item}:{Path(item).parent}"))
        subprocess.run([*command, str(ROOT / "sync.py")], cwd=ROOT, check=True)
        artifact = Path(temp) / f"{NAME}.exe"
        with artifact.open("rb") as stream:
            if stream.read(2) != b"MZ" or artifact.stat().st_size < 1_000_000:
                raise ValueError("Invalid Windows executable")
        dest = dist / artifact.name
        os.replace(artifact, dest)
    return dest


if __name__ == "__main__":
    print(f"wrote {build()}")
