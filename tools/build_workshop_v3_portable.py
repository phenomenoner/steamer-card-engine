"""Assemble and verify a local V3 folder using an existing embed runtime and locked venv."""
import argparse
import hashlib
import importlib.metadata as metadata
import json
from pathlib import Path
import shutil
import sys
import tomllib
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "steamer-v3-local-folder/v1"

def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def runtime_dependencies():
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked = {canonicalize_name(p["name"]): p["version"] for p in lock["package"]}
    pending, seen = ["fastapi", "uvicorn"], {}
    while pending:
        name = canonicalize_name(pending.pop())
        if name in seen:
            continue
        dist = metadata.distribution(name)
        if locked.get(name) != dist.version:
            raise ValueError(f"Installed {name} {dist.version} differs from uv.lock {locked.get(name)}")
        seen[name] = dist
        for dep in dist.requires or []:
            req = Requirement(dep)
            if not req.marker or req.marker.evaluate({"extra": ""}):
                pending.append(req.name)
    return seen

def build(output, runtime, binary):
    if output.exists():
        raise ValueError("Output already exists; choose a new directory")
    if not (runtime / "python.exe").is_file() or not (runtime / "python313.zip").is_file():
        raise ValueError("Expected a Python 3.13 Windows embeddable runtime")
    if not binary.is_file() or binary.read_bytes()[:2] != b"MZ":
        raise ValueError("Expected an existing Windows Tauri executable")
    frontend = ROOT / "frontend/dist"
    if not (frontend / "index.html").is_file():
        raise ValueError("Build frontend/dist first")
    deps = runtime_dependencies()
    output.mkdir(parents=True)
    shutil.copytree(runtime, output / "python")
    (output / "python/python313._pth").write_text("python313.zip\n.\nLib\\site-packages\n..\\src\n", encoding="ascii")
    site = output / "python/Lib/site-packages"
    site.mkdir(parents=True)
    for dist in deps.values():
        for item in dist.files or []:
            path = Path(str(item))
            if path.is_absolute() or ".." in path.parts or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            source = Path(dist.locate_file(item))
            if source.is_file():
                target = site / path
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
    shutil.copytree(ROOT / "src/steamer_card_engine", output / "src/steamer_card_engine", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(frontend, output / "frontend/dist")
    for name in ("examples",):
        if (ROOT / name).is_dir():
            shutil.copytree(ROOT / name, output / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("runs", "comparisons"):
        (output / name).mkdir()
    shutil.copy2(binary, output / "steamer-workbench.exe")
    shutil.copy2(ROOT / "tools/workshop_v3_portable_entry.py", output / "workshop_v3_portable_entry.py")
    shutil.copy2(ROOT / "LICENSE", output / "LICENSE")
    files = {p.relative_to(output).as_posix(): sha(p) for p in sorted(output.rglob("*")) if p.is_file()}
    manifest = {"schema": SCHEMA, "dependencies": {n: d.version for n, d in sorted(deps.items())}, "uv_lock_sha256": sha(ROOT / "uv.lock"), "files": files}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return verify(output)

def verify(output):
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema") != SCHEMA:
        raise ValueError("Unsupported manifest")
    files = {p.relative_to(output).as_posix(): sha(p) for p in output.rglob("*") if p.is_file() and p != output / "manifest.json"}
    if files != manifest.get("files"):
        raise ValueError("File inventory or SHA-256 mismatch")
    return {"files": len(files), "dependencies": manifest["dependencies"], "manifest_sha256": sha(output / "manifest.json")}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    pack = sub.add_parser("build")
    pack.add_argument("--output", type=Path, required=True)
    pack.add_argument("--runtime", type=Path, required=True)
    pack.add_argument("--binary", type=Path, required=True)
    check = sub.add_parser("verify")
    check.add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        result = build(args.output.resolve(), args.runtime.resolve(), args.binary.resolve()) if args.command == "build" else verify(args.folder.resolve())
        print(json.dumps(result, indent=2, sort_keys=True))
    except (OSError, ValueError, metadata.PackageNotFoundError) as exc:
        parser.exit(2, f"V3 portable: {exc}\n")

if __name__ == "__main__":
    main()
