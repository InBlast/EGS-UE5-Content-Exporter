"""Build the portable Windows source ZIP and SHA-256 sidecar using only Python."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
PACKAGE = "egs_ue_downloader"
FILES = ("LICENSE", "README.md", "pyproject.toml", "egs-ue.bat", "run_gui.bat")
MODULES = (
    "__init__", "__main__", "activity", "cli", "core", "dialogs", "gui",
    "recovery", "safety", "transfers",
)


def _check_path(path: Path, *, directory: bool = False) -> None:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not directory and info.st_nlink != 1)):
        raise ValueError(f"Expected an unlinked {'directory' if directory else 'file'}: {path}")


def build(output: Path = DIST) -> Path:
    _check_path(ROOT / PACKAGE, directory=True)
    files = FILES + tuple(f"{PACKAGE}/{module}.py" for module in MODULES)
    for name in files:
        _check_path(ROOT / name)

    # Never import application code to build an archive.
    init = (ROOT / PACKAGE / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'''^__version__\s*=\s*["']([0-9][a-zA-Z0-9.+-]*)["']''', init, re.M)
    if not match:
        raise ValueError("Expected a literal package __version__")
    stem = f"egs-ue-content-tool-{match[1]}-portable"
    output.mkdir(exist_ok=True)
    _check_path(output, directory=True)
    with TemporaryDirectory(dir=output) as work:
        archive = Path(work) / f"{stem}.zip"
        with ZipFile(archive, "w") as bundle:
            for name in files:
                # Fix line endings, timestamps and permissions across checkout platforms.
                data = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
                if name.endswith(".bat"):
                    data = data.replace(b"\n", b"\r\n")
                member = ZipInfo(f"{stem}/{name}", (2000, 1, 1, 0, 0, 0))
                member.create_system = 3
                member.external_attr = 0o100644 << 16
                bundle.writestr(member, data)  # Store without zlib version dependencies.
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        checksum = archive.with_suffix(".zip.sha256")
        checksum.write_text(f"{digest}  {archive.name}\n", encoding="ascii", newline="\n")
        result = archive.replace(output / archive.name)
        checksum.replace(output / checksum.name)
    return result


if __name__ == "__main__":
    print(build())
