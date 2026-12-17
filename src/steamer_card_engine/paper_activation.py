"""Build one deterministic offline owner from independently compiled plans."""

from __future__ import annotations

from copy import deepcopy

from .card_program import COMPILER_VERSION, PLAN_SCHEMA, ProgramError, digest, load_plan


def combine_plans(artifacts: list[dict]) -> tuple[dict, dict]:
    """Return a v1 replay plan and a reversible mapping to original identities.

    Input ordering does not set priority: plan IDs are sorted, then each plan's
    original card order is retained. Duplicate plans are deliberately rejected.
    """
    if not artifacts:
        raise ProgramError("EMPTY_ACTIVATION", "activation", "At least one plan is required")
    plans = sorted((load_plan(item) for item in artifacts), key=lambda item: item["plan_id"])
    ids = [item["plan_id"] for item in plans]
    if len(set(ids)) != len(ids):
        raise ProgramError("DUPLICATE_PLAN", "activation", "A plan may only be activated once")
    market, session = plans[0]["plan"]["market"], plans[0]["plan"]["session"]
    if any((item["plan"]["market"], item["plan"]["session"]) != (market, session)
           for item in plans):
        raise ProgramError("ACTIVATION_MARKET_MISMATCH", "activation",
                           "All plans must use the same market and session")
    cards, mappings, hashes = [], [], {}
    for artifact in plans:
        for original in artifact["plan"]["cards"]:
            instance = "i" + digest([artifact["plan_id"], original["id"]])
            card = deepcopy(original)
            card["id"] = instance
            cards.append(card)
            hashes["card:" + instance] = artifact["source_hashes"]["card:" + original["id"]]
            mappings.append({"instance_id": instance, "plan_id": artifact["plan_id"],
                             "plan_name": artifact["plan"]["id"], "card_id": original["id"]})
    if len(cards) > 256:
        raise ProgramError("INVALID_CARD_COUNT", "activation", "At most 256 cards may be active")
    plan = {"id": "activation-" + digest(ids), "market": market, "session": session,
            "cards": cards}
    combined = {"schema": PLAN_SCHEMA, "compiler_version": COMPILER_VERSION,
                "source_hashes": hashes, "plan_id": digest(plan), "plan": plan}
    load_plan(combined)
    return combined, {"plan_ids": ids, "instances": mappings}
