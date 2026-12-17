"""TW report attribution. No SDK login, sockets, live data or orders."""

from decimal import Decimal
from types import SimpleNamespace as NS
import json
from datetime import datetime
from io import BytesIO
from zipfile import ZipFile

import pytest

from steamer_card_engine.acceptance_matching import EventBuffer, ReportIndex
from steamer_card_engine.acceptance_report import Report, TZ, support
from steamer_card_engine import acceptance_session as session


DAY = "20261215"
ACCOUNT = "0000777"
BROKER = "0119"
ORDER = dict(
    Account=ACCOUNT,
    BrokerId=BROKER,
    TradeDate=DAY,
    Market="0",
    OrdLot="0",
    OrdClass="0",
    OrderNo="0000Q",
    CNT="00001122",
    CNTN="100001122",
    StockID="DEMO-X",
    Side="B",
    OrderFunc="I",
    ErrCode="0",
    ErrMsg="",
    AfterQty="5",
    AfterQtyN=5,
    Price="103.5",
    PriceFlagN="2",
    TimeInForceN="R",
    ReportTime="103932",
)


def fill(seq="000000045423", qty=1, **overrides):
    return {
        **ORDER,
        "MarketNoN": seq,
        "OrderFunc": "F",
        "DealQtyN": qty,
        "DealQty": str(qty),
        "SumQtyN": 0,
        "PriceN": 103.5,
        "ReportTimeN": "103932000012",
        **overrides,
    }


def callback(**changes):
    return NS(
        **{
            **dict(
                task="Deal",
                status=None,
                order_id="0000Q",
                seqno="00001122",
                symbol="DEMO-X",
                action="B",
                odd_lot=0,
                order_cond=0,
                quantity=1,
                price=103.5,
            ),
            **changes,
        }
    )


def observe(orders, fills, events=(), previous=None, limit=2048):
    collector = EventBuffer(limit=limit)
    for event in events:
        collector.receive(event)
    index = ReportIndex(ACCOUNT, BROKER, DAY)
    snapshot = index.ingest(orders, fills, previous)
    return snapshot, collector.finish(index), index


def test_duplicate_and_identical_partial_fills_have_different_meanings():
    a, b, c = fill("00000101", 3), fill("00000102"), fill("00000103")
    before, _, opening = observe([ORDER], [a, b])
    snapshot, events, _ = observe(
        [ORDER, ORDER, {**ORDER, "OrderFunc": "D", "AfterQty": "0"}],
        [b, c, a, b],
        [callback(), callback(), callback()],
        previous=opening,
    )
    assert before["matched"] == 2
    assert snapshot["matched"] == snapshot["unique_fills"] == 3
    assert snapshot["duplicates"] == 1 and snapshot["replayed"] == 2
    assert events["matched"] == 3 and events["similar"] == 2
    assert [item["index"] for item in events["timeline"]] == [1, 2, 3]
    assert not snapshot["conflicts"] and not snapshot["lost"]


def test_other_accounts_are_considered_even_if_filtered_from_report():
    other = dict(ORDER, Account="0022441")
    _, events, opening = observe(
        [ORDER, other],
        [fill(), fill(Account="0022441")],
        [callback(), callback(account=ACCOUNT, broker_id=BROKER)],
    )
    assert events["ambiguous"] == 1 and events["matched"] == 1
    _, events, _ = observe([ORDER], [fill()], [callback()], previous=opening)
    assert events["ambiguous"] == 1 and not events["matched"]
    _, events, _ = observe(
        [ORDER, other],
        [fill(), fill(Account="0022441", CNT="111")],
        [callback(), callback(seqno="111")],
    )
    assert events["matched"] == events["other"] == 1


@pytest.mark.parametrize(
    "different",
    [
        {"Account": "0022441"},
        {"BrokerId": "0023"},
        {"TradeDate": "20261214"},
        {"Market": "1"},
        {"OrdLot": "4"},
        {"OrdClass": "3"},
        {"StockID": "DEMO-Y"},
        {"OrderNo": "0000R"},
        {"Side": "S"},
        {"SubAccount": "7"},
        {"OmniAccount": "AA"},
        {"Account": 777},
        {"MarketNoN": 123},
        {"MarketNoN": ""},
        {"MarketNoN": "***"},
        {"PriceN": float("nan")},
        {"PriceN": 0},
        {"DealQtyN": "1.5"},
        {"OrderFunc": "I"},
    ],
)
def test_missing_or_cross_scope_reports_never_match(different):
    snapshot, events, _ = observe([ORDER], [fill(**different)], [callback()])
    assert not snapshot["matched"] and not events["matched"]


