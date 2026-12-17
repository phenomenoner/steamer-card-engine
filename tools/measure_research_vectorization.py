"""Measure an exact, signal-only local threshold sweep; never simulate fills."""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import statistics
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

SCALE = 100_000_000
MAX_RAW = (2**63 - 1) // SCALE


def instant(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.utcoffset() is None:
        raise ValueError('timestamp needs offset')
    return result.astimezone(timezone.utc)


def fixed(value):
    if not isinstance(value, str):
        raise ValueError('price must be a decimal string')
    try:
        value = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError('invalid price') from exc
    if not value.is_finite() or value <= 0 or value > MAX_RAW:
        raise ValueError('price out of exact int64 range')
    scaled = value * SCALE
    if scaled != scaled.to_integral_value():
        raise ValueError('price exceeds eight decimal places')
    return int(scaled)


def signals(document, cutoff, unit):
    """Select first bar per synthetic case whose close is known by cutoff."""
    if unit != 'TWD_per_share':
        raise ValueError('only explicitly declared TWD_per_share is supported')
    if document.get('schema') != 'steamer-research-backtest-input/v1':
        raise ValueError('expected offline research backtest input')
    cutoff = instant(cutoff)
    selected, excluded = [], 0
    for case in document['cases']:
        bar = case['bars'][0]
        start, end = (instant(bar[k]) for k in ('start', 'end'))
        if start >= end:
            raise ValueError('invalid bar timing')
        if bar['available_at'] is None:
            excluded += 1
            continue
        available = instant(bar['available_at'])
        if end > available:
            raise ValueError('invalid bar timing')
        if available > cutoff or bar['close'] is None:
            excluded += 1
            continue
        selected.append(fixed(bar['close']))
    if not selected:
        raise ValueError('no visible close values')
    return selected, excluded


def scalar(values, thresholds, operator):
    if operator == 'gte':
        return [[value >= threshold for threshold in thresholds] for value in values]
    if operator == 'lte':
        return [[value <= threshold for threshold in thresholds] for value in values]
    raise ValueError('operator must be gte or lte')


def vector(values, thresholds, operator, np):
    values_array = np.asarray(values, dtype=np.int64)[:, None]
    thresholds_array = np.asarray(thresholds, dtype=np.int64)[None, :]
    if operator == 'gte':
        return (values_array >= thresholds_array).tolist()
    if operator == 'lte':
        return (values_array <= thresholds_array).tolist()
    raise ValueError('operator must be gte or lte')


def measure(fn, repeat):
    durations = []
    for _ in range(repeat):
        start = time.perf_counter()
        result = fn()
        durations.append(time.perf_counter() - start)
    return result, statistics.median(durations), durations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--as-of', required=True)
    parser.add_argument('--unit', required=True, choices=['TWD_per_share'])
    parser.add_argument('--operator', choices=['gte', 'lte'], default='gte')
    parser.add_argument('--mode', choices=['signal-only'], default='signal-only',
                        help='fills and stateful execution are deliberately unsupported')
    parser.add_argument('--copies', type=int, default=1000)
    parser.add_argument('--repeat', type=int, default=5)
    args = parser.parse_args()
    try:
        import numpy as np
    except ImportError:
        parser.exit(2, 'NumPy unavailable in this interpreter; no installation attempted\n')
    if not 1 <= args.copies <= 2500 or not 1 <= args.repeat <= 10:
        parser.error('copies must be 1..2500 and repeat 1..10')
    try:
        document = json.loads(args.input.read_text(encoding='utf-8-sig'))
        source, excluded = signals(document, args.as_of, args.unit)
        values = source * args.copies
        if len(values) > 10000:
            raise ValueError('at most 10000 replicated observations')
        thresholds = [fixed(str(n)) for n in range(80, 130)]
        scalar_result, scalar_time, scalar_runs = measure(
            lambda: scalar(values, thresholds, args.operator), args.repeat)
        vector_result, vector_time, vector_runs = measure(
            lambda: vector(values, thresholds, args.operator, np), args.repeat)
        if scalar_result != vector_result:
            raise ValueError('signal comparison mismatch')
        encoded = json.dumps(document, sort_keys=True, separators=(',', ':'),
                             ensure_ascii=False, allow_nan=False).encode('utf-8')
        print(json.dumps({'python': platform.python_version(), 'numpy': np.__version__,
                          'mode': args.mode, 'unit': args.unit, 'as_of': args.as_of,
                          'operator': args.operator, 'input_sha256': hashlib.sha256(encoded).hexdigest(),
                          'source_visible_rows': len(source), 'source_excluded_rows': excluded,
                          'copies': args.copies, 'synthetic_rows': len(values),
                          'thresholds': len(thresholds), 'comparison_count': len(values)*len(thresholds),
                          'matched': True, 'true_signals': sum(map(sum, scalar_result)),
                          'repeat': args.repeat, 'scalar_seconds_median': scalar_time,
                          'vector_seconds_median': vector_time, 'scalar_seconds': scalar_runs,
                          'vector_seconds': vector_runs,
                          'measurement': 'comparison and output materialization; common parsing excluded',
                          'limitations': ['Replicated first-bar closes, not independent market observations.',
                                          'Signal comparisons only; no rule priority, fills, costs or P&L.',
                                          'Uses exact fixed-point 1e-8 prices within signed int64.']}))
        return 0
    except (KeyError, IndexError, TypeError, ValueError, OSError, UnicodeError) as exc:
        parser.exit(2, f'comparison: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
