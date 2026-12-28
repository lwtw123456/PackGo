"""Shared Qt5/6 smoke check; each entry imports just one binding."""

import argparse
import json
import os
import sys
from pathlib import Path


def options():
    parser = argparse.ArgumentParser(description='Exercise a widget and its event loop')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    if args.report and not args.report.is_absolute():
        parser.error('--report requires an absolute path')
    return args


def passed(args, binding):
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps({binding: 'pass'}), encoding='utf-8')
    return 0


def run(binding, load):
    args = options()
    if args.headless:
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    try:
        core, widgets = load()
    except ModuleNotFoundError as exc:
        if exc.name != binding or os.environ.get('PACKGO_DATA'):
            raise
        print('SKIP %s: %s' % (binding, exc))
        return 77

    app = widgets.QApplication([sys.argv[0]])
    label = widgets.QLabel('PackGo: ' + binding)
    label.resize(320, 100)
    if not args.headless:
        label.show()

    def tick():
        label.setText('ready')
        app.quit()

    core.QTimer.singleShot(0 if args.headless else 750, tick)
    execute = getattr(app, 'exec', None) or app.exec_
    result = execute()
    if result or label.text() != 'ready':
        raise RuntimeError('Qt timer callback did not complete successfully')
    print('PASS %s: Qt %s, platform %s' % (binding, core.qVersion(), app.platformName()))
    return passed(args, binding)
