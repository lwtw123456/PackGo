"""Exercise Flet controls and their registered callback without a desktop client."""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import flet as ft


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if not args.report.is_absolute():
        parser.error('--report must be an absolute path')

    status = ft.Text('Pending')

    def changed(event):
        status.value = 'Done' if event.control.value else 'Open'

    task = ft.Checkbox(label='Review invoice', value=False, on_change=changed)
    panel = ft.Column(controls=[task, status])
    # Simulate the client setting the control state before dispatching change.
    for checked, expected in [(True, 'Done'), (False, 'Open')]:
        task.value = checked
        task.on_change(SimpleNamespace(control=task, name='change', data=str(checked).lower()))
        if panel.controls[1].value != expected:
            raise RuntimeError('Flet checkbox callback did not update the task status')

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps({'flet': 'pass'}), encoding='utf-8')


if __name__ == '__main__':
    main()
