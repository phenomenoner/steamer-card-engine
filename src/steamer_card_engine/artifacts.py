"""Publish an immutable local JSON file after the complete document has been written."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def write_new_json(path: Path, document: dict) -> None:
    pending = None
    try:
        with NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w", delete=False) as file:
            pending = Path(file.name)
            json.dump(document, file, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            file.write("\n")
        os.link(pending, path)
    finally:
        if pending is not None:
            pending.unlink()
