"""Merge packaged runs; a later rerun replaces the same version/app/profile."""
import argparse
from collections import Counter
import csv
import json
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folders', nargs='+', type=Path, help='report directories, oldest first')
    parser.add_argument('--out', type=Path, default=Path('matrix-results/summary.csv'))
    args = parser.parse_args()
    rows = {}
    for folder in args.folders:
        for row in json.loads((folder / 'results.json').read_text(encoding='utf-8')):
            key = row['version'], row['app'], row['profile']
            log = folder / ('-'.join(key) + '.log')
            row['log'] = os.path.relpath(log, args.out.parent) if log.exists() and row['status'] != 'skip' else ''
            rows[key] = row
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['python', 'app', 'profile', 'status', 'seconds', 'detail', 'log'],
                                extrasaction='ignore')
        writer.writeheader()
        for key in sorted(rows, key=lambda k: (int(k[0].split('.')[1]), k[1:])):
            writer.writerow(rows[key])
    counts = Counter(row['status'] for row in rows.values())
    print(len(rows), dict(counts))
    return int(bool(counts['fail']) or not counts['pass'])


if __name__ == '__main__':
    raise SystemExit(main())
