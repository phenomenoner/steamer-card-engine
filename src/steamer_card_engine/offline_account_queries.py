"""Account-scoped synthetic fixture inquiries; no entitlement or live-data claim."""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation


def _amount(value: object, field: str) -> Decimal:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a decimal string")
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"invalid {field}") from exc
    if not number.is_finite():
        raise ValueError(f"invalid {field}")
    return number


class OfflineAccountQueries:
    """Read explicitly supplied rows, scoped to one synthetic account."""

    def __init__(self, account: str, fixture: dict):
        if not isinstance(fixture, dict) or fixture.get("schema") != "steamer-account-queries/v1":
            raise ValueError("invalid account query fixture schema")
        if fixture.get("account") != account:
            raise ValueError("account query fixture account mismatch")
        if fixture.get("origin") != "synthetic" or not isinstance(fixture.get("provenance"), str) or not fixture["provenance"].strip():
            raise ValueError("synthetic fixture provenance required")
        capabilities = fixture.get("capabilities")
        datasets = fixture.get("datasets")
        if not isinstance(capabilities, list) or any(not isinstance(c, str) for c in capabilities):
            raise ValueError("capabilities must be a list of names")
        if not isinstance(datasets, dict):
            raise ValueError("datasets must be an object")
        for key in ("settlements", "realized_pnl"):
            if not isinstance(fixture.get(key), list) or any(
                not isinstance(row, dict) for row in fixture[key]
            ):
                raise ValueError(f"{key} must be a list of source rows")
        self.account = account
        self.fixture = deepcopy(fixture)

    def _account(self, account: str) -> None:
        if account != self.account:
            raise PermissionError("account mismatch")

    def _base(self, account: str) -> dict:
        self._account(account)
        return {"account": account, "origin": "synthetic", "provenance": self.fixture["provenance"]}

    def settlements(self, account: str) -> dict:
        result = self._base(account)
        rows = deepcopy(self.fixture["settlements"])
        required = ("settlement_date", "amount")
        for row in rows:
            missing = [field for field in required if row.get(field) is None]
            if "amount" not in missing:
                _amount(row["amount"], "settlement amount")
            row["insufficient_fields"] = missing
        return {**result, "rows": rows}

    def realized_pnl(self, account: str) -> dict:
        result = self._base(account)
        rows = deepcopy(self.fixture["realized_pnl"])
        for row in rows:
            required = ("proceeds", "cost", "fees", "tax")
            missing = [field for field in required if row.get(field) is None]
            values = {field: _amount(row[field], field) for field in required if field not in missing}
            row["insufficient_fields"] = missing
            row["realized_pnl"] = (None if missing else str(
                values["proceeds"] - values["cost"] - values["fees"] - values["tax"]))
        return {**result, "rows": rows}

    def dataset(self, account: str, name: str, fields: list[str]) -> dict:
        result = self._base(account)
        if name not in self.fixture["capabilities"]:
            raise PermissionError("dataset not declared in fixture capabilities")
        dataset = self.fixture["datasets"].get(name)
        if not isinstance(dataset, dict) or not isinstance(dataset.get("rows"), list) or not isinstance(dataset.get("provenance"), str) or not dataset["provenance"].strip():
            raise ValueError("declared dataset requires rows and provenance")
        if not isinstance(fields, list) or any(not isinstance(field, str) or not field for field in fields):
            raise ValueError("fields must be a list of names")
        if any(not isinstance(row, dict) for row in dataset["rows"]):
            raise ValueError("dataset rows must be objects")
        rows = []
        for source in dataset["rows"]:
            missing = [field for field in fields if field not in source or source[field] is None]
            rows.append({"values": {field: deepcopy(source[field]) for field in fields
                                    if field not in missing}, "insufficient_fields": missing})
        return {**result, "dataset": name, "dataset_provenance": dataset["provenance"],
                "rows": rows, "entitlement": "fixture_only"}
