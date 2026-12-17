"""Report only aggregate five-depth quality counters from a local SuperPy Demo recording."""

from argparse import ArgumentParser
from collections import Counter
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path


STREAMS = {
    "TWSE": "TWSE.board_lot",
    "OTC": "OTC.board_lot",
    "TWSEOdd": "TWSE.odd_lot",
    "OTCOdd": "OTC.odd_lot",
}


def side_levels(prices: object, volumes: object) -> list[str]:
    if (not isinstance(prices, list) or not isinstance(volumes, list)
            or len(prices) != 5 or len(volumes) != 5):
        raise ValueError("expected five paired levels")
    levels = []
    for raw_price, volume in zip(prices, volumes, strict=True):
        try:
            price = Decimal(str(raw_price))
        except InvalidOperation as error:
            raise ValueError("malformed price") from error
        if not price.is_finite() or price < 0 or type(volume) is not int or volume < 0:
            raise ValueError("invalid level")
        if not price and not volume:
            levels.append("padding")
        elif not volume:
            raise ValueError("nonzero price with no quantity")
        elif not price:
            levels.append("market")
        else:
            levels.append("limit")
    if "padding" in levels and any(level != "padding" for level in levels[levels.index("padding"):]):
        raise ValueError("zero padding precedes a populated level")
    return levels


def audit(source: Path) -> dict:
    origin = sha256()
    counts = Counter()
    streams = Counter()
    with source.open("rb") as file:
        for line in file:
            origin.update(line)
            if not line.strip():
                continue
            record = json.loads(line.removeprefix(b"\xef\xbb\xbf"))
            if record.get("topic") != "sdk_raw_quote":
                continue
            raw = record.get("payload", {}).get("raw", {})
            if type(raw.get("data_type")) is not int or raw["data_type"] != 1:
                counts["other_update"] += 1
                continue
            stream = STREAMS.get(raw.get("exchange"))
            if stream is None:
                counts["unsupported_exchange"] += 1
                continue
            try:
                bid = side_levels(raw.get("bid_prices"), raw.get("bid_volumes"))
                ask = side_levels(raw.get("ask_prices"), raw.get("ask_volumes"))
            except ValueError:
                counts["malformed_book"] += 1
                continue
            counts["books"] += 1
            streams[stream] += 1
            counts["market_levels"] += bid.count("market") + ask.count("market")
            counts["padding_levels"] += bid.count("padding") + ask.count("padding")
            bid_present = bid[0] != "padding"
            ask_present = ask[0] != "padding"
            counts["one_sided"] += int(bid_present != ask_present)
            counts["empty"] += int(not bid_present and not ask_present)
            flag, status = raw.get("simtrade"), raw.get("status_remarks")
            if (type(flag) is not int or flag not in (0, 1)
                    or type(status) is not int or not 0 <= status <= 255):
                counts["trial_unknown"] += 1
            elif flag or status & 128:
                counts["trial"] += 1
    return {"source_sha256": origin.hexdigest(), "counts": dict(counts), "streams": dict(streams)}


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.source), sort_keys=True))


if __name__ == "__main__":
    main()
