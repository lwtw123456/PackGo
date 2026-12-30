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

    def test_tcl_runtime_trims_unused_files(self):
        runtime = self.root / 'runtime'
        (runtime / 'DLLs').mkdir(parents=True)
        (runtime / 'Lib').mkdir()
        tcl_files = [
            'tcl8.6/init.tcl',
            'tcl8.6/clock.tcl',
            'tcl8.6/encoding/cp936.enc',
            'tcl8/8.5/msgcat-1.6.1.tm',
            'tk8.6/tk.tcl',
            'tk8.6/ttk/ttk.tcl',
            'tk9.0/pkgIndex.tcl',
            'libtcl9.0.4.zip',
            'libtk9.0.4.zip',
            'tix8.4.3/tix.tcl',
            'tcl8.6/tzdata/PRC',
            'tcl8.6/msgs/zh_cn.msg',
            'tcl8.6/http1.0/http.tcl',
            'tcl8.6/opt0.4/optparse.tcl',
            'tk8.6/demos/hello',
            'tk8.6/images/logo.gif',
            'tk9.0/demos/hello',
            'nmake/tcl.nmake',
            'dde1.4/pkgIndex.tcl',
            'reg1.3/pkgIndex.tcl',
            'registry1.3/pkgIndex.tcl',
            'tcl86t.lib',
            'tclConfig.sh',
        ]
        for rel in tcl_files:
            path = runtime / 'tcl' / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'x')
        env = type('Env', (), {
            'runtime_prefix': str(runtime),
            'version_tag': '313',
            'stdlib': str(runtime / 'Lib'),
        })()
        output = self.root / 'output'
        pack.copy_runtime(env, pack.DirPayload(str(output)), True)
        tcl_out = output / '.runtime' / 'tcl'
        for rel in tcl_files[:9]:
            self.assertTrue((tcl_out / rel).is_file(), rel)
        for rel in tcl_files[9:]:
            self.assertFalse((tcl_out / rel).exists(), rel)

    def test_explicit_tk_exclusion_is_opt_in(self):
        self.script.write_text('from helper import run\n', encoding='utf-8')
        (self.root / 'helper.py').write_text('def gui():\n    import _tkinter\n', encoding='utf-8')
        env = self.environment()
        env.dll_dir = str(self.root / 'DLLs')
        Path(env.dll_dir).mkdir()
        tk = Path(env.dll_dir) / '_tkinter.pyd'
        tk.touch()
        roots, errors = pack.discover_runtime_roots(env, str(self.script))
        self.assertIn(str(tk), roots)
        roots, errors = pack.discover_runtime_roots(env, str(self.script), '-tkinter')
        self.assertNotIn(str(tk), roots)
        self.assertFalse(errors)
        _, errors = pack.discover_runtime_roots(env, str(self.script), '-tkinter,tkinter')
        self.assertTrue(errors)


if __name__ == '__main__':
    unittest.main()
