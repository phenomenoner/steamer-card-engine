"""Compare synthetic capability profiles against the same card requirements locally.

This is a declaration comparison, not an adapter, entitlement check, or execution service.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

REQUIRED_DIMENSIONS = frozenset({
    "market", "venue", "stream", "scope", "exchange_clock", "calendar_source",
    "quantity_unit", "account", "entitlement", "execution", "reference",
})


def _object(value: object, name: str, keys: set[str]) -> dict:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError(f"{name} must contain exactly {sorted(keys)}")
    return value


def _name(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")
    return value


def compare(document: dict) -> dict:
    """Exact-match requirements; null profile values mean unknown, never supported."""
    root = _object(document, "document", {"schema", "origin", "requirements", "profiles"})
    if root["schema"] != "steamer-market-capability-comparison/v1" or root["origin"] != "synthetic":
        raise ValueError("synthetic steamer-market-capability-comparison/v1 required")
    requirements = root["requirements"]
    if not isinstance(requirements, dict) or not REQUIRED_DIMENSIONS <= requirements.keys():
        raise ValueError("requirements must include every required dimension")
    for dimension, expected in requirements.items():
        _name(dimension, "requirement dimension")
        _name(expected, f"requirement {dimension}")
    profiles = root["profiles"]
    if not isinstance(profiles, list) or not profiles:
        raise ValueError("profiles must be a nonempty list")
    names = set()
    results = []
    for profile in profiles:
        _object(profile, "profile", {"id", "provenance", "dimensions"})
        profile_id = _name(profile["id"], "profile id")
        if profile_id in names:
            raise ValueError("duplicate profile id")
        names.add(profile_id)
        provenance = _name(profile["provenance"], "profile provenance")
        dimensions = profile["dimensions"]
        if not isinstance(dimensions, dict) or set(dimensions) != set(requirements):
            raise ValueError("profile dimensions must exactly match requirements")
        fields = []
        for key, expected in requirements.items():
            actual = dimensions[key]
            if actual is not None:
                _name(actual, f"profile {profile_id} {key}")
            status = "unknown" if actual is None else "match" if actual == expected else "mismatch"
            fields.append({"dimension": key, "required": expected, "declared": actual,
                           "status": status})
        statuses = {field["status"] for field in fields}
        outcome = ("incompatible" if "mismatch" in statuses else
                   "unknown" if "unknown" in statuses else "compatible")
        results.append({"profile": profile_id, "provenance": provenance,
                        "status": outcome, "fields": fields})
    return {"schema": "steamer-market-capability-result/v1", "origin": "synthetic",
            "results": results, "broker_mutations": 0,
            "limitations": ["declaration comparison only; profiles are not implementations",
                            "synthetic account and entitlement values do not establish real access"]}


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path, help="Synthetic capability comparison JSON")
    args = parser.parse_args()
    try:
        document = json.loads(args.fixture.read_text(encoding="utf-8-sig"),
                              object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        print(json.dumps(compare(document), ensure_ascii=False, indent=2))
    except (OSError, ValueError, TypeError) as error:
        parser.exit(2, f"market capabilities: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
