"""Durable local records for offline workshop activations and replays."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .card_program import ProgramError, identifier


def _json(value, path: str) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ProgramError("INVALID_JSON", path, "Expected JSON-compatible data") from exc


def _object(value, path: str) -> dict:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ProgramError("EXPECTED_TABLE", path, "Expected an object with string keys")
    return value


class WorkshopRunStore:
    """SQLite store; the caller chooses and owns the database location."""

    def __init__(self, database: Path):
        if not isinstance(database, Path):
            raise TypeError("database must be a Path")
        self.database = database
        with closing(self._connect()) as connection, connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS workshop_runs (
                activation_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
                request_json TEXT NOT NULL, plans_json TEXT NOT NULL, replay_json TEXT
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS workshop_controls (
                activation_id TEXT NOT NULL, operation_id TEXT NOT NULL,
                seq INTEGER NOT NULL, request_json TEXT NOT NULL, receipt_json TEXT NOT NULL,
                PRIMARY KEY (activation_id, operation_id), UNIQUE(activation_id, seq)
            )""")

    def _connect(self):
        return sqlite3.connect(self.database, timeout=30)

    @staticmethod
    def _result(row) -> dict:
        activation_id, request_id, request_json, plans_json, replay_json = row
        request = json.loads(request_json)
        result = {"activationId": activation_id, "requestId": request_id, "source": request["source"],
                  "request": request, "planIds": json.loads(plans_json),
                  "status": "completed" if replay_json is not None else "waiting"}
        if replay_json is not None:
            replay = json.loads(replay_json)
            for seq, frame in enumerate(replay["frames"], 1):
                frame["seq"] = seq
            result["replay"] = replay
        return result

    def _loaded(self, connection, row) -> dict:
        activation = self._result(row)
        events = connection.execute(
            "SELECT receipt_json FROM workshop_controls WHERE activation_id = ? ORDER BY seq",
            (activation["activationId"],),
        )
        activation["controls"] = [json.loads(event[0]) for event in events]
        return activation

    def control(self, activation_id: str, operation_id: str, request: dict, confirm) -> dict:
        request_json = _json(request, "operation")
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM workshop_runs WHERE activation_id = ?", (activation_id,)).fetchone()
            if row is None:
                raise ProgramError("UNKNOWN_ACTIVATION", "activationId", "Activation not found")
            existing = connection.execute(
                "SELECT request_json FROM workshop_controls WHERE activation_id = ? AND operation_id = ?",
                (activation_id, operation_id),
            ).fetchone()
            activation = self._loaded(connection, row)
            if existing is not None:
                if existing[0] != request_json:
                    raise ProgramError("OPERATION_CONFLICT", "requestId", "操作識別已用於不同的請求。")
                return activation
            effect = confirm(activation, request)
            seq = len(activation["controls"]) + 1
            receipt = {**effect, "seq": seq, "operationId": operation_id}
            connection.execute("INSERT INTO workshop_controls VALUES (?, ?, ?, ?, ?)",
                               (activation_id, operation_id, seq, request_json, _json(receipt, "receipt")))
            activation["controls"].append(receipt)
            return activation

    def activate(self, request_id: str, request: dict, plan_ids: dict[str, str]) -> dict:
        identifier(request_id, "requestId")
        _object(request, "request")
        identifier(request.get("source"), "request.source")
        _object(plan_ids, "planIds")
        if not plan_ids:
            raise ProgramError("REQUIRED_FIELD", "planIds", "At least one plan is required")
        for key, value in plan_ids.items():
            identifier(key, "planIds")
            identifier(value, f"planIds.{key}")
        request_json, plans_json = _json(request, "request"), _json(plan_ids, "planIds")
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM workshop_runs WHERE request_id = ?", (request_id,)).fetchone()
            if row is None:
                activation_id = uuid4().hex
                connection.execute("INSERT INTO workshop_runs VALUES (?, ?, ?, ?, NULL)",
                                   (activation_id, request_id, request_json, plans_json))
                row = (activation_id, request_id, request_json, plans_json, None)
            elif row[2] != request_json or row[3] != plans_json:
                raise ProgramError("ACTIVATION_CONFLICT", "requestId", "Request ID already used with different inputs")
            return self._loaded(connection, row)

    def read(self, activation_id: str) -> dict:
        identifier(activation_id, "activationId")
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM workshop_runs WHERE activation_id = ?", (activation_id,)).fetchone()
            if row is None:
                raise ProgramError("UNKNOWN_ACTIVATION", "activationId", "Activation not found")
            return self._loaded(connection, row)

    def complete(self, activation_id: str, replay: dict, *, control_count: int | None = None) -> dict:
        identifier(activation_id, "activationId")
        _object(replay, "replay")
        identifier(replay.get("replayId"), "replay.replayId")
        source = _object(replay.get("source"), "replay.source")
        identifier(source.get("id"), "replay.source.id")
        frames = replay.get("frames")
        if not isinstance(frames, list) or not frames:
            raise ProgramError("INVALID_FRAMES", "replay.frames", "Expected a non-empty array of frames")
        replay_json = _json(replay, "replay")
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM workshop_runs WHERE activation_id = ?", (activation_id,)).fetchone()
            if row is None:
                raise ProgramError("UNKNOWN_ACTIVATION", "activationId", "Activation not found")
            activation = self._loaded(connection, row)
            if row[4] is None and control_count is not None and control_count != len(activation["controls"]):
                raise ProgramError("CONTROL_CHANGED", "activationId", "操作狀態已更新。請重讀執行紀錄後再試。")
            if source["id"] != activation["source"]:
                raise ProgramError("SOURCE_MISMATCH", "replay.source.id", "Replay source differs from activation")
            for index, frame in enumerate(frames):
                path = f"replay.frames.{index}"
                _object(frame, path)
                if "seq" in frame:
                    raise ProgramError("INVALID_FRAME", f"{path}.seq", "Sequence is assigned by the store")
                runs = frame.get("runs")
                if not isinstance(runs, list):
                    raise ProgramError("INVALID_RUNS", f"{path}.runs", "Expected an array of runs")
                plans = {}
                for run in runs:
                    _object(run, f"{path}.runs")
                    template = _object(run.get("template"), f"{path}.runs.template")
                    key = identifier(template.get("id"), f"{path}.runs.template.id")
                    plan = identifier(run.get("planId"), f"{path}.runs.planId")
                    if key in plans:
                        raise ProgramError("DUPLICATE_PLAN", f"{path}.runs", "Duplicate blueprint")
                    plans[key] = plan
                if plans != activation["planIds"]:
                    raise ProgramError("PLAN_MISMATCH", f"{path}.runs", "Replay plans differ from activation")
            if row[4] is not None and row[4] != replay_json:
                raise ProgramError("REPLAY_CONFLICT", "replay", "Activation already has a different replay")
            if row[4] is None:
                connection.execute("UPDATE workshop_runs SET replay_json = ? WHERE activation_id = ?",
                                   (replay_json, activation_id))
                row = (*row[:4], replay_json)
            return self._loaded(connection, row)
