"""Verify a native Win32 auto-reset event and its handle lifetime."""
import argparse
from pathlib import Path

import win32api
import win32event


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if not args.report.is_absolute():
        parser.error('--report requires an absolute path')

    event = win32event.CreateEvent(None, False, False, None)
    try:
        before = win32event.WaitForSingleObject(event, 0)
        win32event.SetEvent(event)
        signaled = win32event.WaitForSingleObject(event, 1000)
        after = win32event.WaitForSingleObject(event, 0)
        expected = (win32event.WAIT_TIMEOUT, win32event.WAIT_OBJECT_0, win32event.WAIT_TIMEOUT)
        if (before, signaled, after) != expected:
            raise AssertionError('unexpected event states: %r' % ((before, signaled, after),))
    finally:
        win32api.CloseHandle(event)

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text('{"pywin32":"pass"}', encoding='utf-8')


if __name__ == '__main__':
    main()
