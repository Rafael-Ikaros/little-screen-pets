"""Build the standalone Windows x64 Studio ZIP with a Windows Python and pip."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
PYTHON_VERSION = "3.13.17"
PYTHON_URL = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-embed-amd64.zip"
PYTHON_SHA256 = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
ARCHIVE = "little-screen-pets-studio-windows-x64.zip"
CHECKSUM = "SHA256SUMS.txt"
MAX_BYTES = 35 * 1024**2
PAYLOAD = {
    "studio/portable-start.cmd": "Start Studio.cmd",
    "studio/PORTABLE.md": "README.zh-CN.md",
    **{path: path for path in (
        "studio/demo_sequence.py",
        "studio/pipeline.py",
        "studio/preview_webm.py",
        "studio/project.py",
        "studio/sequences.py",
        "studio/server.py",
        "studio/video.py",
        "studio/video_demo.py",
        "studio/ui/app.js",
        "studio/ui/index.html",
        "studio/ui/style.css",
        "studio/ui/video.js",
        "firmware/images/patrol-128mhz.hex",
        "tools/build_patrol_pack.py",
        "tools/build_video_pack.py",
        "tools/nor_flash_tool.py",
        "tools/nor_flash_fast.bin",
    )},
}


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stage_python(work, runtime, archive):
    if archive is None:
        archive = work / "python-embed.zip"
        with urlopen(PYTHON_URL, timeout=60) as source, archive.open("wb") as output:
            shutil.copyfileobj(source, output)
    if sha256(archive) != PYTHON_SHA256:
        raise ValueError(f"SHA-256 mismatch for the official Python archive: {archive}")
    with ZipFile(archive) as package:
        package.extractall(runtime)
    # Resolve only bundled paths, without site initialization or user .pth files.
    (runtime / "python313._pth").write_text(
        "python313.zip\n.\nLib/site-packages\n..\n", encoding="ascii"
    )


def stage_dependencies(runtime):
    target = runtime / "Lib/site-packages"
    # The build interpreter can be 3.12. Resolve wheels for the bundled CPython.
    subprocess.run(
        [
            sys.executable, "-m", "pip", "--disable-pip-version-check", "install",
            "--no-input", "--no-compile", "--no-warn-conflicts", "--only-binary=:all:",
            "--platform", "win_amd64", "--implementation", "cp",
            "--python-version", PYTHON_VERSION, "--abi", "cp313",
            "--target", str(target), "-r", str(ROOT / "studio/requirements-portable.txt"),
        ],
        check=True,
    )
    if (target / "cv2").exists():
        raise ValueError("OpenCV is not a Studio portable dependency")


def include_file(relative):
    if relative.parts[:3] != ("python", "Lib", "site-packages"):
        return True
    package, *parts = relative.parts[3:]
    # pip entry points refer to the build interpreter. NumPy's test suite is development-only.
    return package not in {"bin", "Scripts"} and not (package == "numpy" and "tests" in parts[:-1])


def build(output, python_archive):
    missing = [source for source in PAYLOAD if not (ROOT / source).is_file()]
    if missing:
        raise FileNotFoundError("Missing portable runtime files: " + ", ".join(missing))
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".studio-build-", dir=output) as temporary:
        work = Path(temporary)
        stage = work / "stage"
        stage_python(work, stage / "python", python_archive)
        stage_dependencies(stage / "python")
        for source, destination in PAYLOAD.items():
            target = stage / destination
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / source, target)

        archive = work / ARCHIVE
        with ZipFile(archive, "w", compression=ZIP_DEFLATED, compresslevel=6) as bundle:
            for file in sorted(stage.rglob("*")):
                if file.is_file():
                    relative = file.relative_to(stage)
                    if include_file(relative):
                        bundle.write(file, relative.as_posix())
        size = archive.stat().st_size
        if size >= MAX_BYTES:
            raise ValueError(f"Portable ZIP is {size:,} bytes; must be under 35 MiB")
        checksum = work / CHECKSUM
        checksum.write_text(f"{sha256(archive)}  {ARCHIVE}\n", encoding="ascii", newline="\n")
        archive.replace(output / archive.name)
        checksum.replace(output / checksum.name)

    print(f"{output / ARCHIVE} ({size:,} bytes)")
    print(output / checksum.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Directory for the ZIP and its SHA-256 file")
    parser.add_argument("--python-archive", type=Path, help="Reuse the official embed ZIP after checking SHA-256")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("run on Windows so pip evaluates Windows dependency markers")
    try:
        build(args.output.resolve(), args.python_archive)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Build failed: {exc}\n")


if __name__ == "__main__":
    main()
