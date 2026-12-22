"""Build and smoke-test both Windows distributions without opening the GUI or EGS."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import venv
from zipfile import ZipFile

from build_portable import DIST, build


def main() -> None:
    if os.name != "nt":
        raise SystemExit("Release checks require Windows.")

    archive = build()
    with TemporaryDirectory(dir=DIST) as work:
        temp = Path(work)
        repeat = build(temp)
        digest = hashlib.sha256(repeat.read_bytes()).hexdigest()
        if archive.with_suffix(".zip.sha256").read_text(encoding="ascii") != f"{digest}  {archive.name}\n":
            raise ValueError("Portable builds differ or the checksum is invalid")
        with ZipFile(archive) as bundle:
            bundle.extractall(temp)
        source = temp / archive.stem

        def run(*command: str | Path, cwd: Path = temp) -> None:
            subprocess.run(command, cwd=cwd, check=True, stdin=subprocess.DEVNULL)

        # Build only from the extracted allowlist, never a dirty checkout or old build/.
        scripts = temp / "venv" / "Scripts"
        venv.create(scripts.parent, with_pip=True)
        python = scripts / "python.exe"
        pip = (python, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check")
        run(*pip, "wheel", "--no-deps", "--wheel-dir", temp, source)
        wheel, = temp.glob("*.whl")
        run(*pip, "install", "--no-index", "--no-deps", wheel)
        run(python, "-I", "-m", "egs_ue_downloader", "--help")
        run(python, "-I", "-c", "import egs_ue_downloader.gui")
        for command in ("egs-ue.exe", "egs-ue-gui.exe"):
            run(scripts / command, "--help")

        # Make the batch files use this interpreter, not the wheel environment.
        os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]
        os.environ.pop("PYTHONPATH", None)
        run(sys.executable, "-B", "-c", "import egs_ue_downloader.gui", cwd=source)
        for launcher in ("egs-ue.bat", "run_gui.bat"):
            run("cmd.exe", "/d", "/c", launcher, "--help", cwd=source)
        print(archive)
        print(wheel.replace(DIST / wheel.name))


if __name__ == "__main__":
    main()
