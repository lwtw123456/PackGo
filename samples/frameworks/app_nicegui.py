"""Check NiceGUI's value-change dispatch without a browser or server."""
import argparse
import json
from pathlib import Path

from nicegui import ui


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if not args.report.is_absolute():
        parser.error('--report must be an absolute path')

    with ui.column():
        total = ui.label('Pending')

        def recalculate(event):
            total.set_text('Total: %d' % (int(event.value) * 7))

        quantity = ui.input('Quantity', value='1', on_change=recalculate)
        for value, expected in [('6', 'Total: 42'), ('3', 'Total: 21')]:
            quantity.set_value(value)
            if total.text != expected:
                raise RuntimeError('NiceGUI change event did not update the total')

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps({'nicegui': 'pass'}), encoding='utf-8')


if __name__ == '__main__':
    main()