@pytest.mark.parametrize(
    "changed",
    [
        {"account": ACCOUNT},
        {"broker_id": BROKER},
        {"account": 777, "broker_id": 119},
        {"seqno": "not-the-sequence"},
        {"order_id": "Q"},
        {"action": "S"},
        {"symbol": "other"},
        {"odd_lot": 4},
        {"order_cond": 3},
        {"task": "Pending_NewOrder"},
        {"quantity": 2},
        {"price": 103},
        {"status": "Failed"},
    ],
)
def test_callbacks_require_matching_report_evidence(changed):
    _, events, _ = observe([ORDER], [fill()], [callback(**changed)])
    assert events["received"] == 1 and not events["matched"]


def test_unconfirmed_and_conflicting_reports_cannot_pass(tmp_path):
    ack = callback(task="NewOrder", status="Success", quantity=5)
    for row in (dict(ORDER, ErrCode="77"), dict(ORDER, AfterQty="0"), dict(ORDER, OrderFunc="D")):
        snapshot, events, _ = observe([row], [fill()], [ack, callback()])
        assert not events["matched"] and not snapshot["matched"]
    for rows in (
        [fill(), fill(PriceN=104)],
        [fill(qty=6)],
        [fill(SumQtyN=4)],
        [fill(SumQtyN=1), fill("other", SumQtyN=1)],
    ):
        snapshot, events, _ = observe([ORDER], rows, [callback()])
        assert snapshot["conflicts"] and not snapshot["matched"] and not events["matched"]
    r = Report(tmp_path, "readonly")
    session.report_checks(r, dict(snapshot, orders=1, fills=2), events)
    assert {c["id"]: c["status"] for c in r.rows}["D02.scope"] == "fail"


def test_accountless_ack_pending_and_late_report_and_lost_evidence():
    ack = callback(task="NewOrder", status="Success", quantity=5)
    snapshot, events, opening = observe([ORDER], [], [ack, callback()])
    assert events["matched"] == 1 and events["pending"] == 1 and not snapshot["matched"]
    snapshot, events, current = observe([ORDER], [fill()], [callback()], previous=opening)
    assert snapshot["matched"] == events["matched"] == 1
    snapshot, events, _ = observe([ORDER], [], [callback()], previous=current)
    assert snapshot["lost"] == 1 and not events["matched"]
    snapshot, events, _ = observe([ORDER], [fill(PriceN="104")], [callback()], previous=current)
    assert snapshot["conflicts"] == 1 and not events["matched"]
    _, events, _ = observe([ORDER], None, [ack], previous=opening)
    assert events["pending"] == 1 and not events["matched"]


def test_snapshot_does_not_consume_a_later_mutation_or_confuse_order_and_fill():
    buffer = EventBuffer(limit=33)
    event = callback()
    for _ in range(34):
        buffer.receive(event)
    event.quantity = 42
    _, _, index = observe([ORDER], [fill()])
    result = buffer.finish(index)
    buffer.receive(callback())
    assert result["received"] == 34 and result["matched"] == 33
    assert result["dropped"] == 1 and len(result["timeline"]) == 32 and result["truncated"] == 1
    assert not buffer.events


def test_whole_observation_uses_closing_reports_and_redacts_private_fields(tmp_path, monkeypatch):
    date = datetime.now(TZ).strftime("%Y%m%d")
    reports = []
    api = NS(
        show_account=lambda: [dict(account_flag="S", account=ACCOUNT, broker_id=BROKER)],
        set_Account=lambda _: None,
        set_disconnect_cb=lambda _: None,
        login_info=lambda: {"證券": {"account": ACCOUNT, "broker_id": BROKER}},
        Order=NS(set_event=lambda cb: setattr(api, "on_order", cb)),
        Account=NS(
            OrderReport=lambda: [dict(ORDER, TradeDate=date)],
            ExecReport=lambda: list(reports),
            InventorySum=lambda: [],
        ),
        SWQuote=NS(),
    )

    def deliver(*_):
        api.on_order(callback(msg="private-callback"))
        reports.append(fill(TradeDate=date))

    monkeypatch.setattr(session, "observe_quotes", deliver)
    monkeypatch.setattr(session, "reference_price", lambda *_: Decimal("100"))
    r = Report(tmp_path, "readonly")
    session.observe(api, r, ACCOUNT, "2330", 0)
    assert r.reconcile["callbacks"]["matched"] == 1
    assert r.reconcile["opening"]["fills"] == 0
    assert r.reconcile["closing"]["matched"] == 1
    states = {c["id"]: c["status"] for c in r.rows}
    assert all(
        states[key] == "pass" for key in ["C07.orders", "C07.fills", "C07.events", "D02.scope"]
    )
    r.finish()
    with ZipFile(BytesIO(support(tmp_path))) as z:
        text = "".join(z.read(name).decode() for name in z.namelist())
    assert all(
        field not in text
        for field in (ACCOUNT, "DEMO-X", "0000Q", "00001122", "000000045423", "private-callback")
    )
    assert (
        json.loads((tmp_path / "reconcile.json").read_text(encoding="utf8"))["callbacks"]["matched"]
        == 1
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"SubAccount": "***"},
        {"OmniAccount": 77},
        {"Price": float("nan")},
        {"Price": None},
    ],
)
def test_masked_and_incomplete_attributes_cannot_inherit_a_valid_scope(bad):
    snapshot, events, _ = observe([dict(ORDER, **bad)], [fill()], [callback()])
    assert snapshot["order_invalid"] and not snapshot["matched"] and not events["matched"]


