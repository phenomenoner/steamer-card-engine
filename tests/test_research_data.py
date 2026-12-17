"""Offline, synthetic tests of the point-in-time import boundary."""
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from steamer_card_engine.research_data import normalize, visible_at

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'examples' / 'research_data'


def fixture(name='finlab'):
    return json.loads((FIXTURES / f'{name}.json').read_text(encoding='utf-8'))


def test_vendor_shaped_fixtures_normalize_identically():
    outputs = [normalize(fixture(name)) for name in ('finlab', 'finmind', 'finnhub')]
    assert outputs[0] == outputs[1] == outputs[2]
    assert len(outputs[0]['fingerprint']) == len('sha256:') + 64
    assert [r['value'] for r in outputs[0]['observations']] == [100, 101]


def test_point_in_time_unknown_and_boundary():
    doc = fixture()
    doc['timing']['2026-01-05']['available_at'] = None
    ds = normalize(doc)
    assert not visible_at(ds, '2026-01-02T13:59:59+08:00')
    assert len(visible_at(ds, '2026-01-02T14:00:00+08:00')) == 1
    assert len(visible_at(ds, '2030-01-01T00:00:00Z')) == 1


def test_fingerprint_is_stable_and_changes_with_data_or_metadata():
    doc = fixture()
    reordered = copy.deepcopy(doc)
    reordered['data']['rows'] = dict(reversed(list(reordered['data']['rows'].items())))
    assert normalize(doc)['fingerprint'] == normalize(reordered)['fingerprint']
    reordered['metadata']['adjustment'] = 'different'
    assert normalize(doc)['fingerprint'] != normalize(reordered)['fingerprint']
    reordered = copy.deepcopy(doc)
    reordered['data']['rows']['2026-01-02']['SYN'] = None
    assert normalize(reordered)['observations'][0]['value'] is None
    assert normalize(doc)['fingerprint'] != normalize(reordered)['fingerprint']


@pytest.mark.parametrize('defect', ['missing_license', 'unknown_symbol', 'early_availability',
                                    'naive_time', 'duplicate', 'nonfinite', 'missing_timing',
                                    'unequal_arrays', 'before_candle'])
def test_rejects_invalid_inputs(defect):
    doc = fixture('finnhub' if defect in {'unequal_arrays', 'before_candle'} else 'finmind')
    if defect == 'missing_license':
        del doc['metadata']['license']
    elif defect == 'unknown_symbol':
        doc['data'][0]['stock_id'] = 'OTHER'
    elif defect == 'early_availability':
        doc['timing']['2026-01-02']['occurred_at'] = '2026-01-02T13:30:00.5+08:00'
        doc['timing']['2026-01-02']['available_at'] = '2026-01-02T13:30:00+08:00'
    elif defect == 'naive_time':
        doc['timing']['2026-01-02']['available_at'] = '2026-01-02T14:00:00'
    elif defect == 'duplicate':
        doc['data'].append(copy.deepcopy(doc['data'][0]))
    elif defect == 'nonfinite':
        doc['data'][0]['close'] = float('nan')
    elif defect == 'missing_timing':
        doc['timing'].clear()
    elif defect == 'unequal_arrays':
        doc['data']['c'].pop()
    elif defect == 'before_candle':
        key = str(doc['data']['t'][0])
        doc['timing'][key]['occurred_at'] = '2026-01-01T00:00:00Z'
    with pytest.raises(ValueError):
        normalize(doc)


def test_cli_local_file_and_bad_input(tmp_path):
    command = [sys.executable, '-m', 'steamer_card_engine.research_data']
    run = subprocess.run(command + [str(FIXTURES / 'finlab.json'), '--as-of',
                                   '2026-01-02T14:00:00+08:00'],
                         capture_output=True, text=True, encoding='utf-8')
    assert run.returncode == 0, run.stderr
    assert len(json.loads(run.stdout)['observations']) == 1
    bad = tmp_path / 'bad.json'
    bad.write_text('{}', encoding='utf-8')
    run = subprocess.run(command + [str(bad)], capture_output=True, text=True, encoding='utf-8')
    assert run.returncode == 2
