"""Compare offline backups before reverting a workshop data directory."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

TABLES = {
    "v3_decks": (("id", "version"), ("deck", "evidence")),
    "v3_archived_decks": (("id", "version"), ()),
    "v3_profiles": (("id",), ("profile",)),
    "v3_runs": (("id",), ("plan", "binding", "state")),
    "v4_presets": (("id", "version"), ("document",)),
}


def _read(path):
    path = path.resolve(strict=True)
    if not path.is_file() or any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal", "-shm")):
        raise ValueError("Use a closed, consistent copy created by the workshop backup command")
    result = {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.row_factory = sqlite3.Row
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not set(TABLES) - {"v4_presets"} <= names or db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Expected a consistent workshop backup")
        for name, (keys, objects) in TABLES.items():
            result[name] = rows = {}
            if name not in names:
                continue
            for record in db.execute(f"SELECT * FROM {name}"):
                row = dict(record)
                for field in objects:
                    row[field] = json.loads(row[field])
                rows[tuple(row[key] for key in keys)] = row
    return result


def export_delta(baseline, current, output):
    """Write changed portable content and paper-run state; author credentials stay in the backup."""
    before, after = _read(baseline), _read(current)
    changes = {}
    for name, (keys, _) in TABLES.items():
        old, new = before[name], after[name]
        changed = [new[key] for key in sorted(new) if new[key] != old.get(key)]
        removed = [dict(zip(keys, key, strict=True)) for key in sorted(old.keys() - new.keys())]
        changes[name] = {"added_or_changed": changed, "removed": removed}
    if output.exists():
        raise FileExistsError("Choose a new delta filename")
    with TemporaryDirectory(prefix=".steamer-delta-", dir=output.parent) as temporary:
        stage = Path(temporary) / "delta.json"
        stage.write_text(json.dumps({"schema": "steamer-workshop-recovery-delta/v1", "changes": changes},
                                    ensure_ascii=False, indent=2), encoding="utf-8")
        if output.exists():
            raise FileExistsError("Choose a new delta filename")
        if os.name == "nt":
            stage.rename(output)
        else:
            output.hardlink_to(stage)
    return {"status": "ok", "counts": {name: len(row["added_or_changed"]) for name, row in changes.items()}}
