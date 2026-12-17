import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from steamer_card_engine.card_program import compile_plan
from steamer_card_engine.research_optimize import Cancelled, optimize
from steamer_card_engine.research_snapshot import snapshot

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'examples' / 'research_data'


def inputs():
    plan = compile_plan(card=ROOT / 'examples' / 'offline' / 'tw-oco.toml',
                        bindings={'position_symbol': 'SYN'})
    doc = json.loads((DATA / 'finlab.json').read_text(encoding='utf-8'))
    doc['metadata']['market'] = plan['plan']['market']
    doc['metadata']['session'] = plan['plan']['session']
    snap = snapshot(plan, doc, '2026-01-05T14:00:00+08:00')
    events = json.loads((DATA / 'synthetic-backtest.json').read_text(encoding='utf-8'))
    cases = events['cases'][:2]
    holdout = copy.deepcopy(cases)
    for case in holdout:
        case['id'] += '-holdout'
        for bar in case['bars']:
            for field in ('start', 'end', 'available_at'):
                bar[field] = bar[field].replace('2026-01-02', '2026-01-04').replace(
                    '2026-01-03', '2026-01-05')
    events['cases'] = cases + holdout
    config = {'schema': 'steamer-research-optimize-input/v1',
              'card_id': 'example.tw.exit-oco', 'rule_id': 'take_profit',
              'thresholds': ['106', '105', '104'], 'split_at': '2026-01-04T00:00:00Z',
              'max_evaluations': 6}
    return snap, events, config


def test_selection_is_frozen_before_holdout_and_baseline_is_explicit():
    snap, events, config = inputs()
    report = optimize(snap, events, config)
    assert report['selected_draft']['threshold'] == '104'
    assert report['evaluations'] == 6
    assert report['baseline']['in_sample']['filled_lots'] == 3
    assert report['selected_draft']['out_of_sample']['filled_lots'] == 3
    assert report == optimize(snap, events, config)
    changed = copy.deepcopy(events)
    for case in changed['cases'][2:]:
        case['bars'][1]['available_lots'] = 0
    modified = optimize(snap, changed, config)
    assert modified['selected_draft']['threshold'] == report['selected_draft']['threshold']
    assert modified['selected_draft']['out_of_sample']['filled_lots'] == 0
    assert modified['events_fingerprint'] != report['events_fingerprint']


def test_budget_cancel_and_temporal_boundary():
    snap, events, config = inputs()
    config['max_evaluations'] = 5
    with pytest.raises(ValueError, match='budget'):
        optimize(snap, events, config)
    config['max_evaluations'] = 6
    with pytest.raises(Cancelled):
        optimize(snap, events, config, cancel=lambda: True)
    counter = iter([False, False, False, True])
    with pytest.raises(Cancelled):
        optimize(snap, events, config, cancel=lambda: next(counter))
    config['split_at'] = '2026-01-03T01:30:00Z'
    with pytest.raises(ValueError, match='crosses'):
        optimize(snap, events, config)


def test_cli_and_cancel_file(tmp_path):
    snap, events, config = inputs()
    paths = [tmp_path / f'{name}.json' for name in ('snapshot', 'events', 'config')]
    for path, obj in zip(paths, (snap, events, config)):
        path.write_text(json.dumps(obj), encoding='utf-8')
    command = [sys.executable, '-m', 'steamer_card_engine.research_optimize',
               '--snapshot', str(paths[0]), '--input', str(paths[1]), '--config', str(paths[2])]
    result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == optimize(snap, events, config)
    cancel = tmp_path / 'cancel'
    cancel.touch()
    result = subprocess.run(command + ['--cancel-file', str(cancel)],
                            capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 3 and not result.stdout
