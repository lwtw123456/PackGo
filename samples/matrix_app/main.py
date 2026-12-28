"""PackGo: verify real GUI events, worker results and process boundaries."""
import argparse
import asyncio
import json
import multiprocessing as mp
import os
import sys
import threading
import traceback
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from multiprocessing import shared_memory
from pathlib import Path

CTX = mp.get_context('spawn')
VALUES = [2, 3, 4]
SQUARES = [4, 9, 16]


def check(actual, expected):
    if actual != expected:
        raise AssertionError('%r != %r' % (actual, expected))


def square(n):
    return n * n


def fail():
    raise ValueError('worker failure')


def test_tk():
    import tkinter as tk
    root = tk.Tk()
    try:
        root.withdraw()
        label = tk.Label(root, text='pending')
        label.pack()
        root.after(0, lambda: label.configure(text='ready'))
        root.update()
        check(label.cget('text'), 'ready')
    finally:
        root.destroy()


def test_threads():
    barrier = threading.Barrier(3, timeout=5)
    ids = set()
    lock = threading.Lock()

    def worker():
        barrier.wait()
        with lock:
            ids.add(threading.get_ident())

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join(5)
    check(len(ids), 2)


def test_threadpool():
    with ThreadPoolExecutor(2) as pool:
        check(list(pool.map(square, VALUES)), SQUARES)


async def pipeline():
    loop = asyncio.get_running_loop()
    jobs = [loop.run_in_executor(None, square, n) for n in VALUES]
    check(await asyncio.wait_for(asyncio.gather(*jobs), 10), SQUARES)
    task = asyncio.create_task(asyncio.sleep(60))
    await asyncio.sleep(0)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    check(task.cancelled(), True)
    with ProcessPoolExecutor(1, mp_context=CTX) as pool:
        check(await loop.run_in_executor(pool, square, 7), 49)


def identity():
    return os.getpid(), mp.get_start_method(), sys.executable, os.getcwd()


def test_method(method):
    with mp.get_context(method).Pool(1) as pool:
        pid, actual, exe, cwd = pool.apply_async(identity).get(15)
        check(pid != os.getpid(), True)
        check((actual, exe, cwd), (method, sys.executable, os.getcwd()))


def test_pool():
    with CTX.Pool(2) as pool:
        check(pool.apply(square, (5,)), 25)
        check(pool.apply_async(square, (6,)).get(15), 36)
        check(pool.map(square, VALUES), SQUARES)
        check(pool.map_async(square, VALUES).get(15), SQUARES)
        check(list(pool.imap(square, VALUES)), SQUARES)
        check(sorted(pool.imap_unordered(square, VALUES)), SQUARES)
        pairs = [(n, 2) for n in VALUES]
        check(pool.starmap(pow, pairs), SQUARES)
        check(pool.starmap_async(pow, pairs).get(15), SQUARES)


def test_executor():
    with ProcessPoolExecutor(2, mp_context=CTX) as pool:
        check(list(pool.map(square, VALUES)), SQUARES)
        try:
            pool.submit(fail).result(15)
        except ValueError as exc:
            check(str(exc), 'worker failure')
        else:
            raise AssertionError('lost child exception')
        check(pool.submit(square, 7).result(15), 49)


def run_child(target, *args, expected=0):
    proc = CTX.Process(target=target, args=args)
    proc.start()
    try:
        proc.join(15)
        check(proc.exitcode, expected)
    finally:
        if proc.is_alive():
            proc.kill()
            proc.join(5)
        proc.close()


def send(q, pipe):
    with pipe:
        pipe.send((os.getpid(), square(q.get(timeout=5))))
        q.task_done()


def test_ipc():
    q = CTX.JoinableQueue()
    reader, writer = CTX.Pipe(False)
    try:
        with reader, writer:
            q.put(8)
            run_child(send, q, writer)
            writer.close()
            check(reader.poll(5), True)
            pid, result = reader.recv()
            check(pid != os.getpid(), True)
            check(result, 64)
            q.join()
    finally:
        q.close()
        q.join_thread()


def update(values, ready, counter, array):
    values['child'] = os.getpid()
    with counter.get_lock():
        counter.value += 1
    array[1] = 9
    ready.set()


def test_manager():
    with CTX.Manager() as manager:
        values = manager.dict()
        ready = CTX.Event()
        counter = CTX.Value('i', 1)
        array = CTX.Array('i', [1, 2])
        run_child(update, values, ready, counter, array)
        check(ready.wait(2), True)
        check(values['child'] != os.getpid(), True)
        check((counter.value, array[:]), (2, [1, 9]))


def increment(name):
    block = shared_memory.SharedMemory(name=name)
    try:
        block.buf[0] += 1
    finally:
        block.close()


def test_shared():
    block = shared_memory.SharedMemory(create=True, size=1)
    try:
        block.buf[0] = 41
        run_child(increment, block.name)
        check(block.buf[0], 42)
    finally:
        block.close()
        block.unlink()


MODES = {'tkinter': test_tk, 'threading': test_threads, 'threadpool': test_threadpool,
         'asyncio': lambda: asyncio.run(pipeline()), 'process': lambda: run_child(sys.exit, 7, expected=7),
         'queue_pipe': test_ipc, 'manager': test_manager, 'shared_memory': test_shared,
         'processpool_executor': test_executor, 'pool': test_pool}
METHODS = ('spawn', 'fork', 'forkserver')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=[*MODES, *METHODS, 'all'], default='all')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    report = {}
    for mode in [*MODES, *METHODS] if args.mode == 'all' else [args.mode]:
        try:
            if mode in METHODS:
                if mode not in mp.get_all_start_methods():
                    report[mode] = 'skip'
                    continue
                test_method(mode)
            else:
                MODES[mode]()
            report[mode] = 'pass'
        except Exception:
            report[mode] = traceback.format_exc()
        finally:
            print(mode, report.get(mode), flush=True)
            if args.report:
                args.report.write_text(json.dumps(report, indent=2), encoding='utf-8')
    return int(any(v not in ('pass', 'skip') for v in report.values()))


if __name__ == '__main__':
    mp.freeze_support()
    sys.exit(main())
