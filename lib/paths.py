"""Resolve the house directory beside the script or zipapp."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

# Source-tree root when running from a checkout (lib/paths.py -> repo).
_SOURCE_ROOT = Path(__file__).resolve().parents[1]


def app_dir() -> Path:
    """Directory that holds schedule.yaml and .env.

    Returns:
        Path next to the script, zipapp, or executable.
    """
    entry = sys.executable if getattr(sys, "frozen", False) else sys.argv[0]
    return Path(entry).resolve().parent


def bundled_text(name: str) -> str:
    """Read a text file packed with the zipapp or from the source tree.

    Args:
        name: Basename such as AGENTS.md.
    Returns:
        File text.
    """
    if getattr(sys, "frozen", False):
        return (Path(getattr(sys, "_MEIPASS")) / name).read_text(encoding="utf-8")
    argv0 = Path(sys.argv[0]).resolve()
    if zipfile.is_zipfile(argv0):
        with zipfile.ZipFile(argv0) as zf:
            return zf.read(name).decode("utf-8")
    path = _SOURCE_ROOT / name
    if path.is_file():
        return path.read_text(encoding="utf-8")
    raise FileNotFoundError(name)


def is_zipapp() -> bool:
    """True when the entry script is a zipapp.

    Returns:
        Whether argv[0] is a zip file.
    """
    return zipfile.is_zipfile(Path(sys.argv[0]).resolve())
