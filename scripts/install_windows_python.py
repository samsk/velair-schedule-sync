"""Install embedded Windows Python into the Wine image."""

import hashlib
import io
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile


def install(dest: Path) -> None:
    """Download and unpack verified Python into dest."""
    url = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip"
    with urlopen(url, timeout=60) as response:
        archive = response.read()
    if hashlib.sha256(archive).hexdigest() != (
        "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
    ):
        raise ValueError("Windows Python checksum mismatch")
    with ZipFile(io.BytesIO(archive)) as bundle:
        bundle.extractall(dest)
    with ZipFile(dest / "python312.zip") as stdlib:
        stdlib.extractall(dest / "Lib")
    (dest / "python312.zip").unlink()
    (dest / "python312._pth").unlink()
    # Use platform's fallback on Wine.
    (dest / "_wmi.pyd").unlink()


if __name__ == "__main__":
    install(Path("/opt/windows-python"))
