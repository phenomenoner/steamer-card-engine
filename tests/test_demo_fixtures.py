import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from project_demo_fixtures import project


def make_capture(path, *, source='live_raw', topic='accepted_trade'):
    rows = [
        {'topic': 'session_start', 'payload': {'quote_source': source, 'account': 'SECRET'}},
        {'topic': topic, 'payload': {'symbol': 'SECRET_SYMBOL', 'last': '105',
          'trade_shares': 1000, 'at': '2026-12-01T09:00:00+08:00', 'account': 'SECRET'}},
    ]
    path.write_text('\n'.join(json.dumps(r) for r in rows), encoding='utf-8')


def test_projection_is_deterministic_and_allowlisted(tmp_path):
    source = tmp_path / 'input.jsonl'
    make_capture(source)
    receipt = project(source, tmp_path / 'one')
    project(source, tmp_path / 'two')
    content = (tmp_path / 'one' / 'scenario.json').read_text()
    assert content == (tmp_path / 'two' / 'scenario.json').read_text()
    assert 'SECRET' not in content
    result = json.loads(content)
    assert result['origin'] == 'recorded_real'
    assert result['source_hash'] == receipt['source_sha256']
    assert result['events'][0]['match_kind'] == 'regular_trade'
    assert result['positions'] == {'DEMO_A': 2000}
    with pytest.raises(FileExistsError):
        project(source, tmp_path / 'one')


@pytest.mark.parametrize(('source_kind', 'topic'), [('offline', 'accepted_trade'), ('live_raw', 'raw_quote')])
def test_rejects_unproven_or_nontrade_capture(tmp_path, source_kind, topic):
    source = tmp_path / 'input.jsonl'
    make_capture(source, source=source_kind, topic=topic)
    with pytest.raises(ValueError):
        project(source, tmp_path / 'out')
    assert not (tmp_path / 'out').exists()
