"""Create a deterministic, local point-in-time research snapshot; no execution."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from .card_program import ProgramError, load_plan
from .research_data import _time, normalize, visible_at


def snapshot(plan_artifact, document, as_of):
    """Bind a validated compiled plan to visible close observations and diagnostics."""
    artifact = load_plan(plan_artifact)
    dataset = normalize(document)
    plan = artifact['plan']
    metadata = dataset['metadata']
    cutoff = _time(as_of, 'as_of')
    symbols = sorted({rule['input']['symbol'] for card in plan['cards']
                      for rule in card['rules']})
    diagnostics = []
    for field in ('market', 'session'):
        if metadata[field] != plan[field]:
            diagnostics.append({'code': 'CONTEXT_MISMATCH', 'field': field,
                                'expected': plan[field], 'actual': metadata[field]})
    visible = [row for row in visible_at(dataset, cutoff) if row['symbol'] in symbols]
    for symbol in symbols:
        if symbol not in metadata['universe']:
            diagnostics.append({'code': 'SYMBOL_OUTSIDE_UNIVERSE', 'symbol': symbol})
        elif not any(row['symbol'] == symbol for row in visible):
            diagnostics.append({'code': 'NO_VISIBLE_OBSERVATIONS', 'symbol': symbol})
        elif not any(row['symbol'] == symbol and row['value'] is not None for row in visible):
            diagnostics.append({'code': 'ONLY_MISSING_VALUES', 'symbol': symbol})
        if any(row['symbol'] == symbol and row['available_at'] is None
               for row in dataset['observations']):
            diagnostics.append({'code': 'UNKNOWN_AVAILABILITY_EXCLUDED', 'symbol': symbol})
    diagnostics.append({'code': 'FIELD_NOT_PLAN_INPUT', 'field': 'close',
                        'message': 'Close observations are research data, not last_trade_price events.'})
    incompatible = any(d['code'] == 'CONTEXT_MISMATCH' for d in diagnostics)
    result = {'schema': 'steamer-research-snapshot/v1',
              'plan_id': artifact['plan_id'], 'plan_artifact': artifact,
              'dataset_fingerprint': dataset['fingerprint'], 'dataset_metadata': metadata,
              'as_of': cutoff, 'symbols': symbols, 'observations': [] if incompatible else visible,
              'diagnostics': diagnostics,
              'status': ('incompatible' if incompatible
                         else 'incomplete' if any(d['code'] in {
                             'SYMBOL_OUTSIDE_UNIVERSE', 'NO_VISIBLE_OBSERVATIONS',
                             'ONLY_MISSING_VALUES'} for d in diagnostics) else 'ok')}
    encoded = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                         allow_nan=False).encode('utf-8')
    return {**result, 'snapshot_fingerprint': 'sha256:' + hashlib.sha256(encoded).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', required=True, type=Path, help='compiled offline plan JSON')
    parser.add_argument('--data', required=True, type=Path, help='local dataset envelope JSON')
    parser.add_argument('--as-of', required=True, help='ISO timestamp with offset')
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_text(encoding='utf-8-sig'))
        data = json.loads(args.data.read_text(encoding='utf-8-sig'))
        result = snapshot(plan, data, args.as_of)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True, allow_nan=False))
        return {'ok': 0, 'incomplete': 3, 'incompatible': 4}[result['status']]
    except (OSError, UnicodeError, ValueError, ProgramError) as exc:
        parser.exit(2, f'research-snapshot: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
