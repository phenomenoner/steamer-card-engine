from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys


TOOL = Path(__file__).resolve().parents[1] / "tools" / "audit_demo_depth.py"


def test_cli_separates_market_orders_padding_one_sided_and_previous_values(tmp_path):
    base = {"exchange": "TWSE", "data_type": 1, "simtrade": 0, "status_remarks": 0,
            "symbol": "PRIVATE_SYMBOL", "bid_prices": [0, 103.5, 0, 0, 0],
            "bid_volumes": [2, 1, 0, 0, 0], "ask_prices": [0, 0, 0, 0, 0],
            "ask_volumes": [0, 0, 0, 0, 0]}
    frames = [
        base, {**base, "exchange": "TWSEOdd", "simtrade": 1},
        {**base, "data_type": 2}, {**base, "data_type": 0},
        {**base, "exchange": "ES"}, {**base, "bid_volumes": [0, 1, 0, 0, 0]},
        {**base, "bid_prices": [0] * 5, "bid_volumes": [0] * 5, "simtrade": None},
    ]
    recording = tmp_path / "market.jsonl"
    data = "".join(
        json.dumps({"topic": "sdk_raw_quote", "payload": {"raw": frame}}) + "\n"
        for frame in frames
    ).encode()
    recording.write_bytes(data)
    output = subprocess.run(
        [sys.executable, "-I", str(TOOL), str(recording)], capture_output=True, text=True, check=False,
    )
    assert output.returncode == 0, output.stderr
    assert "PRIVATE_SYMBOL" not in output.stdout and "103.5" not in output.stdout
    result = json.loads(output.stdout)
    assert result["source_sha256"] == sha256(data).hexdigest()
    assert result["streams"] == {"TWSE.board_lot": 2, "TWSE.odd_lot": 1}
    assert result["counts"] == {
        "books": 3, "market_levels": 2, "padding_levels": 26, "one_sided": 2, "empty": 1,
        "other_update": 2, "unsupported_exchange": 1, "malformed_book": 1,
        "trial": 1, "trial_unknown": 1,
    }
