"""Run the stdlib suite on installed Python 3.8-3.15 interpreters.

python tools/run_matrix.py --out matrix-results
python tools/run_matrix.py --python /path/to/python --skip-gui
"""

import argparse
import contextlib
import csv
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = ['3.%d' % minor for minor in range(8, 16)]
FIELDS = ['version', 'executable', 'platform', 'test', 'status', 'seconds', 'detail']


class Results(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.rows = []

    def startTest(self, test):
        super().startTest(test)
        self.started = time.monotonic()

    def record(self, test, status, detail=''):
        self.rows.append(dict(version=platform.python_version(), executable=sys.executable,
                              platform=sys.platform, test=test.id(), status=status,
                              seconds=round(time.monotonic() - self.started, 5), detail=detail))

    def addSuccess(self, test):
        self.record(test, 'pass')

    def addSkip(self, test, reason):
        self.record(test, 'skip', reason)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.record(test, 'fail', self.failures[-1][1])

    def addError(self, test, err):
        super().addError(test, err)
        self.record(test, 'error', self.errors[-1][1])


def worker():
    suite = unittest.defaultTestLoader.discover(str(ROOT / 'tests'), pattern='test_*.py')
    result = Results()
    with contextlib.redirect_stdout(io.StringIO()):
        suite.run(result)
    print(json.dumps(result.rows))
    return int(not result.wasSuccessful())


def discover():
    paths = {v: shutil.which('python' + v) for v in VERSIONS}
    if os.name == 'nt' and shutil.which('py'):
        # py -3.x may not select non-PythonCore providers (e.g. Astral).
        output = subprocess.run(['py', '-0p'], stdout=subprocess.PIPE, text=True,
                                errors='replace', timeout=15).stdout
        for line in output.splitlines():
            match = re.search(r'(3\.\d+)\b.*?([A-Za-z]:\\.*?\.exe)\s*$', line, re.I)
            if match and match[1] in paths:
                paths[match[1]] = match[2]
    current = '%d.%d' % sys.version_info[:2]
    if current in paths:
        paths[current] = sys.executable
    return paths.items()


def run(version, exe, skip_gui):
    info = dict(version=version, executable=exe or '', platform=sys.platform,
                test='interpreter', seconds=0)
    if not exe:
        return [dict(info, status='skip', detail='interpreter not found')]
    env = os.environ.copy()
    if skip_gui:
        env['PACKGO_SKIP_GUI'] = '1'
    try:
        proc = subprocess.run([exe, '-B', str(Path(__file__).resolve()), '--worker'],
                              env=env, capture_output=True, encoding='utf-8',
                              errors='replace', timeout=600)
        rows = json.loads(proc.stdout or '[]')
        if not rows or proc.returncode not in (0, 1):
            raise ValueError('worker exit %s: %s' % (proc.returncode, proc.stderr))
        if version and not rows[0]['version'].startswith(version + '.'):
            raise ValueError('unexpected version: ' + rows[0]['version'])
        return rows
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return [dict(info, status='error', detail=str(exc))]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--python', action='append', help='executable; repeat to override discovery')
    parser.add_argument('--out', type=Path, default=Path('matrix-results'), help='report directory')
    parser.add_argument('--skip-gui', action='store_true', help='disable Tk even when installed')
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        return worker()
    targets = [('', exe) for exe in args.python] if args.python else discover()
    rows = []
    for version, exe in targets:
        batch = run(version, exe, args.skip_gui)
        rows.extend(batch)
        print(batch[0]['version'] or exe, *[row['status'] for row in batch])
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / 'matrix.json').write_text(json.dumps(rows, indent=2) + '\n', encoding='utf-8')
    with (args.out / 'matrix.csv').open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print('Reports:', args.out.resolve())
    return int(any(r['status'] in ('error', 'fail') for r in rows)
               or not any(r['status'] == 'pass' for r in rows))


if __name__ == '__main__':
    sys.exit(main())
