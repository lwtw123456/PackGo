"""Tests for .pyd dependency analysis and source preference."""

import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PACKER = ROOT / 'build' / 'x64' / 'bin' / 'packgo_pack.exe'

with patch.object(sys, 'path', [str(ROOT / 'packer')] + sys.path):
    import packgo_pack as packer


class PydScanTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.script = self.root / 'main.py'
        self.script.write_text('pass\n', encoding='utf-8')

    def environment(self, analyse_pyd=False, helper=None):
        return packer.Environment(
            str(self.script), [], 'launcher', helper=helper,
            analyse_pyd=analyse_pyd)

    def files_in(self, root):
        return sorted(str(path.relative_to(root)).replace('\\', '/')
                      for path in root.rglob('*') if path.is_file())

    def test_probe_prefers_pyd_over_py_and_package_init_pyd(self):
        pkg = self.root / 'pkg'
        pkg.mkdir()
        (pkg / '__init__.py').write_text('', encoding='utf-8')
        (pkg / 'mod.py').write_text('X = 1\n', encoding='utf-8')
        tagged = pkg / 'mod.cp310-win_amd64.pyd'
        tagged.write_bytes(b'placeholder')
        pkg2 = self.root / 'pkg2'
        pkg2.mkdir()
        (pkg2 / '__init__.py').write_text('', encoding='utf-8')
        init_pyd = pkg2 / '__init__.pyd'
        init_pyd.write_bytes(b'placeholder')
        env = self.environment()
        self.assertEqual(env.resolve('pkg.mod')[1], str(tagged))
        self.assertEqual(env.resolve('pkg2')[1], str(init_pyd))

    def test_sibling_py_is_used_before_pyi(self):
        pyd = self.root / 'mod.cp310-win_amd64.pyd'
        pyd.write_bytes(b'placeholder')
        (self.root / 'mod.py').write_text(
            'import from_py\n', encoding='utf-8')
        (self.root / 'mod.pyi').write_text(
            'import from_pyi\n', encoding='utf-8')
        env = self.environment(analyse_pyd=True)
        names, optional = packer.scan_import_details(
            env, str(pyd), 'mod', False)
        self.assertEqual(names, {'from_py'})
        self.assertEqual(optional, set())

    def test_pyi_is_used_when_py_is_absent(self):
        pyd = self.root / 'mod.cp310-win_amd64.pyd'
        pyd.write_bytes(b'placeholder')
        (self.root / 'mod.pyi').write_text(
            'from PIL import Image, ImageDraw\n'
            'import plain_dep\n'
            'try:\n'
            '    import maybe_missing\n'
            'except ImportError:\n'
            '    pass\n'
            'try:\n'
            '    import required_dep\n'
            'except ImportError:\n'
            '    raise\n',
            encoding='utf-8')
        env = self.environment(analyse_pyd=True)
        names, optional = packer.scan_import_details(
            env, str(pyd), 'mod', False)
        self.assertEqual(names, {
            'PIL', 'PIL.Image', 'PIL.ImageDraw', 'plain_dep',
            'maybe_missing', 'required_dep'})
        self.assertEqual(optional, {'maybe_missing'})

    def test_pyi_relative_import_uses_package_context(self):
        pkg = self.root / 'pkg'
        pkg.mkdir()
        (pkg / '__init__.py').write_text('', encoding='utf-8')
        pyd = pkg / 'sub.cp310-win_amd64.pyd'
        pyd.write_bytes(b'placeholder')
        (pkg / 'sub.pyi').write_text(
            'from .helper import VALUE\nfrom . import other\n',
            encoding='utf-8')
        env = self.environment()
        names = packer.scan_imports(env, str(pyd), 'pkg.sub', False)
        self.assertIn('pkg.helper', names)
        self.assertIn('pkg.other', names)

    def test_direct_pyd_analysis_requires_flag(self):
        pyd = self.root / 'mod.cp310-win_amd64.pyd'
        pyd.write_bytes(b'placeholder')
        env = self.environment(analyse_pyd=False)
        with patch.object(packer.subprocess, 'run',
                          side_effect=AssertionError('helper invoked')):
            self.assertEqual(
                packer.scan_import_details(env, str(pyd), 'mod', False),
                (set(), set()))

    def test_native_analysis_filters_internal_and_resolves_relative(self):
        pyd = self.root / 'mod.cp310-win_amd64.pyd'
        pyd.write_bytes(b'placeholder')
        fake_helper = self.root / 'helper.exe'
        fake_helper.write_bytes(b'MZ')
        payload = {
            'ok': True,
            'analysis': {
                'module': 'pkg',
                'modules': ['pkg', 'pkg.helper'],
                'dependencies': [
                    {'name': 'requests', 'optional': False,
                     'relative': False, 'level': 0},
                    {'name': 'pkg.helper', 'optional': False,
                     'relative': True, 'level': 1},
                    {'name': '.other', 'optional': True,
                     'relative': True, 'level': 1},
                    {'name': 'os', 'optional': False,
                     'relative': False, 'level': 0},
                ],
            },
        }
        completed = types.SimpleNamespace(
            returncode=0,
            stdout=json.dumps(payload).encode('utf-8'),
            stderr=b'')
        env = self.environment(analyse_pyd=True, helper=str(fake_helper))
        with patch.object(packer.subprocess, 'run',
                          return_value=completed) as run:
            names, optional = packer.scan_import_details(
                env, str(pyd), 'pkg', True)
        self.assertEqual(names, {'requests', 'pkg.other', 'os'})
        self.assertEqual(optional, {'pkg.other'})
        command = run.call_args[0][0]
        self.assertEqual(command[0], str(fake_helper))
        self.assertEqual(command[1], '--pyd-deps')
        self.assertEqual(command[2], str(pyd.resolve()))
        self.assertIsInstance(run.call_args[1]['input'], bytes)

    def test_native_failure_keeps_pyd_without_dependencies(self):
        pyd = self.root / 'mod.cp310-win_amd64.pyd'
        pyd.write_bytes(b'placeholder')
        fake_helper = self.root / 'helper.exe'
        fake_helper.write_bytes(b'MZ')
        completed = types.SimpleNamespace(
            returncode=0,
            stdout=json.dumps({'ok': False, 'error': 'not Nuitka'}).encode('utf-8'),
            stderr=b'')
        env = self.environment(analyse_pyd=True, helper=str(fake_helper))
        with patch.object(packer, 'log'), \
                patch.object(packer.subprocess, 'run', return_value=completed):
            self.assertEqual(
                packer.scan_import_details(env, str(pyd), 'mod', False),
                (set(), set()))

    def test_broken_pyi_does_not_fall_back_when_analyse_flag_is_set(self):
        pyd = self.root / 'mod.cp310-win_amd64.pyd'
        pyd.write_bytes(b'placeholder')
        (self.root / 'mod.pyi').write_text('def broken(:\n', encoding='utf-8')
        fake_helper = self.root / 'helper.exe'
        fake_helper.write_bytes(b'MZ')
        env = self.environment(analyse_pyd=True, helper=str(fake_helper))
        with patch.object(packer, 'log'), \
                patch.object(packer.subprocess, 'run',
                             side_effect=AssertionError('helper invoked')):
            self.assertEqual(
                packer.scan_import_details(env, str(pyd), 'mod', False),
                (set(), set()))

    def test_dist_top_level_pyd_imports_are_scanned(self):
        dist_root = self.root / 'site'
        dist_root.mkdir()
        pyd = dist_root / 'top.cp310-win_amd64.pyd'
        pyd.write_bytes(b'placeholder')
        (dist_root / 'top.py').write_text('import dist_dep\n', encoding='utf-8')
        (dist_root / 'top.pyi').write_text('import other_dep\n', encoding='utf-8')
        dist = types.SimpleNamespace(site_root=str(dist_root), top_level={'top'})
        env = self.environment()
        self.assertEqual(packer.scan_dist_imports(env, dist), {'dist_dep'})

    def test_collect_copies_pyd_and_scans_sibling_py(self):
        main = self.root / 'main.py'
        main.write_text('import mod\n', encoding='utf-8')
        pyd = self.root / 'mod.cp310-win_amd64.pyd'
        pyd.write_bytes(b'placeholder')
        (self.root / 'mod.py').write_text('import helper\n', encoding='utf-8')
        (self.root / 'helper.py').write_text('VALUE = 1\n', encoding='utf-8')
        env = packer.Environment(str(main), [], 'launcher')
        errors = []
        output = self.root / 'out'
        with patch.object(packer, 'log'):
            warnings = packer.collect(
                env, packer.DirPayload(str(output)), str(main), errors,
                dry_run=False)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        files = self.files_in(output)
        self.assertIn('mod.cp310-win_amd64.pyd', files)
        self.assertIn('helper.py', files)
        self.assertNotIn('mod.py', files)


@unittest.skipUnless(sys.platform == 'win32' and PACKER.is_file(),
                     'PackGo x64 build not available')
class PydHelpTests(unittest.TestCase):
    def test_help_lists_analyse_pyd(self):
        import subprocess
        result = subprocess.run([str(PACKER), '--help'], capture_output=True,
                                timeout=30)
        self.assertEqual(result.returncode, 0)
        self.assertIn('--analyse-pyd',
                      result.stdout.decode('utf-8', 'replace'))


if __name__ == '__main__':
    unittest.main()
