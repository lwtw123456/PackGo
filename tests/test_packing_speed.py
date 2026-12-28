"""Correctness constraints for per-build snapshots and parallel native copies."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'packer')] + sys.path):
    import packgo_pack as pack


class PackingTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.script = self.root / 'main.py'
        self.script.write_text('import ssl\n', encoding='utf-8')

    def environment(self):
        return pack.Environment(str(self.script), [], '')

    def test_copy_many_unicode_and_overwrites(self):
        other = self.root / '另一份文件.bin'
        other.write_bytes(b'new data')
        outputs = [str(self.root / '目录 space' / ('file%d' % i)) for i in range(270)]
        pairs = [(str(self.script), out) for out in outputs]
        pairs.insert(2, (str(other), outputs[0]))
        pairs.append((str(other), outputs[1]))
        pack.copy_batch(pairs)
        self.script.write_bytes(b'changed')
        for i, path in enumerate(outputs):
            self.assertEqual(Path(path).read_bytes(), b'new data' if i < 2 else b'import ssl\n'.replace(b'\n', os.linesep.encode()))

    def test_worker_errors_are_propagated(self):
        with self.assertRaises(FileNotFoundError):
            pack.copy_batch([(str(self.root / 'missing'), str(self.root / 'output'))])

    def test_cache_scope_and_probe_priority(self):
        folder = self.root / 'demo'
        folder.mkdir()
        (folder / '__init__.py').touch()
        tagged = folder / 'speed.cp310-win_amd64.pyd'
        tagged.touch()
        env = self.environment()
        self.assertEqual(env.resolve('demo.speed')[1], str(tagged))
        self.assertEqual(env.resolve('demo.missing')[0], 'missing')
        (folder / 'missing.py').touch()
        with patch.object(os, 'scandir', side_effect=AssertionError('repeated directory scan')):
            self.assertEqual(env.resolve('demo.missing')[0], 'missing')
            self.assertIsNone(env.probe(str(self.root), ['demo', 'other']))
        self.assertEqual(self.environment().resolve('demo.missing')[0], 'business')

    def test_top_level_and_recursive_scan_are_distinct(self):
        self.script.write_text('import sys\ndef run():\n    import asyncio\n', encoding='utf-8')
        env = self.environment()
        args = (env, str(self.script), 'main', False)
        self.assertEqual(pack.scan_imports(*args, top_level_only=True), {'sys'})
        self.assertEqual(pack.scan_imports(*args), {'sys', 'asyncio'})
        with patch.object(pack.ast, 'parse', side_effect=AssertionError('duplicate parse')):
            self.assertEqual(pack.scan_imports(*args), {'sys', 'asyncio'})

    def test_explicit_tk_exclusion_is_opt_in(self):
        self.script.write_text('from helper import run\n', encoding='utf-8')
        (self.root / 'helper.py').write_text('def gui():\n    import _tkinter\n', encoding='utf-8')
        env = self.environment()
        env.dll_dir = str(self.root / 'DLLs')
        Path(env.dll_dir).mkdir()
        tk = Path(env.dll_dir) / '_tkinter.pyd'
        tk.touch()
        with patch.object(pack, 'probe_extension_modules', return_value=set()):
            roots, errors = pack.discover_runtime_roots(env, str(self.script))
            self.assertIn(str(tk), roots)
            roots, errors = pack.discover_runtime_roots(env, str(self.script), '-tkinter')
            self.assertNotIn(str(tk), roots)
            self.assertFalse(errors)
            _, errors = pack.discover_runtime_roots(env, str(self.script), '-tkinter,tkinter')
            self.assertTrue(errors)


if __name__ == '__main__':
    unittest.main()
