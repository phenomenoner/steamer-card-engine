"""Offline, point-in-time research observations. No broker or provider access."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path

METADATA_FIELDS = (
    'dataset_id', 'market', 'timezone', 'session', 'calendar', 'currency', 'price_unit',
    'volume_unit', 'adjustment', 'missing_policy', 'universe', 'delisting_policy',
    'provenance', 'license',
)


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{label} must be a nonempty string')
    return value


def _time(value, label):
    _text(value, label)
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValueError('offset required')
        return dt.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
    except (ValueError, OverflowError) as exc:
        raise ValueError(f'{label} must be an ISO timestamp with offset') from exc


def _number(value):
    if value is None:
        return None
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or (isinstance(value, float) and not math.isfinite(value))):
        raise ValueError('value must be a finite JSON number or null')
    return value


def _observation(symbol, field, value, timing):
    _text(symbol, 'symbol')
    _text(field, 'field')
    if not isinstance(timing, dict) or set(timing) != {'occurred_at', 'available_at'}:
        raise ValueError('each source date needs occurred_at and available_at (or null)')
    occurred = _time(timing['occurred_at'], 'occurred_at')
    available = timing['available_at']
    available = None if available is None else _time(available, 'available_at')
    if available is not None and datetime.fromisoformat(available.replace('Z', '+00:00')) < datetime.fromisoformat(occurred.replace('Z', '+00:00')):
        raise ValueError('available_at precedes occurred_at')
    return {'symbol': symbol, 'field': field, 'value': _number(value),
            'occurred_at': occurred, 'available_at': available}


def normalize(document):
    """Validate a local envelope and return a stable dataset including its fingerprint."""
    if not isinstance(document, dict) or set(document) != {'schema', 'metadata', 'adapter', 'data', 'timing'}:
        raise ValueError('expected schema, metadata, adapter, data and timing')
    if document['schema'] != 1:
        raise ValueError('unsupported input schema')
    meta = document['metadata']
    if not isinstance(meta, dict) or set(meta) != set(METADATA_FIELDS):
        raise ValueError('metadata must contain exactly the declared contract fields')
    for field in METADATA_FIELDS:
        if field != 'universe':
            _text(meta[field], f'metadata.{field}')
    universe = meta['universe']
    if not isinstance(universe, list) or not universe or any(
        not isinstance(x, str) or not x.strip() for x in universe
    ) or len(universe) != len(set(universe)):
        raise ValueError('universe must be a nonempty list of distinct symbols')
    metadata = dict(meta, universe=sorted(universe))
    timing = document['timing']
    if not isinstance(timing, dict):
        raise ValueError('timing must be an object')
    adapter, data = document['adapter'], document['data']
    rows = []
    try:
        if adapter == 'finlab-close':
            # JSON export of a date-indexed, symbol-column matrix, not a vendor file format.
            if not isinstance(data, dict) or data.get('field') != 'price:收盤價':
                raise ValueError('finlab-close expects price:收盤價 matrix')
            for date, symbols in data['rows'].items():
                for symbol, value in symbols.items():
                    rows.append(_observation(symbol, 'close', value, timing[date]))
        elif adapter == 'finmind-close':
            if not isinstance(data, list):
                raise ValueError('finmind-close expects a row list')
            for item in data:
                rows.append(_observation(item['stock_id'], 'close', item['close'], timing[item['date']]))
        elif adapter == 'finnhub-close':
            if not isinstance(data, dict) or data['s'] != 'ok':
                raise ValueError('finnhub-close requires status ok')
            timestamps, values = data['t'], data['c']
            if not isinstance(timestamps, list) or not isinstance(values, list) or len(timestamps) != len(values):
                raise ValueError('Finnhub timestamp and close arrays must have equal lengths')
            for timestamp, value in zip(timestamps, values):
                if type(timestamp) is not int:
                    raise ValueError('Finnhub timestamp must be integer seconds')
                row = _observation(data['symbol'], 'close', value, timing[str(timestamp)])
                if datetime.fromisoformat(row['occurred_at'].replace('Z', '+00:00')).timestamp() < timestamp:
                    raise ValueError('occurred_at precedes Finnhub candle timestamp')
                rows.append(row)
        else:
            raise ValueError(f'unknown adapter: {adapter}')
    except (KeyError, AttributeError, TypeError) as exc:
        raise ValueError(f'malformed {adapter} input or missing timing: {exc}') from exc
    if not rows:
        raise ValueError('dataset has no observations')
    if any(row['symbol'] not in universe for row in rows):
        raise ValueError('observation symbol outside declared universe')
    keys = [(r['symbol'], r['field'], r['occurred_at'], r['available_at']) for r in rows]
    if len(keys) != len(set(keys)):
        raise ValueError('duplicate observation identity')
    rows.sort(key=lambda r: (r['symbol'], r['field'], r['occurred_at'], r['available_at'] or ''))
    payload = {'schema': 1, 'metadata': metadata, 'observations': rows}
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                         allow_nan=False).encode('utf-8')
    return dict(payload, fingerprint='sha256:' + hashlib.sha256(encoded).hexdigest())


def visible_at(dataset, timestamp):
    """Return observations with known visibility at the given instant, never guessing availability."""
    cutoff = datetime.fromisoformat(_time(timestamp, 'as_of').replace('Z', '+00:00'))
    def before(value):
        return datetime.fromisoformat(value.replace('Z', '+00:00')) <= cutoff
    return [r for r in dataset['observations'] if r['available_at'] is not None
            and before(r['occurred_at']) and before(r['available_at'])]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='local JSON envelope')
    parser.add_argument('--as-of', help='optional ISO timestamp with offset')
    args = parser.parse_args()
    try:
        dataset = normalize(json.loads(args.input.read_text(encoding='utf-8')))
        if args.as_of:
            dataset = {'fingerprint': dataset['fingerprint'], 'as_of': _time(args.as_of, 'as_of'),
                       'observations': visible_at(dataset, args.as_of)}
        print(json.dumps(dataset, ensure_ascii=False, sort_keys=True, allow_nan=False))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.exit(2, f'research-data: {exc}\n')


if __name__ == '__main__':
    main()
