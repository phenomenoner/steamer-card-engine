import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from steamer_card_engine.card_program import ProgramError, compile_plan
from steamer_card_engine.research_snapshot import snapshot

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'examples' / 'research_data'


def data(name='finlab'):
    return json.loads((FIXTURES / f'{name}.json').read_text(encoding='utf-8'))


def context_doc(artifact, name='finlab'):
    doc = data(name)
    doc['metadata']['market'] = artifact['plan']['market']
    doc['metadata']['session'] = artifact['plan']['session']
    return doc


def test_snapshot_matches_vendor_shapes_and_excludes_future():
    # Bind a real compiled plan to the fixture symbol.
    artifact = compile_plan(card=ROOT / 'examples' / 'offline' / 'tw-oco.toml',
                            bindings={'position_symbol': 'SYN'})
    snapshots = [snapshot(artifact, context_doc(artifact, name), '2026-01-02T14:00:00+08:00')
                 for name in ('finlab', 'finmind', 'finnhub')]
    assert snapshots[0] == snapshots[1] == snapshots[2]
    assert snapshots[0]['status'] == 'ok'
    assert [r['value'] for r in snapshots[0]['observations']] == [100]
    assert snapshots[0]['plan_id'] == artifact['plan_id']
    assert any(d['code'] == 'FIELD_NOT_PLAN_INPUT' for d in snapshots[0]['diagnostics'])
    assert snapshots[0] == snapshot(artifact, context_doc(artifact), '2026-01-02T06:00:00Z')
    assert snapshot(artifact, context_doc(artifact), '2026-01-05T14:00:00+08:00')[
        'snapshot_fingerprint'] != snapshots[0]['snapshot_fingerprint']


def test_context_missing_availability_and_tampered_plan():
    artifact = compile_plan(card=ROOT / 'examples' / 'offline' / 'tw-oco.toml',
                            bindings={'position_symbol': 'SYN'})
    doc = data()
    doc['timing']['2026-01-02']['available_at'] = None
    result = snapshot(artifact, doc, '2026-01-02T14:00:00+08:00')
    codes = [d['code'] for d in result['diagnostics']]
    assert result['status'] == 'incompatible'
    assert codes.count('CONTEXT_MISMATCH') == 2
    assert 'NO_VISIBLE_OBSERVATIONS' in codes
    assert 'UNKNOWN_AVAILABILITY_EXCLUDED' in codes
    assert not result['observations']
    compatible = context_doc(artifact)
    compatible['timing']['2026-01-02']['available_at'] = None
    assert snapshot(artifact, compatible, '2026-01-02T06:00:00Z')['status'] == 'incomplete'
    changed = copy.deepcopy(artifact)
    changed['plan']['id'] = 'tampered'
    with pytest.raises(ProgramError):
        snapshot(changed, doc, '2026-01-02T14:00:00+08:00')


def test_cli(tmp_path):
    artifact = compile_plan(card=ROOT / 'examples' / 'offline' / 'tw-oco.toml',
                            bindings={'position_symbol': 'SYN'})
    plan_path = tmp_path / 'plan.json'
    data_path = tmp_path / 'data.json'
    plan_path.write_text(json.dumps(artifact), encoding='utf-8')
    data_path.write_text(json.dumps(context_doc(artifact)), encoding='utf-8')
    command = [sys.executable, '-m', 'steamer_card_engine.research_snapshot', '--plan',
               str(plan_path), '--data', str(data_path), '--as-of', '2026-01-02T06:00:00Z']
    run = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
    assert run.returncode == 0, run.stderr
    assert len(json.loads(run.stdout)['observations']) == 1
    data_path.write_text(json.dumps(data()), encoding='utf-8')
    run = subprocess.run(command, capture_output=True, text=True, encoding='utf-8')
    assert run.returncode == 4
    incompatible = json.loads(run.stdout)
    assert incompatible['status'] == 'incompatible'
    assert incompatible['observations'] == []
