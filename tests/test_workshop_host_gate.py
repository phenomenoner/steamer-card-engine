import pytest

from steamer_card_engine.workshop_host_gate import external_gate, external_gates


def test_dashboard_p7_rows_and_direct_dependencies():
    expected = {
        "HOST-01": ["TW-03", "TW-04", "TW-05"],
        "HOST-02": ["HOST-01", "MARKET-02", "MARKET-03", "MARKET-04", "TW-08"],
        "LIVE-04": ["LIVE-02", "HOST-01"],
        "LIVE-03": ["LIVE-04", "UI-04"],
        "HOST-03": ["RES-06", "RES-07", "RES-08"],
        "HOST-04": ["DESK-05", "OSS-03"],
    }
    rows = external_gates()
    assert {row["id"]: row["depends_on"] for row in rows} == expected
    assert all(row["allowed"] is False and row["required_evidence"] for row in rows)
    assert all(external_gate(row["id"]) == row for row in rows)


def test_unknown_forgery_and_callable_cannot_upgrade_or_execute():
    called = []
    def effect():
        called.append(True)
    for value in ("submit_order", "host-01", None, {"id": "HOST-01", "allowed": True}, effect):
        assert external_gate(value)["allowed"] is False
    assert not called
    with pytest.raises(TypeError):
        external_gate("HOST-01", allowed=True)
    row = external_gate("HOST-01")
    row["allowed"] = True
    row["depends_on"].clear()
    assert external_gate("HOST-01")["allowed"] is False
    assert external_gate("HOST-01")["depends_on"] == ["TW-03", "TW-04", "TW-05"]
