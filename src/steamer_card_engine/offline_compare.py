"""Compare completed CLI replays under the same offline inputs."""

import re
from itertools import zip_longest

from steamer_card_engine.card_program import ProgramError


CONTEXT = ("origin", "source_hash", "scenario_hash", "target_profile_hash", "fill_model")
OUTCOMES = ("cash", "positions", "orders", "counts")


def _validate(value: object, side: str) -> dict:
    if not isinstance(value, dict) or (
        value.get("schema_version") != "1"
        or value.get("phase") != "replay"
        or value.get("status") != "ok"
        or value.get("mode") != "offline_paper"
        or type(value.get("broker_mutations")) is not int
        or value["broker_mutations"] != 0
    ):
        raise ProgramError("INVALID_REPLAY_RESULT", side, "Expected a completed offline CLI replay")
    for key in ("plan_id", "scenario_hash", "target_profile_hash"):
        if not isinstance(value.get(key), str) or not re.fullmatch(r"[a-f0-9]{64}", value[key]):
            raise ProgramError("INVALID_REPLAY_IDENTITY", f"{side}.{key}",
                               "Expected a SHA-256 identity")
    if (value.get("origin") not in ("synthetic", "recorded_real")
            or not isinstance(value.get("fill_model"), str) or not value["fill_model"]):
        raise ProgramError("INVALID_REPLAY_CONTEXT", side, "Expected an origin and fill model")
    source = value.get("source_hash")
    if value["origin"] == "recorded_real" and (
        not isinstance(source, str) or not re.fullmatch(r"[a-f0-9]{64}", source)
    ):
        raise ProgramError("INVALID_REPLAY_IDENTITY", f"{side}.source_hash",
                           "A recorded replay requires its capture fingerprint")
    for key, expected in (
        ("cash", str), ("positions", dict), ("orders", list), ("counts", dict), ("trace", list),
    ):
        if not isinstance(value.get(key), expected):
            raise ProgramError("INVALID_REPLAY_OUTCOME", f"{side}.{key}",
                               f"Expected a {expected.__name__}")
    if any(not isinstance(event, dict) for event in value["trace"]):
        raise ProgramError("INVALID_REPLAY_OUTCOME", f"{side}.trace",
                           "Expected event objects in the trace")
    return value


def compare_replays(baseline: object, candidate: object) -> dict:
    left = _validate(baseline, "baseline")
    right = _validate(candidate, "candidate")
    result = {
        "baseline_plan": left["plan_id"], "candidate_plan": right["plan_id"], "diagnostics": [],
    }
    differences = [field for field in CONTEXT if left.get(field) != right.get(field)]
    if differences:
        return {
            **result, "status": "incompatible",
            "diagnostics": [
                ProgramError("REPLAY_CONTEXT_MISMATCH", field,
                             "Replay inputs or fill semantics differ").diagnostic()
                for field in differences
            ],
        }
    changed = {
        key: {"baseline": left[key], "candidate": right[key]}
        for key in OUTCOMES
        if left[key] != right[key]
    }
    trace_change = next(
        (
            {"index": index, "baseline": before, "candidate": after}
            for index, (before, after) in enumerate(zip_longest(left["trace"], right["trace"]))
            if before != after
        ),
        None,
    )
    return {
        **result, "status": "different" if changed or trace_change else "ok",
        "scenario_hash": left["scenario_hash"], "changes": changed,
        "first_trace_change": trace_change,
        "trace_lengths": {"baseline": len(left["trace"]), "candidate": len(right["trace"])},
    }
