"""Allowlist-only projection of private US grid audit events; never contacts a broker."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
EVENTS = {'broker_callback', 'order_observed', 'order_match', 'call_error', 'connection_changed'}
TASKS = {'NewOrder', 'Deal'}
STATUSES = {'unknown', 'working', 'filled'}
PHASES = {'logging_in', 'select_account', 'selecting_account', 'connected', 'logging_out',
          'logged_out', 'reconnect_wait', 'reconnect_failed'}
FUNCTIONS = {'SDK.USData.get_snapshots', 'SuperPyBroker.quote', 'SuperPyBroker.cancel',
             'Core.cmd_shutdown'}
ERRORS = {'GetDataError', 'KeyError', 'ValueError'}


def allowed(value, choices):
    return value if isinstance(value, str) and value in choices else 'other'


def normalize(row):
    event = row.get('event')
    if not isinstance(event, str) or event not in EVENTS:
        return None
    result = {'event': event}
    report = row.get('report')
    report = report if isinstance(report, dict) else {}
    if event == 'broker_callback':
        result['task'] = allowed(report.get('task'), TASKS)
    elif event == 'order_observed':
        result['status'] = allowed(report.get('status'), STATUSES)
        result['mode'] = allowed(row.get('mode'), {'live', 'simulation'})
    elif event == 'order_match':
        result['ambiguous_owner'] = row.get('ambiguous_owner') if type(row.get('ambiguous_owner')) is bool else None
    elif event == 'call_error':
        result['function'] = allowed(row.get('function'), FUNCTIONS)
        result['error_type'] = allowed(row.get('error_type'), ERRORS)
    elif event == 'connection_changed':
        result['phase'] = allowed(row.get('phase'), PHASES)
    return result


def project(source: Path, output: Path):
    source = source.resolve(strict=True)
    output = output.resolve()
    if output == REPO or REPO in output.parents:
        raise ValueError('output must be outside the repository')
    if output == source:
        raise ValueError('output cannot equal source')
    data = source.read_bytes()
    events = []
    for line in data.decode('utf-8-sig').splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            raise ValueError('audit row must be an object')
        event = normalize(row)
        if event is not None:
            events.append(event)
    if not events:
        raise ValueError('no recognized audit events')
    summary = {'schema': 'demo-us-audit-observations/v1', 'origin': 'local_audit_recording',
               'source_sha256': hashlib.sha256(data).hexdigest(), 'events': events}
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x', encoding='utf-8', newline='\n') as f:
        json.dump(summary, f, indent=2, sort_keys=True)
        f.write('\n')
    return {'source_sha256': summary['source_sha256'], 'selected_events': len(events),
            'counts': dict(sorted(Counter(e['event'] for e in events).items()))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(project(args.source, args.out), sort_keys=True))


if __name__ == '__main__':
    main()
