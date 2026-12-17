"""Assemble and verify the unsigned Windows offline workbench candidate."""

import argparse
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
PYTHON_VERSION = "3.13.17"
PYTHON_SHA256 = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
SCHEMA = "steamer-windows-portable/v1"
APP = "steamer-workbench.exe"
MANIFEST = "manifest.json"
WORKER_MODULES = (
    "__init__.py", "card_program.py", "demo_workbench.py", "offline_replay.py",
    "offline_session.py", "taiwan_market.py",
)
FIXTURES = ("tw-oco.toml", "tw-oco-exit.json", "tw-fixture-v1.json")
README = """Steamer Workbench offline candidate (Windows x64)

Extract the entire ZIP into a new folder. Leave the python, src and examples
folders alongside steamer-workbench.exe, then open the EXE. A compatible
Microsoft Edge WebView2 runtime and Windows Universal CRT must already be
installed. The sample replay uses bundled synthetic market data.

This unsigned candidate is for local verification. It has no installer,
background service, or automatic updater. Keep draft exports outside the
application folder. Close the workbench before switching versions. To remove
this portable copy, close it and remove its extracted folder. Windows may
retain WebView settings for this application.
"""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def package_entries(binary: Path, python_archive: Path) -> dict[str, bytes]:
    executable = binary.read_bytes()
    if not executable.startswith(b"MZ"):
        raise ValueError("Expected a Windows executable built with portable-python")
    runtime = python_archive.read_bytes()
    if digest(runtime) != PYTHON_SHA256:
        raise ValueError(f"Expected the pinned Python {PYTHON_VERSION} x64 embeddable ZIP")

    with ZipFile(BytesIO(runtime)) as source:
        files = {f"python/{name}": source.read(name) for name in source.namelist()}
    pth = "python/python313._pth"
    files[pth] = files[pth].rstrip() + b"\r\n..\\src\r\n"
    files[APP] = executable
    files["README.txt"] = README.encode("utf-8")
    for name in (
        "LICENSE",
        *(f"src/steamer_card_engine/{module}" for module in WORKER_MODULES),
        *(f"examples/offline/{fixture}" for fixture in FIXTURES),
    ):
        files[name] = (ROOT / name).read_bytes()
    return files


def pack(binary: Path, python_archive: Path, output: Path, *, app_version: str | None = None) -> dict:
    files = package_entries(binary, python_archive)
    config = ROOT / "frontend/src-tauri/tauri.conf.json"
    version = app_version or json.loads(config.read_text(encoding="utf-8"))["version"]
    manifest = {
        "schema": SCHEMA,
        "app_version": version,
        "python_version": PYTHON_VERSION,
        "files": {name: digest(data) for name, data in files.items()},
    }
    with NamedTemporaryFile(dir=output.parent, suffix=".zip", delete=False) as temporary:
        pending = Path(temporary.name)
    try:
        with ZipFile(pending, "w", compression=ZIP_DEFLATED) as archive:
            for name, data in sorted(files.items()):
                archive.writestr(name, data)
            archive.writestr(MANIFEST, json.dumps(manifest, sort_keys=True, indent=2) + "\n")
        verify(pending)
        os.link(pending, output)
    finally:
        pending.unlink()
    return manifest


def verify(path: Path) -> dict:
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read(MANIFEST))
        if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
            raise ValueError("Unsupported portable manifest")
        files = manifest.get("files")
        if not isinstance(files, dict) or not {APP, "python/python.exe"} <= files.keys():
            raise ValueError("Incomplete portable manifest")
        names = archive.namelist()
        if len(names) != len(set(names)) or set(names) != set(files) | {MANIFEST}:
            raise ValueError("Portable archive entries do not match the manifest")
        for name, expected in files.items():
            entry = PurePosixPath(name)
            if (
                entry.is_absolute() or ".." in entry.parts or entry.as_posix() != name
                or ":" in name or "\\" in name
            ):
                raise ValueError(f"Invalid archive path: {name}")
            if digest(archive.read(name)) != expected:
                raise ValueError(f"Portable archive hash mismatch: {name}")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("pack", help="Assemble from a portable build and pinned CPython")
    create.add_argument("--binary", type=Path, required=True)
    create.add_argument("--python-archive", type=Path, required=True)
    create.add_argument("--output", type=Path, required=True)
    create.add_argument("--app-version", help="ProductVersion read from the Windows executable")
    check = commands.add_parser("verify", help="Verify ZIP entries against their manifest")
    check.add_argument("archive", type=Path)
    args = parser.parse_args()
    try:
        result = (
            pack(args.binary, args.python_archive, args.output, app_version=args.app_version)
            if args.command == "pack"
            else verify(args.archive)
        )
    except (BadZipFile, KeyError, OSError, ValueError) as error:
        parser.exit(2, f"Portable workbench: {error}\n")
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
