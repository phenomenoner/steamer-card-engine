import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from project_demo_faults import project


def test_synthetic_fault_and_callback_projection_is_allowlisted(tmp_path):
    rows = [
        {'event': 'broker_callback', 'report': {'task': 'Deal', 'symbol': 'SECRET', 'msg': 'SECRET'}},
        {'event': 'order_observed', 'mode': 'live', 'report': {'status': 'unknown', 'filled': 10}},
        {'event': 'order_observed', 'mode': 'live', 'report': {'status': 'filled'}},
        {'event': 'call_error', 'function': 'SDK.USData.get_snapshots',
         'error_type': 'GetDataError', 'message': 'SECRET'},
        {'event': 'call_error', 'function': 'SECRET', 'error_type': 'SECRET'},
        {'event': 'irrelevant', 'secret': 'SECRET'},
    ]
    source = tmp_path / 'source.jsonl'
    source.write_text('\n'.join(json.dumps(r) for r in rows), encoding='utf-8')
    result = project(source, tmp_path / 'a.json')
    project(source, tmp_path / 'b.json')
    payload = (tmp_path / 'a.json').read_text()
    assert payload == (tmp_path / 'b.json').read_text()
    assert 'SECRET' not in payload
    events = json.loads(payload)['events']
    assert [e['event'] for e in events] == ['broker_callback', 'order_observed',
        'order_observed', 'call_error', 'call_error']
    assert events[0]['task'] == 'Deal'
    assert events[1]['status'] == 'unknown'
    assert events[2]['status'] == 'filled'
    assert events[3]['error_type'] == 'GetDataError'
    assert events[4]['function'] == events[4]['error_type'] == 'other'
    assert result['selected_events'] == 5
    with pytest.raises(FileExistsError):
        project(source, tmp_path / 'a.json')


def test_unrecognized_rows_are_not_evidence(tmp_path):
    source = tmp_path / 'source.jsonl'
    source.write_text('{"event":"other"}\n', encoding='utf-8')
    with pytest.raises(ValueError):
        project(source, tmp_path / 'out.json')
    assert not (tmp_path / 'out.json').exists()
