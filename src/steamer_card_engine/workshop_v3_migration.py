"""Pure preview of exported v2 workshop histories; no storage effects."""

import json
from copy import deepcopy

from .card_program import ProgramError, digest
from .workshop_plan import BLUEPRINTS, blueprint_graph, compile_graph

SCHEMA = "steamer-workshop-history/v2"


def preview_migration(source, document):
    """Preview one exported web or desktop history, retaining per-row diagnostics."""
    if source not in ("web", "desktop-webview"):
        raise ValueError("source must be web or desktop-webview")
    if isinstance(document, str):
        try:
            document = json.loads(document)
        except (ValueError, RecursionError):
            document = None
    rows = []

    def invalid(path, code, message, detail_path=None):
        rows.append({"path": path, "status": "invalid", "diagnostic": {
            "code": code, "path": detail_path or path, "message": message}})

    if not isinstance(document, dict):
        invalid("$", "INVALID_DOCUMENT", "匯出資料必須是 JSON 物件。")
    elif "schema" in document and document["schema"] != SCHEMA:
        invalid("$.schema", "UNSUPPORTED_SCHEMA", "不支援的匯出版本。")
    else:
        history = "schema" in document
        decks = document.get("decks") if history else document
        if not isinstance(decks, dict):
            invalid("$.decks", "INVALID_HISTORY", "組合歷史必須是物件。")
        else:
            for key, entries in decks.items():
                path = f"$.decks.{key}" if history else f"$.{key}"
                if key not in BLUEPRINTS:
                    invalid(path, "UNKNOWN_BLUEPRINT", "不支援的藍圖。")
                    continue
                if history and (not isinstance(entries, list) or not entries):
                    invalid(path, "INVALID_HISTORY", "版本歷史必須是非空陣列。")
                    continue
                prior = 0
                for index, candidate in enumerate(entries if history else [entries]):
                    row_path = f"{path}[{index}]" if history else path
                    try:
                        graph = blueprint_graph(key, deepcopy(candidate))
                        if graph["version"] <= prior:
                            raise ProgramError("VERSION_ORDER", "version", "版本必須遞增。")
                        compiled = compile_graph(graph)["plan"]
                        graph["name"] = compiled["name"]
                        normalized = {item["id"]: item["values"] for item in compiled["cards"]}
                        for card in graph["cards"]:
                            card["values"] = normalized[card["id"]]
                        # 48 hex digits keep the longest blueprint alias below the 80-char limit.
                        graph["id"] = f"import-{key}-{digest(graph)[:48]}"
                        compile_graph(graph)
                        rows.append({"path": row_path, "status": "valid", "deck": graph})
                        prior = graph["version"]
                    except ProgramError as error:
                        invalid(row_path, error.code, error.message, f"{row_path}.{error.path}")
                    except (TypeError, ValueError, KeyError, RecursionError):
                        invalid(row_path, "INVALID_ROW", "無法解析此組合版本。")
    result = {"source": source, "rows": rows}
    return {"preview_id": digest(result), **result}
