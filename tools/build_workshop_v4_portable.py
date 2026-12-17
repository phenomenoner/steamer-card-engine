"""Assemble and verify a private V4 Windows folder from locked local inputs."""
import argparse
import importlib.metadata as metadata
import json
from pathlib import Path
import shutil
import sys
from zipfile import ZipFile

from build_workshop_v3_portable import ROOT, runtime_dependencies, sha

SCHEMA = "steamer-v4-local-folder/v1"
PYTHON_VERSION = "3.13.17"
PYTHON_SHA256 = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
REQUIRED = (".agents/skills/steamer-authoring/SKILL.md", "docs/designs/workbench-v4-authoring.md", "src/steamer_card_engine/workshop_v4_cli.py")

def build(output, runtime_archive, binary):
    if output.exists():
        raise ValueError("Output already exists; choose a new directory")
    if sha(runtime_archive) != PYTHON_SHA256:
        raise ValueError("Expected pinned Python 3.13.17 x64 embeddable ZIP")
    if not binary.is_file() or binary.read_bytes()[:2] != b"MZ":
        raise ValueError("Expected a Windows Tauri executable built with portable-v4")
    if not (ROOT / "frontend/dist/index.html").is_file():
        raise ValueError("Build frontend/dist first")
    for name in REQUIRED:
        if not (ROOT / name).is_file():
            raise ValueError(f"Required V4 input missing: {name}")
    examples = sorted((ROOT / "examples/offline").glob("workshop-v4-*"))
    if not examples or not all(p.is_file() for p in examples):
        raise ValueError("At least one V4 offline authoring example is required")
    deps = runtime_dependencies()
    output.mkdir(parents=True)
    with ZipFile(runtime_archive) as archive:
        for item in archive.infolist():
            if item.is_dir() or Path(item.filename).name != item.filename or "\\" in item.filename:
                raise ValueError("Unexpected path in pinned runtime archive")
            target = output / "python" / item.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(item))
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
    shutil.copytree(ROOT / "frontend/dist", output / "frontend/dist")
    shutil.copytree(ROOT / "examples", output / "examples", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(ROOT / ".agents/skills/steamer-authoring", output / ".agents/skills/steamer-authoring", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    target_doc = output / "docs/designs/workbench-v4-authoring.md"
    target_doc.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "docs/designs/workbench-v4-authoring.md", target_doc)
    (output / "START_HERE.md").write_text(
        "# Steamer 0.4 · 作者工坊\n\n"
        "開啟 `steamer-workbench.exe`，在組合目錄建立作者連接。\n\n"
        "[操作手冊](docs/designs/workbench-v4-authoring.md) · [作者 Skill](.agents/skills/steamer-authoring/SKILL.md)\n",
        encoding="utf-8",
    )
    shutil.copy2(binary, output / "steamer-workbench.exe")
    shutil.copy2(ROOT / "tools/workshop_v4_portable_entry.py", output / "workshop_v4_portable_entry.py")
    shutil.copy2(ROOT / "LICENSE", output / "LICENSE")
    files = {p.relative_to(output).as_posix(): sha(p) for p in sorted(output.rglob("*")) if p.is_file()}
    manifest = {"schema": SCHEMA, "python_version": PYTHON_VERSION, "python_archive_sha256": PYTHON_SHA256,
                "binary_sha256": sha(binary), "builder_python": sys.version, "dependencies": {n: d.version for n, d in sorted(deps.items())},
                "uv_lock_sha256": sha(ROOT / "uv.lock"), "files": files}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return verify(output)

def verify(output):
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema") != SCHEMA or manifest.get("python_archive_sha256") != PYTHON_SHA256:
        raise ValueError("Unsupported manifest or runtime")
    files = {p.relative_to(output).as_posix(): sha(p) for p in output.rglob("*") if p.is_file() and p != output / "manifest.json"}
    if files != manifest.get("files"):
        raise ValueError("File inventory or SHA-256 mismatch")
    if any(name not in files for name in (*REQUIRED, "START_HERE.md")) or not any(n.startswith("examples/offline/workshop-v4-") for n in files):
        raise ValueError("V4 authoring inputs missing")
    return {"files": len(files), "dependencies": manifest["dependencies"], "manifest_sha256": sha(output / "manifest.json")}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    pack = sub.add_parser("build")
    pack.add_argument("--output", type=Path, required=True)
    pack.add_argument("--runtime-archive", type=Path, required=True)
    pack.add_argument("--binary", type=Path, required=True)
    check = sub.add_parser("verify")
    check.add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        result = build(args.output.resolve(), args.runtime_archive.resolve(), args.binary.resolve()) if args.command == "build" else verify(args.folder.resolve())
        print(json.dumps(result, indent=2, sort_keys=True))
    except (OSError, ValueError, metadata.PackageNotFoundError) as exc:
        parser.exit(2, f"V4 portable: {exc}\n")

if __name__ == "__main__":
    main()
