"""Tests for resolving runtime files when packaging from a venv or uv environment."""

import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PACKER = ROOT / 'build' / 'x64' / 'bin' / 'packgo_pack.exe'
UV = shutil.which('uv')

with patch.object(sys, 'path', [str(ROOT / 'packer')] + sys.path):
    import packgo_pack as packer


def write_package(site_dir):
    package = site_dir / 'venv_only_pkg'
    package.mkdir(parents=True, exist_ok=True)
    (package / '__init__.py').write_text('VALUE = "from-venv"\n', encoding='utf-8')
    info = site_dir / 'venv_only_pkg-1.0.dist-info'
    info.mkdir(parents=True, exist_ok=True)
    (info / 'METADATA').write_text(
        'Metadata-Version: 2.1\nName: venv-only-pkg\nVersion: 1.0\n', encoding='utf-8')
    (info / 'top_level.txt').write_text('venv_only_pkg\n', encoding='utf-8')
    (info / 'RECORD').write_text(
        'venv_only_pkg/__init__.py,,\n'
        'venv_only_pkg-1.0.dist-info/METADATA,,\n'
        'venv_only_pkg-1.0.dist-info/top_level.txt,,\n'
        'venv_only_pkg-1.0.dist-info/RECORD,,\n', encoding='utf-8')