def test_current_report_is_required_for_an_update_and_missing_order_stays_visible(tmp_path):
    update = dict(ORDER, OrderFunc="M", CNT="000003", Price=102)
    other = dict(ORDER, OrderNo="TWO")
    event = callback(task="UpdatePrice", seqno="000003", quantity=5, price=102, status="Success")
    _, first, opening = observe([ORDER, update, other], [fill()], [event])
    assert first["matched"] == 1
    snapshot, current, _ = observe([ORDER], [fill()], [event], previous=opening)
    assert current["pending"] == 1 and not current["matched"]
    assert snapshot["lost_orders"] == 1 and snapshot["matched"] == 1
    r = Report(tmp_path, "readonly")
    session.report_checks(r, dict(snapshot, orders=1, fills=1), current)
    assert {c["id"]: c["status"] for c in r.rows}["D02.scope"] == "missing"


def test_ambiguous_events_do_not_turn_green_beside_one_good_event(tmp_path):
    snapshot, observed, _ = observe(
        [ORDER],
        [fill(), fill(Account="other")],
        [callback(), callback(account=ACCOUNT, broker_id=BROKER)],
    )
    assert observed["matched"] == 1 and observed["ambiguous"] == 1
    r = Report(tmp_path, "readonly")
    session.report_checks(r, dict(snapshot, orders=1, fills=1), observed)
    assert {c["id"]: c["status"] for c in r.rows}["C07.events"] == "missing"


def test_offline_acceptance_exercises_matching_without_filling_live_gaps(tmp_path, monkeypatch):
    from steamer_card_engine.acceptance_cases import report_fixtures

    r = Report(tmp_path, "offline")
    report_fixtures(r)
    assert {c["id"]: c["status"] for c in r.rows} == {
        "C07.synthetic": "pass",
        "D02.synthetic": "pass",
    }
    assert r.reconcile["synthetic_reports"]["distinct_fills"] == 2
    assert "callbacks" not in r.reconcile and "closing" not in r.reconcile
    monkeypatch.setattr(ReportIndex, "classify", lambda *_: "matched")
    broken = Report(tmp_path, "offline")
    report_fixtures(broken)
    assert {c["id"]: c["status"] for c in broken.rows}["C07.synthetic"] == "fail"


def test_sdk_214_report_buffers_and_real_event_construction(tmp_path, monkeypatch):
    """Use installed SDK methods with synthetic buffers, no constructor or login."""
    from importlib.metadata import PackageNotFoundError, version

    try:
        if version("kgisuperpy") != "2.1.4":
            pytest.skip("contract fixture is for SDK 2.1.4")
    except PackageNotFoundError:
        pytest.skip("optional SDK not installed")
    monkeypatch.chdir(tmp_path)
    from kgisuperpy.trading.Order import OrderAPI
    from kgisuperpy.trading._trade_base import Event

    events = []
    sdk = object.__new__(OrderAPI)
    sdk._order_report = []
    sdk._exec_report = []
    sdk._cnt = {}
    sdk._trades = {}
    sdk._name = {}
    sdk._deals = {}
    sdk._show = True
    sdk._event = events.append
    sdk._log = NS(info=lambda *_: None)
    sdk._OnOrderReport(ORDER.copy())
    for key, amount in [("00000101", 3), ("00000102", 1), ("00000103", 1)]:
        sdk._OnExecReport(fill(key, amount))
    assert len(events) == 4 and all(
        isinstance(e, Event) and not hasattr(e, "account") for e in events
    )
    rows = session.records(sdk.OrderReport())
    fills = session.records(sdk.ExecReport())
    snapshot, observed, _ = observe(rows, fills, events)
    assert observed["matched"] == 4 and snapshot["matched"] == 3
    assert not snapshot["conflicts"]
