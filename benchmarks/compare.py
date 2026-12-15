#!/usr/bin/env python3
"""Compare two benchmark JSON documents and verify decision and count consistency."""
import argparse
import json
from pathlib import Path


def key(record):
    return record['scenario'], record.get('bytes')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before')
    parser.add_argument('after')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    before = json.loads(Path(args.before).read_text())
    after = json.loads(Path(args.after).read_text())
    old = {key(record): record for record in before['results']}
    new = {key(record): record for record in after['results']}
    if old.keys() != new.keys():
        raise SystemExit('benchmark scenarios differ')
    records = []
    consistent = True
    for identity in sorted(old, key=str):
        previous, current = old[identity], new[identity]
        same = all(previous.get(field) == current.get(field) for field in ('decision', 'counts'))
        consistent = consistent and same
        row = dict(scenario=identity[0], consistent=same,
                   before_seconds=previous['seconds'], after_seconds=current['seconds'],
                   before_peak_memory=previous['peak_memory'], after_peak_memory=current['peak_memory'])
        if identity[1] is not None:
            row['bytes'] = identity[1]
        if 'git_subprocesses' in previous:
            row['before_git_subprocesses'] = previous['git_subprocesses']
            row['after_git_subprocesses'] = current['git_subprocesses']
        if previous['seconds']:
            row['speedup'] = current['seconds'] and previous['seconds'] / current['seconds']
        records.append(row)
    document = dict(version=1, before_python=before['python'], after_python=after['python'],
                    decision_and_count_consistency=consistent, results=records)
    Path(args.output).write_text(json.dumps(document, indent=2, sort_keys=True) + '\n')
    print(f'{len(records)} benchmark comparisons; decision and count consistency: {consistent}')
    return 0 if consistent else 1


if __name__ == '__main__':
    raise SystemExit(main())