class VenvEnvironmentTests(unittest.TestCase):
    def test_runtime_and_stdlib_come_from_base_prefix(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = root / 'base'
            venv = root / 'venv'
            lib = base / 'Lib'
            (lib / 'json').mkdir(parents=True)
            (lib / 'json' / '__init__.py').write_text('value = 1\n', encoding='utf-8')
            (base / 'DLLs').mkdir()
            (venv / 'Scripts').mkdir(parents=True)
            (venv / 'Lib' / 'site-packages').mkdir(parents=True)
            tag = '%d%d' % sys.version_info[:2]
            (base / 'python.exe').write_bytes(b'')
            (base / 'python3.dll').write_bytes(b'')
            (base / ('python%s.dll' % tag)).write_bytes(b'')
            (base / 'DLLs' / '_ctypes.pyd').write_bytes(b'')
            script = root / 'main.py'
            script.write_text('import json\n', encoding='utf-8')
            with patch.object(packer.sys, 'prefix', str(venv)), \
                    patch.object(packer.sys, 'base_prefix', str(base)), \
                    patch.object(packer.sysconfig, 'get_paths',
                                 return_value={'stdlib': str(lib)}):
                env = packer.Environment(
                    str(script), [str(venv / 'Lib' / 'site-packages')], '')
                self.assertEqual(env.runtime_prefix, str(base))
                self.assertEqual(env.prefix, str(venv))
                self.assertEqual(env.dll_dir, str(base / 'DLLs'))
                self.assertEqual(env.scripts_dir, str(venv / 'Scripts'))
                packed = packer._build_stdlib_zip_data(env)
                self.assertIsNotNone(packed)
                with zipfile.ZipFile(io.BytesIO(packed[1])) as bundle:
                    self.assertIn('json/__init__.py', bundle.namelist())
                plan, errors = packer.build_runtime_plan(env, [])
                self.assertEqual(errors, [])
                self.assertIn(str(base / 'python.exe'), plan['files'])
                self.assertNotIn(str(venv / 'Scripts' / 'python.exe'), plan['files'])


@unittest.skipUnless(sys.platform == 'win32' and PACKER.is_file() and
                     (PACKER.parent / 'PackGo.exe').is_file(),
                     'PackGo x64 build not available')
class VenvIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.root = Path(cls.folder.name)
        cls.venv = cls.root / 'venv dir'
        try:
            created = subprocess.run(
                [sys.executable, '-m', 'venv', '--without-pip', str(cls.venv)],
                capture_output=True, timeout=120)
        except OSError as exc:
            cls.folder.cleanup()
            raise unittest.SkipTest('cannot create virtual environment: %s' % exc)
        if created.returncode != 0:
            cls.folder.cleanup()
            raise unittest.SkipTest(
                'cannot create virtual environment: %s' %
                (created.stdout + created.stderr).decode('utf-8', 'replace'))
        write_package(cls.venv / 'Lib' / 'site-packages')
        cls.script = cls.root / 'main.py'
        cls.script.write_text(
            'from venv_only_pkg import VALUE\n'
            'print("VENV_PKG", VALUE)\n', encoding='utf-8')

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def setUp(self):
        self.temp = self.root / ('tmp-' + self._testMethodName)
        self.temp.mkdir(exist_ok=True)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(('PACKGO_', 'PYTHON'))}
        self.env.update(TMP=str(self.temp), TEMP=str(self.temp), PYTHONNOUSERSITE='1')

    def pack(self, tag, *options, env_extra=None):
        out = self.root / ('out-' + tag)
        run_env = dict(self.env)
        if env_extra:
            run_env.update(env_extra)
        cmd = [str(PACKER), str(self.script), '--out', str(out), '--name', 'Probe',
               *options]
        result = subprocess.run(cmd, cwd=self.script.parent, env=run_env,
                                capture_output=True, timeout=180)
        self.assertEqual(result.returncode, 0,
                         (result.stdout + result.stderr).decode('utf-8', 'replace'))
        return out

    def assert_packaged(self, out):
        core = out / 'core'
        runtime = core / '.runtime'
        tag = '%d%d' % sys.version_info[:2]
        for name in ('python.exe', 'python3.dll', 'python%s.dll' % tag):
            self.assertTrue((runtime / name).is_file(), name)
        archive = runtime / ('python%s.zip' % tag)
        self.assertTrue(archive.is_file())
        self.assertGreater(archive.stat().st_size, 100000)
        with zipfile.ZipFile(archive) as bundle:
            names = set(bundle.namelist())
        self.assertIn('os.py', names)
        self.assertIn('encodings/__init__.py', names)
        self.assertTrue((core / 'site-packages' / 'venv_only_pkg' / '__init__.py').is_file())
        run = subprocess.run([str(out / 'Probe.exe')], cwd=self.script.parent,
                             env=self.env, capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('VENV_PKG from-venv', run.stdout.decode('utf-8', 'replace'))

    def test_help_mentions_venv_support(self):
        result = subprocess.run([str(PACKER), '--help'], capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0)
        self.assertIn('venv/uv', (result.stdout + result.stderr).decode('utf-8', 'replace'))

    def test_packer_isolated_from_working_directory(self):
        shadow = self.temp / 'shadow'
        shadow.mkdir()
        (shadow / 'ast.py').write_text(
            'raise RuntimeError("shadowed ast")\n', encoding='utf-8')
        out = self.temp / 'out-shadow'
        result = subprocess.run(
            [str(PACKER), str(self.script), '--out', str(out), '--name', 'Probe',
             '--python', str(self.venv)],
            cwd=str(shadow), env=self.env, capture_output=True, timeout=180)
        self.assertEqual(result.returncode, 0,
                         (result.stdout + result.stderr).decode('utf-8', 'replace'))
        self.assertTrue((out / 'core' / 'main.py').is_file())

    def test_tkinter_import_variants_rejected_for_negative_runtime(self):
        cases = {
            'entry_ttk': ('import tkinter.ttk\n', None),
            'business_ttk': ('from helper import run\n',
                             'def run():\n    import tkinter.ttk\n'),
        }
        for name, (source, helper) in cases.items():
            folder = self.temp / name
            folder.mkdir()
            script = folder / 'main.py'
            script.write_text(source, encoding='utf-8')
            if helper is not None:
                (folder / 'helper.py').write_text(helper, encoding='utf-8')
            out = self.temp / ('out-' + name)
            result = subprocess.run(
                [str(PACKER), str(script), '--out', str(out), '--name', 'Probe',
                 '--runtime-dlls=-tkinter', '--python', str(self.venv)],
                cwd=str(folder), env=self.env, capture_output=True, timeout=180)
            self.assertEqual(result.returncode, 2, name)
            output = (result.stdout + result.stderr).decode('utf-8', 'replace')
            self.assertIn('cannot exclude explicitly requested tkinter', output)

    def test_tkinter_ttk_copies_tcl_data(self):
        if not (Path(sys.base_prefix) / 'tcl').is_dir():
            self.skipTest('base interpreter has no tcl directory')
        folder = self.temp / 'tk-ttk'
        folder.mkdir()
        script = folder / 'main.py'
        script.write_text('import tkinter.ttk\n', encoding='utf-8')
        out = self.temp / 'out-tk-ttk'
        result = subprocess.run(
            [str(PACKER), str(script), '--out', str(out), '--name', 'Probe',
             '--python', str(self.venv)],
            cwd=str(folder), env=self.env, capture_output=True, timeout=180)
        self.assertEqual(result.returncode, 0,
                         (result.stdout + result.stderr).decode('utf-8', 'replace'))
        self.assertTrue((out / 'core' / '.runtime' / 'tcl').is_dir())

    def test_venv_directory_with_runtime_trimming(self):
        out = self.pack('trim', '--python', str(self.venv),
                        '--runtime-dlls=-tkinter')
        self.assert_packaged(out)

    def test_venv_interpreter_path_copies_full_runtime(self):
        out = self.pack('exe', '--python', str(self.venv / 'Scripts' / 'python.exe'))
        self.assert_packaged(out)
        dlls = out / 'core' / '.runtime' / 'DLLs'
        self.assertTrue(any(path.suffix.lower() == '.pyd' for path in dlls.iterdir()))

    def test_packgo_python_env_accepts_venv_directory(self):
        out = self.pack('env', env_extra={'PACKGO_PYTHON': str(self.venv)})
        self.assert_packaged(out)

    @unittest.skipUnless(UV, 'uv not installed')
    def test_uv_created_venv_directory(self):
        uv_venv = self.root / 'uv-venv dir'
        created = subprocess.run(
            [UV, 'venv', '--python', sys.executable, str(uv_venv)],
            cwd=self.root, env=self.env, capture_output=True, timeout=120)
        self.assertEqual(created.returncode, 0,
                         (created.stdout + created.stderr).decode('utf-8', 'replace'))
        write_package(uv_venv / 'Lib' / 'site-packages')
        out = self.pack('uv', '--python', str(uv_venv),
                        '--runtime-dlls=-tkinter')
        self.assert_packaged(out)


if __name__ == '__main__':
    unittest.main()