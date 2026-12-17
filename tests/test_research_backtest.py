import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from steamer_card_engine.card_program import compile_plan
from steamer_card_engine.research_backtest import run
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
    return snap, events


def test_results_and_identity():
    snap, events = inputs()
    report = run(snap, events)
    assert [r['status'] for r in report['results']] == [
        'filled', 'partial_fill', 'limit_miss', 'ambiguous_intrabar']
    filled, partial = report['results'][:2]
    assert filled['filled_lots'] == 2 and partial['filled_lots'] == 1
    assert partial['unfilled_lots'] == 1
    assert filled['fill_price'] == '103.9480' and filled['fee'] == '207.8960'
    assert report == run(snap, events)
    changed = copy.deepcopy(events)
    changed['assumptions']['fee_bps'] = '11'
    assert run(snap, changed)['report_fingerprint'] != report['report_fingerprint']


def test_reject_future_missing_assumptions_and_tampering():
    snap, events = inputs()
    changed = copy.deepcopy(events)
    changed['cases'][0]['bars'][1]['available_at'] = '2030-01-01T00:00:00Z'
    with pytest.raises(ValueError, match='cutoff'):
        run(snap, changed)
    changed = copy.deepcopy(events)
    del changed['assumptions']['fee_bps']
    with pytest.raises(ValueError, match='assumptions'):
        run(snap, changed)
    snap['plan_id'] = 'tampered'
    with pytest.raises(ValueError, match='fingerprint'):
        run(snap, events)


def test_missing_bars_and_late_visibility():
    snap, events = inputs()
    changed = copy.deepcopy(events)
    bar = changed['cases'][0]['bars'][1]
    bar.update(open=None, high=None, low=None, close=None, available_lots=None)
    assert run(snap, changed)['results'][0]['status'] == 'missing_next_bar'
    changed = copy.deepcopy(events)
    changed['cases'][0]['bars'][0]['available_at'] = '2026-01-03T01:30:00Z'
    assert run(snap, changed)['results'][0]['status'] == 'data_not_available_before_next_open'


def test_cli(tmp_path):
    snap, events = inputs()
    path = tmp_path / 'snapshot.json'
    path.write_text(json.dumps(snap), encoding='utf-8')
    result = subprocess.run([sys.executable, '-m', 'steamer_card_engine.research_backtest',
                             '--snapshot', str(path), '--input',
                             str(DATA / 'synthetic-backtest.json')],
                            capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == run(snap, events)
