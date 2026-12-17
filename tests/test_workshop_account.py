from decimal import Decimal

import pytest

from steamer_card_engine.card_program import ProgramError
from steamer_card_engine.workshop_account import WorkshopAccount, ioc_observations


def test_other_strategy_cannot_use_reserved_inventory_or_finance_own_cover_with_foreign_fill():
    ledger = WorkshopAccount(Decimal("1000000"), {"DEMO-A": 2})
    first = ledger.submit("paper-1", symbol="DEMO-A", strategy="alpha", side="sell",
                          lots=2, price=Decimal("101"), at="09:12")
    with pytest.raises(ProgramError, match="PAPER_POSITION_UNAVAILABLE"):
        ledger.submit("paper-2", symbol="DEMO-A", strategy="beta", side="sell",
                      lots=1, price=Decimal("101"), at="09:12")
    fill, cancel = ioc_observations(first, 1)
    assert not ledger.observe({**fill, "strategy": "beta"}, at="09:12")
    assert ledger.snapshot()["positions"] == {"DEMO-A": 2000}
    assert ledger.observe(fill, at="09:13")
    assert ledger.observe(fill, at="09:13")
    assert first.owner.snapshot()["remaining_lots"] == 1
    assert ledger.snapshot()["positions"] == {"DEMO-A": 1000}
    with pytest.raises(ProgramError, match="PAPER_POSITION_UNAVAILABLE"):
        ledger.submit("paper-2", symbol="DEMO-A", strategy="beta", side="sell",
                      lots=1, price=Decimal("101"), at="09:13")
    assert ledger.observe(cancel, at="09:14")
    assert ledger.submit("paper-2", symbol="DEMO-A", strategy="beta", side="sell",
                         lots=1, price=Decimal("101"), at="09:14")
    short = ledger.submit("paper-3", symbol="DEMO-A", strategy="alpha", side="short",
                          lots=1, price=Decimal("101"), at="09:14")
    assert ledger.observe(ioc_observations(short, 1)[0], at="09:15")
    with pytest.raises(ProgramError, match="PAPER_POSITION_UNAVAILABLE"):
        ledger.submit("paper-4", symbol="DEMO-A", strategy="beta", side="cover",
                      lots=1, price=Decimal("100"), at="09:16")
    snapshot = ledger.snapshot()
    assert snapshot["shortPositions"] == [{"symbol": "DEMO-A", "strategy": "alpha", "shares": 1000}]
    assert [entry["kind"] for entry in snapshot["audit"]].count("paper_fill") == 2
