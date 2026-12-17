"""Preview and confirm local trading controls against an immutable replay and its operation history."""

from decimal import Decimal

from .card_program import ProgramError, choice, digest, identifier, price, table
from .taiwan_market import stock_tick


def paused(activation: dict) -> bool:
    toggle = next((item for item in reversed(activation["controls"]) if item["action"] in ("pause", "resume")), None)
    return bool(toggle and toggle["action"] == "pause")


def effective_ledger(activation: dict, blueprint: str) -> dict | None:
    latest = activation.get("replay", {}).get("frames", [])
    if not latest:
        return None
    run = next((item for item in latest[-1]["runs"] if item["template"]["id"] == blueprint), None)
    if not run or not run.get("ledger"):
        return None
    ledger = run["ledger"]
    amendments = {event["orderId"]: event for event in activation["controls"]
                  if event.get("blueprint") == blueprint and event["action"] in ("replace", "cancel")
                  and event["state"] == "applied"}
    reserve = Decimal(ledger["reserved_cash"])
    orders = []
    for order in ledger["orders"]:
        event = amendments.get(order["order_id"])
        if event:
            remaining = order["remaining_shares"]
            reserve -= Decimal(order["limit_price"]) * remaining if order["side"] in ("buy", "short", "cover") else 0
            order = {**order, **event["order"]}
            reserve += Decimal(order["limit_price"]) * order["remaining_shares"] if order["side"] in (
                "buy", "short", "cover") else 0
        orders.append(order)
    return {**ledger, "orders": orders, "reserved_cash": str(reserve)}


def preview_operation(activation: dict, payload: dict) -> dict:
    item = table(payload, "operation", "requestId action", "blueprint orderId limit")
    operation_id = identifier(item["requestId"], "requestId")
    action = choice(item["action"], "action", "pause", "resume", "replace", "cancel")
    effect = {"action": action, "state": "applied", "mode": "offline_paper", "brokerMutations": 0}
    if action in ("pause", "resume"):
        table(payload, "operation", "requestId action")
        if activation["status"] != "waiting":
            raise ProgramError("REPLAY_COMPLETE", "action", "回放已完成，可重新啟用後調整進場控制。")
        if not any(key in activation["planIds"] for key in ("conditions", "depth")):
            raise ProgramError("NO_ENTRY_STAGE", "action", "此組合只有部位守護，沒有新進場可控制。")
        if (action == "pause") == paused(activation):
            raise ProgramError("CONTROL_UNCHANGED", "action", "目前已是所選的進場狀態。")
        effect["detail"] = "暫停新進場，既有部位守護仍執行。" if action == "pause" else "恢復紙上新進場。"
    else:
        table(payload, "operation", "requestId action blueprint orderId" + (" limit" if action == "replace" else ""))
        blueprint = identifier(item["blueprint"], "blueprint")
        reference = identifier(item["orderId"], "orderId")
        ledger = effective_ledger(activation, blueprint)
        order = next((value for value in (ledger or {}).get("orders", []) if value["order_id"] == reference), None)
        if order is None or not order["remaining_shares"]:
            raise ProgramError("NO_WORKING_ORDER", "orderId", "此執行沒有仍在途的該筆原單。")
        effect.update(blueprint=blueprint, orderId=reference)
        if order.get("state") == "unknown":
            effect.update(state="reconcile", detail="原單結果未明。保留額度，待確認後再修改。")
        elif action == "cancel":
            effect.update(order={"remaining_shares": 0, "state": "canceled", "inflight": False},
                          detail="紙上原單將撤銷未成交餘量，已成交部位保留。")
        else:
            from datetime import date
            new_limit = Decimal(price(item["limit"], "limit"))
            day = date.fromisoformat(activation["replay"]["source"]["date"])
            if new_limit % stock_tick(new_limit, "TWSE", day):
                raise ProgramError("INVALID_PAPER_UNITS", "limit", "新限價不符合台股整股跳動單位。")
            increase = (new_limit - Decimal(order["limit_price"])) * order["remaining_shares"]
            if order["side"] in ("buy", "short", "cover") and increase > Decimal(ledger["cash"]) - Decimal(ledger["reserved_cash"]):
                raise ProgramError("PAPER_CASH_UNAVAILABLE", "limit", "改價後的保留金額超過可用資金。")
            effect.update(order={"limit_price": str(new_limit)}, detail="紙上原單將改價，原有成交和原單識別保留。")
    key = digest([activation["activationId"], activation["status"], len(activation["controls"]), operation_id, payload, effect])
    return {**effect, "previewId": key}


def confirm_operation(activation: dict, payload: dict) -> dict:
    confirmation = table(payload, "confirmation", "operation previewId")
    preview = preview_operation(activation, confirmation["operation"])
    if confirmation["previewId"] != preview["previewId"]:
        raise ProgramError("STALE_PREVIEW", "previewId", "執行狀態已變更，請重新預覽。")
    return preview
