from copy import deepcopy
from pathlib import Path

import pytest

from steamer_card_engine.card_program import ProgramError, compile_plan, load_plan


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "offline"


def test_source_fingerprints_are_validated_on_plan_load():
    single = compile_plan(card=EXAMPLES / "tw-oco.toml", bindings={"position_symbol": "DEMO_A"})
    deck = compile_plan(deck=EXAMPLES / "tw-oco-deck.toml")
    assert load_plan(single) == single
    assert load_plan(deck) == deck

    for hashes in (None, {}, {"card:unexpected": "a" * 64},
                   {next(iter(single["source_hashes"])): "not-a-sha256"}):
        bad = deepcopy(single)
        bad["source_hashes"] = hashes
        with pytest.raises(ProgramError) as error:
            load_plan(bad)
        assert error.value.path.startswith("artifact.source_hashes")
