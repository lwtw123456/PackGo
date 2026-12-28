"""Probe optional bindings in separate processes; run from source only."""

import argparse
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--headless', action='store_true')
    args = parser.parse_args()
    failed = False
    for name in ('gui_pyside6', 'gui_pyqt6', 'gui_pyside2', 'gui_pyqt5', 'tk_widget'):
        cmd = [sys.executable, '-B', str(Path(__file__).with_name(name + '.py'))]
        if args.headless:
            cmd.append('--headless')
        try:
            result = subprocess.run(cmd, timeout=30)
        except subprocess.TimeoutExpired:
            print('FAIL %s: timeout' % name, flush=True)
            failed = True
            continue
        if result.returncode not in (0, 77):
            print('FAIL %s: exit %s' % (name, result.returncode), flush=True)
            failed = True
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
