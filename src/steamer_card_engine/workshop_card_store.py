"""Versioned, local catalog of declarative workshop card presets."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from typing import Any

from .card_program import ProgramError, identifier, integer
from .workshop_plan import CARD_SCHEMA as CARD_SCHEMA, preview_card as preview_card

class WorkshopCardStore:
    """Immutable card versions in a caller-selected SQLite database."""

    def __init__(self, database: Path):
        if not isinstance(database, Path):
            raise TypeError("database must be a Path")
        self.database = database
        with closing(self._connect()) as connection, connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS workshop_cards (
                card_id TEXT NOT NULL, version INTEGER NOT NULL,
                document_json TEXT NOT NULL, result_json TEXT NOT NULL,
                PRIMARY KEY (card_id, version)
            )""")

    def _connect(self):
        return sqlite3.connect(self.database, timeout=30)

    def save(self, document: Any) -> dict:
        result = preview_card(document)
        normalized = {key: result[key] for key in ("schema", "id", "version", "title", "base", "values")}
        data = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        result_json = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT document_json, result_json FROM workshop_cards WHERE card_id = ? AND version = ?",
                (result["id"], result["version"]),
            ).fetchone()
            if row is None:
                connection.execute("INSERT INTO workshop_cards VALUES (?, ?, ?, ?)",
                                   (result["id"], result["version"], data, result_json))
                return result
            if row[0] != data:
                raise ProgramError("CARD_VERSION_CONFLICT", "card.version", "Card version already exists")
            return json.loads(row[1])

    def read(self, card_id: str, version: int) -> dict:
        identifier(card_id, "card.id")
        integer(version, "card.version", 1, 2**53 - 1)
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT result_json FROM workshop_cards WHERE card_id = ? AND version = ?",
                (card_id, version),
            ).fetchone()
        if row is None:
            raise ProgramError("UNKNOWN_CARD", "card.id", "Card version not found")
        return json.loads(row[0])

    def list(self) -> list[dict]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT result_json FROM workshop_cards ORDER BY card_id, version"
            ).fetchall()
        return [json.loads(row[0]) for row in rows]
