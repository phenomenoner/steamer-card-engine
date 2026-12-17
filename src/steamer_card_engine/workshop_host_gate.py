"""Offline planning information; this module does not authorize or execute effects."""

from copy import deepcopy


_ROWS = (
    ("HOST-01", "真實券商唯讀會話、行情和帳務", "券商接入",
     ("TW-03", "TW-04", "TW-05"), "待授權",
     "經授權確認登入、選帳、新鮮行情、帳務及斷線恢復；保留零送改撤證據。"),
    ("HOST-02", "實際市場及特殊交易資格確認", "券商接入",
     ("HOST-01", "MARKET-02", "MARKET-03", "MARKET-04", "TW-08"), "待授權",
     "按分開授權的市場、帳戶和實機資料核對能力。"),
    ("LIVE-04", "SuperPy 測試環境的委託與識別契約", "交易",
     ("LIVE-02", "HOST-01"), "待授權",
     "確認測試席位授權；核對識別傳遞、查詢回報、帳戶與憑證、拒單及故障恢復。"),
    ("LIVE-03", "限範圍正式情境與回退", "交易",
     ("LIVE-04", "UI-04"), "待授權",
     "個別正式授權後核對、執行及停止實際情境，保留精確券商回報。"),
    ("HOST-03", "資料供應商帳號與實際授權", "資料",
     ("RES-06", "RES-07", "RES-08"), "待決策",
     "依選定供應商及用途核對方案、資料版本、限流和保存授權。"),
    ("HOST-04", "正式簽章或對外發布", "發行",
     ("DESK-05", "OSS-03"), "待授權",
     "明確授權的發行、簽章及實際環境讀回。"),
)


def external_gates() -> list[dict]:
    """Return a fresh, deterministic offline view of external capability requirements."""
    return [
        {"id": row_id, "title": title, "owner": owner, "depends_on": list(deps),
         "dashboard_status": status, "required_evidence": evidence,
         "allowed": False, "view": "offline_planning_only",
         "reason": "此查詢不授權外部操作；須另行決策並取得相應授權與證據。"}
        for row_id, title, owner, deps, status, evidence in _ROWS
    ]


def external_gate(action: object) -> dict:
    """Look up an exact row ID; unknown input is denied without invoking it."""
    if type(action) is str:
        for row in external_gates():
            if action == row["id"]:
                return deepcopy(row)
    return {"id": None, "allowed": False, "view": "offline_planning_only",
            "reason": "未知項目；此查詢不授權任何外部操作。"}
