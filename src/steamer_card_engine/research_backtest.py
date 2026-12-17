"""Independent, offline close-signal and next-open research simulation."""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .card_program import ProgramError, load_plan
from .research_data import _time


def _hash(obj):
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                     allow_nan=False).encode('utf-8')
    return 'sha256:' + hashlib.sha256(raw).hexdigest()


def _instant(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def _dec(value, name, *, positive=False):
    if not isinstance(value, str):
        raise ValueError(f'{name} must be a decimal string')
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f'invalid {name}') from exc
    if not number.is_finite() or number < 0 or (positive and number == 0):
        raise ValueError(f'invalid {name}')
    return number


def _int(value, name, *, positive=False):
    if type(value) is not int or value < (1 if positive else 0):
        raise ValueError(f'{name} must be a nonnegative integer')
    return value


def run(snapshot, document):
    """Simulate independent scenarios with close decisions and next-open fills only."""
    if not isinstance(snapshot, dict) or snapshot.get('schema') != 'steamer-research-snapshot/v1':
        raise ValueError('expected a research snapshot')
    body = {k: v for k, v in snapshot.items() if k != 'snapshot_fingerprint'}
    if snapshot.get('snapshot_fingerprint') != _hash(body):
        raise ValueError('snapshot fingerprint mismatch')
    artifact = load_plan(snapshot['plan_artifact'])
    if snapshot.get('plan_id') != artifact['plan_id'] or snapshot.get('status') != 'ok':
        raise ValueError('snapshot must be compatible, complete and bound to its plan')
    cutoff = _time(snapshot['as_of'], 'snapshot.as_of')
    if not isinstance(document, dict) or set(document) != {
        'schema', 'market', 'session', 'assumptions', 'cases'
    } or document['schema'] != 'steamer-research-backtest-input/v1':
        raise ValueError('invalid backtest input schema')
    plan = artifact['plan']
    if any(document[k] != plan[k] for k in ('market', 'session')):
        raise ValueError('backtest market/session mismatch')
    assumptions = document['assumptions']
    if not isinstance(assumptions, dict) or set(assumptions) != {
        'fee_bps', 'slippage_bps', 'shares_per_lot', 'fill_policy'
    } or assumptions['fill_policy'] != 'next_open_only':
        raise ValueError('explicit next_open_only assumptions required')
    fee = _dec(assumptions['fee_bps'], 'fee_bps')
    slip = _dec(assumptions['slippage_bps'], 'slippage_bps')
    if fee > 10000 or slip >= 10000:
        raise ValueError('bps out of range')
    shares = _int(assumptions['shares_per_lot'], 'shares_per_lot', positive=True)
    cases = document['cases']
    if not isinstance(cases, list) or not cases:
        raise ValueError('cases must be a nonempty list')
    cards = {card['id']: card for card in plan['cards']}
    results, seen = [], set()
    for case in cases:
        if not isinstance(case, dict) or set(case) != {'id', 'card_id', 'bars'}:
            raise ValueError('invalid case')
        case_id = case['id']
        if not isinstance(case_id, str) or not case_id.strip() or case_id in seen:
            raise ValueError('case id must be unique and nonempty')
        seen.add(case_id)
        if case['card_id'] not in cards:
            raise ValueError('unknown card_id')
        card = cards[case['card_id']]
        bars = case['bars']
        if not isinstance(bars, list) or not bars:
            raise ValueError('bars must be a nonempty list')
        parsed, previous_end = [], None
        for bar in bars:
            if not isinstance(bar, dict) or set(bar) != {
                'symbol', 'start', 'end', 'available_at', 'open', 'high', 'low', 'close',
                'available_lots'
            }:
                raise ValueError('invalid bar')
            start, end, available = (_time(bar[x], x) for x in ('start', 'end', 'available_at'))
            if (_instant(start) >= _instant(end) or _instant(end) > _instant(available)
                    or _instant(available) > _instant(cutoff)):
                raise ValueError('bar time/availability exceeds snapshot cutoff or is invalid')
            if previous_end is not None and _instant(start) < _instant(previous_end):
                raise ValueError('bars overlap or are out of order')
            previous_end = end
            if not isinstance(bar['symbol'], str) or not bar['symbol']:
                raise ValueError('invalid bar symbol')
            values = [bar[x] for x in ('open', 'high', 'low', 'close')]
            if all(x is None for x in values):
                if bar['available_lots'] is not None:
                    raise ValueError('missing bar must have unknown quantity')
                parsed.append((bar, start, end, available, None))
                continue
            if any(x is None for x in values):
                raise ValueError('partial OHLC bar is invalid')
            o, h, lo, c = [_dec(x, 'OHLC', positive=True) for x in values]
            if h < max(o, lo, c) or lo > min(o, h, c):
                raise ValueError('invalid OHLC range')
            _int(bar['available_lots'], 'available_lots')
            parsed.append((bar, start, end, available, (o, h, lo, c)))
        outcome = {'id': case_id, 'status': 'no_signal'}
        for index, (bar, start, end, available, values) in enumerate(parsed):
            if index and _instant(parsed[index - 1][3]) > _instant(start):
                outcome = {'id': case_id, 'status': 'data_not_available_before_next_open'}
                break
            if values is None:
                outcome = {'id': case_id, 'status': 'missing_bar', 'at': start}
                break
            matching = [r for r in card['rules'] if r['input']['symbol'] == bar['symbol'] and
                        ((r['operator'] == 'gte' and values[3] >= Decimal(r['threshold'])) or
                         (r['operator'] == 'lte' and values[3] <= Decimal(r['threshold'])))]
            if not matching:
                continue
            rule = matching[0]
            outcome = {'id': case_id, 'status': 'no_next_bar', 'rule': rule['id'],
                       'decision_at': available}
            if index + 1 == len(parsed):
                break
            next_bar, next_start, _, _, next_values = parsed[index + 1]
            if _instant(next_start) < _instant(available):
                outcome['status'] = 'data_not_available_before_next_open'
                break
            intent = rule['intent']
            if next_bar['symbol'] != intent['symbol'] or next_values is None:
                outcome['status'] = 'missing_next_bar'
                break
            opening, high, low, _ = next_values
            limit = Decimal(intent['limit_price'])
            buy = intent['side'] == 'buy'
            execution = opening * (Decimal(1) + (slip if buy else -slip) / 10000)
            cross = execution <= limit if buy else execution >= limit
            touched = low <= limit if buy else high >= limit
            if not cross:
                outcome['status'] = 'ambiguous_intrabar' if touched else 'limit_miss'
                break
            qty = min(intent['lots'], next_bar['available_lots'])
            if not qty:
                outcome['status'] = 'no_liquidity'
                break
            outcome.update(status='filled' if qty == intent['lots'] else 'partial_fill',
                           filled_lots=qty, unfilled_lots=intent['lots'] - qty,
                           fill_price=str(execution),
                           fee=str(execution * qty * shares * fee / 10000),
                           fill_at=next_start)
            break
        results.append(outcome)
    report = {'schema': 'steamer-research-backtest-report/v1',
              'snapshot_fingerprint': snapshot['snapshot_fingerprint'],
              'plan_id': artifact['plan_id'], 'input_fingerprint': _hash(document),
              'assumptions': assumptions, 'results': results,
              'limitations': ['Independent reset per case; no positions, P&L or persistent orders.',
                              'Close signal is a research proxy, not a last-trade event.',
                              'Intrabar touch is unknown, never assumed filled.',
                              'OHLC input has its own identity; it is not the snapshot dataset.']}
    return {**report, 'report_fingerprint': _hash(report)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', required=True, type=Path)
    parser.add_argument('--input', required=True, type=Path)
    args = parser.parse_args()
    try:
        snap = json.loads(args.snapshot.read_text(encoding='utf-8-sig'))
        document = json.loads(args.input.read_text(encoding='utf-8-sig'))
        print(json.dumps(run(snap, document), sort_keys=True, ensure_ascii=True, allow_nan=False))
        return 0
    except (ValueError, OSError, UnicodeError, ProgramError, KeyError, TypeError) as exc:
        parser.exit(2, f'research-backtest: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
