"""PackGo stdlib checks. Run with python tests/test_matrix.py -v."""

import asyncio
import multiprocessing as mp
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'bootstrap')] + sys.path):
    import packgo_entry as entry


def child(sender, value):
    with sender:
        sender.send((os.getpid(), mp.get_start_method(), value * 2))


class RuntimeTests(unittest.TestCase):
    def check_process(self, method):
        if method not in mp.get_all_start_methods():
            self.skipTest('start method unavailable: ' + method)
        ctx = mp.get_context(method)
        reader, writer = ctx.Pipe(duplex=False)
        with reader, writer:
            proc = ctx.Process(target=child, args=(writer, 21))
            proc.start()
            writer.close()
            try:
                proc.join(15)
                self.assertFalse(proc.is_alive(), 'child timed out')
                self.assertEqual(proc.exitcode, 0)
                self.assertTrue(reader.poll(2), 'no child response')
                self.assertNotEqual(proc.pid, os.getpid())
                self.assertEqual(reader.recv(), (proc.pid, method, 42))
            finally:
                if proc.is_alive():
                    proc.kill()
                    proc.join(5)
                proc.close()

    def test_multiprocessing_spawn(self):
        self.check_process('spawn')

    def test_multiprocessing_fork(self):
        self.check_process('fork')

    def test_multiprocessing_forkserver(self):
        self.check_process('forkserver')

    def test_threading(self):
        ready = threading.Event()
        values = []

        def worker():
            if ready.wait(5):
                values.append(threading.get_ident())

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        ready.set()
        thread.join(6)
        self.assertFalse(thread.is_alive())
        self.assertEqual(values, [thread.ident])
        self.assertNotEqual(thread.ident, threading.get_ident())

    def test_asyncio_coroutines(self):
        async def square(n):
            await asyncio.sleep(0)
            return n * n

        async def main():
            tasks = [asyncio.create_task(square(n)) for n in range(3)]
            return await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)

        self.assertEqual(asyncio.run(main()), [0, 1, 4])

    def test_tkinter(self):
        if os.environ.get('PACKGO_SKIP_GUI') == '1':
            self.skipTest('PACKGO_SKIP_GUI=1')
        try:
            import tkinter as tk
        except ImportError as exc:
            self.skipTest(str(exc))
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        try:
            root.withdraw()
            label = tk.Label(root, text='pending')
            root.after(0, lambda: label.configure(text='ready'))
            root.update()
            self.assertEqual(label.cget('text'), 'ready')
        finally:
            root.destroy()


class BootstrapTests(unittest.TestCase):
    marker = '--multiprocessing-fork'

    def setUp(self):
        # Both branches of _run_spawn_child replace process-wide state.
        self.addCleanup(sys.modules.__setitem__, '__main__', sys.modules['__main__'])
        self.addCleanup(setattr, sys, 'argv', sys.argv)

    def dispatch(self, *args):
        sys.argv = ['PackGo', 'main.py', *args]
        return entry._run_spawn_child('main.py')

    def test_spawn_regular_or_incomplete(self):
        original = sys.modules['__main__']
        for args in (('-c', 'raise AssertionError'), (self.marker, 'parent_pid=1')):
            self.assertFalse(self.dispatch(*args))
            self.assertIs(sys.modules['__main__'], original)
            self.assertEqual(sys.argv, ['PackGo', 'main.py', *args])

    def test_spawn_command(self):
        code = 'import sys; observed = (__name__, sys.argv[:])'
        self.assertTrue(self.dispatch('-B', '-c', code, self.marker, 'tail'))
        self.assertEqual(sys.modules['__main__'].observed,
                         ('__main__', ['-c', self.marker, 'tail']))

    def test_spawn_frozen_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'main.py'
            script.write_text('def target():\n    return 42\n', encoding='utf-8')
            sys.argv = ['PackGo', str(script), self.marker,
                        'parent_pid=8', 'pipe_handle=7']
            with patch('multiprocessing.spawn.spawn_main') as spawn_main:
                self.assertTrue(entry._run_spawn_child(str(script)))
                spawn_main.assert_called_once_with(parent_pid=8, pipe_handle=7)
                self.assertEqual(sys.modules['__main__'].target(), 42)
            sys.modules.pop('__mp_main__', None)

    def test_spawn_handles(self):
        with patch('multiprocessing.spawn.spawn_main') as spawn_main:
            self.assertTrue(self.dispatch(self.marker, 'pipe_handle=7', 'parent_pid=8'))
            spawn_main.assert_called_once_with(parent_pid=8, pipe_handle=7)
        self.assertEqual(sys.argv[1:], [self.marker, 'pipe_handle=7', 'parent_pid=8'])

    def test_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, runtime, scripts = (Path(tmp) / name for name in ('data', 'runtime', 'scripts'))
            site = data / 'site-packages'
            folders = [site, site / 'win32', site / 'win32/lib', runtime / 'Lib',
                       runtime / 'DLLs', scripts]
            for folder in folders:
                folder.mkdir(parents=True)
            with patch.object(sys, 'path', ['original']), patch.dict(os.environ, PATH='old'), \
                    patch.object(os, 'add_dll_directory', create=True) as add_dll:
                entry._prepare_paths(str(data), str(runtime), str(scripts))
                entry._prepare_environ(str(runtime), str(scripts))
                self.assertEqual(sys.path, [str(data), 'original'] + list(map(str, folders)))
                self.assertEqual(os.environ['PATH'].split(os.pathsep),
                                 [str(scripts), str(runtime), str(runtime / 'DLLs'), 'old'])
                self.assertEqual([call.args[0] for call in add_dll.call_args_list],
                                 [str(runtime), str(runtime / 'DLLs')])


if __name__ == '__main__':
    unittest.main()
