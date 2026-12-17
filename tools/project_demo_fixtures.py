"""Project a private BubbleExit capture into a bounded offline paper scenario.

The output still contains market observations; keep it in private scratch storage.
"""
from __future__ import annotations

import argparse
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def project(source: Path, output_dir: Path, limit: int = 20) -> dict:
    source, output_dir = source.resolve(strict=True), output_dir.resolve()
    if output_dir == REPO or REPO in output_dir.parents:
        raise ValueError('output must be outside the repository')
    if not 1 <= limit <= 100:
        raise ValueError('limit must be between 1 and 100')
    # Read once so the provenance hash and parsed data describe the same bytes.
    data = source.read_bytes()
    source_hash = hashlib.sha256(data).hexdigest()
    rows = [json.loads(line) for line in data.decode('utf-8-sig').splitlines() if line.strip()]
    starts = [r.get('payload', {}) for r in rows if r.get('topic') == 'session_start']
    if len(starts) != 1 or starts[0].get('quote_source') != 'live_raw':
        raise ValueError('capture must declare exactly one live_raw session')
    events = []
    selected = None
    day = None
    last = None
    for row in rows:
        if row.get('topic') != 'accepted_trade':
            continue
        payload = row.get('payload', {})
        try:
            stamp = datetime.fromisoformat(payload['at'])
            value = Decimal(str(payload['last']))
            quantity = payload['trade_shares']
            symbol = payload['symbol']
        except (KeyError, TypeError, ValueError, InvalidOperation):
            continue
        if (stamp.utcoffset() != timedelta(hours=8) or not time(9) <= stamp.time() < time(13, 25)
                or not value.is_finite() or value <= 0 or type(quantity) is not int
                or not 0 <= quantity <= 1_000_000_000 or not isinstance(symbol, str) or not symbol):
            continue
        if selected is None:
            selected, day = symbol, stamp.date()
        if symbol != selected or stamp.date() != day or (last is not None and stamp < last):
            continue
        last = stamp
        events.append({'id': f'q{len(events)+1}', 'kind': 'quote', 'at': stamp.isoformat(),
                       'symbol': 'DEMO_A', 'price': str(value), 'quantity_shares': quantity,
                       'match_kind': 'regular_trade'})
        if len(events) == limit:
            break
    if not events:
        raise ValueError('no eligible accepted_trade events')
    scenario = {'schema': 'steamer-offline-scenario/v1', 'id': 'private-recorded-tw',
                'origin': 'recorded_real', 'source_hash': source_hash,
                'fill_model': 'tw-board-lot-touch-next-v1', 'trade_date': day.isoformat(),
                'positions': {'DEMO_A': 2000}, 'cash': '0', 'events': events}
    target = {'schema': 'steamer-offline-target/v1', 'id': 'private-tw-target', 'market': 'TW',
              'session': 'TW_REGULAR_BOARD_LOT', 'timezone_offset_minutes': 480,
              'open': '09:00:00', 'close': '13:25:00', 'trade_dates': [day.isoformat()],
              'lot_size': 1000, 'max_quote_age_ms': 2000, 'contracts': {'DEMO_A': {'tick': '0.50'}}}
    output_dir.mkdir(parents=True, exist_ok=True)
    for name, obj in [('scenario.json', scenario), ('target.json', target)]:
        # Exclusive creation avoids overwriting evidence or another run's files.
        with (output_dir / name).open('x', encoding='utf-8', newline='\n') as f:
            json.dump(obj, f, indent=2, sort_keys=True)
            f.write('\n')
    return {'source_sha256': source_hash, 'trade_date': day.isoformat(),
            'selected_events': len(events), 'case_type': 'accepted_trade'}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--limit', type=int, default=20)
    args = parser.parse_args()
    print(json.dumps(project(args.source, args.output_dir, args.limit), sort_keys=True))


if __name__ == '__main__':
    main()
