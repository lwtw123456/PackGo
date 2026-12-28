"""Compute invoice totals off the Tk thread and display the result."""
import argparse
import asyncio
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import json
import multiprocessing as mp
import os
from pathlib import Path
import sys
import tkinter as tk


def subtotal(item):
    quantity, cents = item
    return os.getpid(), quantity * cents


async def calculate():
    loop = asyncio.get_running_loop()
    items = [(3, 125), (2, 250), (1, 399)]
    with ProcessPoolExecutor(2, mp_context=mp.get_context('spawn')) as pool:
        lines = await asyncio.gather(*(loop.run_in_executor(pool, subtotal, item) for item in items))
    if any(pid == os.getpid() for pid, _ in lines):
        raise RuntimeError('invoice was computed in the GUI process')
    return sum(amount for _, amount in lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    root = tk.Tk()
    root.title('PackGo invoice')
    total = tk.Label(root, width=32, text='Calculating...')
    total.pack(padx=20, pady=15)
    ticks = 0
    try:
        with ThreadPoolExecutor(1) as thread:
            future = thread.submit(lambda: asyncio.run(calculate()))

            def refresh():
                nonlocal ticks
                ticks += 1
                if not future.done():
                    root.after(20, refresh)
                    return
                if not future.exception():
                    cents = future.result()
                    total.configure(text='Total: %d.%02d' % divmod(cents, 100))
                root.after(200, root.quit)

            root.after(0, refresh)
            root.mainloop()
            future.result(timeout=30)
            if not ticks or total.cget('text') != 'Total: 12.74':
                raise AssertionError('GUI did not show the correct invoice total')
    finally:
        root.destroy()
    if args.report:
        args.report.write_text(json.dumps({'dashboard': 'pass'}), encoding='utf-8')


if __name__ == '__main__':
    mp.freeze_support()
    sys.exit(main())
