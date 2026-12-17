"""Bounded offline threshold enumeration, with a frozen temporal holdout."""
from __future__ import annotations

import argparse
import copy
import json
from decimal import Decimal
from pathlib import Path

from .card_program import ProgramError, digest, load_plan, price
from .research_backtest import _hash, _instant, run as backtest
from .research_data import _time


class Cancelled(Exception):
    """A local cancellation request stopped evaluation."""


def _check_cancel(cancel):
    if cancel is not None and cancel():
        raise Cancelled('cancelled before next evaluation')


def _derived_snapshot(snapshot, card_id, rule_id, threshold):
    derived = copy.deepcopy(snapshot)
    artifact = derived['plan_artifact']
    card = next(c for c in artifact['plan']['cards'] if c['id'] == card_id)
    rule = next(r for r in card['rules'] if r['id'] == rule_id)
    rule['threshold'] = threshold
    artifact['plan_id'] = digest(artifact['plan'])
    derived['plan_id'] = artifact['plan_id']
    derived.pop('snapshot_fingerprint')
    derived['snapshot_fingerprint'] = _hash(derived)
    return derived


def _summary(report):
    results = report['results']
    return {'filled_lots': sum(item.get('filled_lots', 0) for item in results),
            'fees': str(sum((Decimal(item.get('fee', '0')) for item in results), Decimal(0))),
            'statuses': [item['status'] for item in results],
            'report_fingerprint': report['report_fingerprint']}


def optimize(snapshot, events, config, *, cancel=None):
    """Select on complete pre-split cases, then evaluate only winner and baseline after split."""
    _check_cancel(cancel)
    if not isinstance(config, dict) or set(config) != {
        'schema', 'card_id', 'rule_id', 'thresholds', 'split_at', 'max_evaluations'
    } or config['schema'] != 'steamer-research-optimize-input/v1':
        raise ValueError('invalid optimizer configuration')
    artifact = load_plan(snapshot['plan_artifact'])
    cards = [c for c in artifact['plan']['cards'] if c['id'] == config['card_id']]
    if len(cards) != 1:
        raise ValueError('unknown card')
    rules = [r for r in cards[0]['rules'] if r['id'] == config['rule_id']]
    if len(rules) != 1:
        raise ValueError('unknown rule')
    thresholds = config['thresholds']
    if not isinstance(thresholds, list) or not 1 <= len(thresholds) <= 50:
        raise ValueError('thresholds must contain 1 to 50 values')
    thresholds = [price(value, 'threshold') for value in thresholds]
    if len(set(thresholds)) != len(thresholds):
        raise ValueError('duplicate thresholds')
    thresholds.sort(key=Decimal)
    budget = config['max_evaluations']
    required = len(thresholds) + 3  # baseline in/out, candidates in, winner out
    if type(budget) is not int or not 1 <= budget <= 53 or required > budget:
        raise ValueError(f'evaluation budget must cover {required} runs and be at most 53')
    split = _instant(_time(config['split_at'], 'split_at'))
    if split > _instant(_time(snapshot['as_of'], 'as_of')):
        raise ValueError('split after snapshot cutoff')
    if not isinstance(events, dict) or not isinstance(events.get('cases'), list):
        raise ValueError('invalid events')
    cases = events['cases']
    if len(cases) > 1000 or sum(len(c.get('bars', [])) for c in cases) > 10000:
        raise ValueError('case or bar limit exceeded')
    before, after = [], []
    ids = [case['id'] for case in cases]
    if any(not isinstance(item, str) or not item.strip() for item in ids) or len(ids) != len(set(ids)):
        raise ValueError('case ids must be unique and nonempty across partitions')
    for case in cases:
        bars = case['bars']
        if not bars:
            raise ValueError('each case needs bars')
        starts = [_instant(_time(b['start'], 'start')) for b in bars]
        available = [_instant(_time(b['available_at'], 'available_at')) for b in bars]
        if max(available) < split:
            before.append(case)
        elif min(starts) >= split:
            after.append(case)
        else:
            raise ValueError('case crosses temporal split or is late')
    if not before or not after:
        raise ValueError('both temporal partitions need cases')
    train = {**events, 'cases': before}
    test = {**events, 'cases': after}
    used = 0

    def evaluate(snap, data):
        nonlocal used
        _check_cancel(cancel)
        if used >= budget:
            raise ValueError('evaluation budget exhausted')
        used += 1
        return _summary(backtest(snap, data))

    baseline_in = evaluate(snapshot, train)
    candidates = []
    for threshold in thresholds:
        derived = _derived_snapshot(snapshot, config['card_id'], config['rule_id'], threshold)
        result = evaluate(derived, train)
        candidates.append({'threshold': threshold, 'in_sample': result,
                           'derived_plan_id': derived['plan_id']})
    # Equal filled lots use the numerically smallest threshold. Fees are reported, not optimized.
    winner = min(candidates, key=lambda x: (-x['in_sample']['filled_lots'], Decimal(x['threshold'])))
    selected = _derived_snapshot(snapshot, config['card_id'], config['rule_id'], winner['threshold'])
    selected_out = evaluate(selected, test)
    baseline_out = evaluate(snapshot, test)
    result = {'schema': 'steamer-research-optimize-report/v1',
              'snapshot_fingerprint': snapshot['snapshot_fingerprint'],
              'events_fingerprint': _hash(events), 'config_fingerprint': _hash(config),
              'assumptions': events['assumptions'], 'split_at': _time(config['split_at'], 'split_at'),
              'selection_metric': 'maximum simulated filled lots; lower threshold wins ties',
              'baseline': {'plan_id': artifact['plan_id'], 'in_sample': baseline_in,
                           'out_of_sample': baseline_out},
              'candidates_in_sample': candidates,
              'selected_draft': {'card_id': config['card_id'], 'rule_id': config['rule_id'],
                                 'threshold': winner['threshold'],
                                 'derived_plan_id': selected['plan_id'],
                                 'out_of_sample': selected_out},
              'evaluations': used, 'max_evaluations': budget,
              'limitations': ['Research draft only; no execution or trading recommendation.',
                              'Filled lots is not return or profit; fees are reported separately.',
                              'Derived plan is simulated, not recompiled from source.',
                              'Cases reset independently; OHLC bars are not tick data.',
                              'Snapshot data is context only, not used for selection.']}
    return {**result, 'report_fingerprint': _hash(result)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', required=True, type=Path)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--cancel-file', type=Path, help='cancel if this local path exists')
    args = parser.parse_args()
    try:
        read = lambda path: json.loads(path.read_text(encoding='utf-8-sig'))  # noqa: E731
        report = optimize(read(args.snapshot), read(args.input), read(args.config),
                          cancel=lambda: args.cancel_file is not None and args.cancel_file.exists())
        print(json.dumps(report, ensure_ascii=True, sort_keys=True, allow_nan=False))
        return 0
    except Cancelled as exc:
        parser.exit(3, f'research-optimize: {exc}\n')
    except (ValueError, OSError, UnicodeError, KeyError, TypeError, ProgramError) as exc:
        parser.exit(2, f'research-optimize: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
