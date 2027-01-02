"""Tests for --include-module dependency collection."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PACKER = ROOT / 'build' / 'x64' / 'bin' / 'packgo_pack.exe'
LAUNCHER = PACKER.parent / 'PackGo.exe'

with patch.object(sys, 'path', [str(ROOT / 'packer')] + sys.path):
    import packgo_pack as packer


def write_dist(site_dir, name, version, files):
    package = site_dir / name
    package.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        path = package / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    info = site_dir / ('%s-%s.dist-info' % (name, version))
    info.mkdir()
    (info / 'METADATA').write_text(
        'Metadata-Version: 2.1\nName: %s\nVersion: %s\n' % (name, version),
        encoding='utf-8')
    (info / 'top_level.txt').write_text(name + '\n', encoding='utf-8')
    record = ['%s/%s,,' % (name, rel) for rel in sorted(files)]
    record.append('%s/METADATA,,' % info.name)
    (info / 'RECORD').write_text('\n'.join(record) + '\n', encoding='utf-8')


class IncludeModuleNameTests(unittest.TestCase):
    def test_repeat_comma_and_dedupe(self):
        self.assertEqual(
            packer.parse_include_modules(
                ['pkg.sub', 'pkg.a, pkg.sub', ' os.path ']),
            ['pkg.sub', 'pkg.a', 'os.path'])

    def test_rejects_invalid_import_names(self):
        for value in ('', 'pkg..sub', '.pkg', 'pkg.', 'my-pkg', 'pkg/sub'):
            with self.assertRaises(ValueError):
                packer.parse_include_modules([value])


class IncludeModuleCollectTests(unittest.TestCase):
    def collect(self, root, source, include_modules, dry_run=True,
                site_dir=None):
        script = root / 'main.py'
        script.write_text(source, encoding='utf-8')
        env = packer.Environment(
            str(script), [str(site_dir)] if site_dir else [], 'launcher')
        errors = []
        output = root / 'out'
        payload = None if dry_run else packer.DirPayload(str(output))
        with patch.object(packer, 'log'):
            warnings = packer.collect(
                env, payload, str(script), errors, dry_run=dry_run,
                include_modules=include_modules)
        return errors, warnings, env, output

    def files_in(self, root):
        return sorted(str(path.relative_to(root)).replace('\\', '/')
                      for path in root.rglob('*') if path.is_file())

    def test_missing_module_is_strict_error(self):
        with tempfile.TemporaryDirectory() as folder:
            errors, warnings, _env, _out = self.collect(
                Path(folder), 'pass\n', ['missing_hidden_module_xyz'])
        self.assertEqual(errors, ['dependency not installed: missing_hidden_module_xyz'])
        self.assertEqual(warnings, [])

    def test_tkinter_submodule_sets_needs_tk(self):
        with tempfile.TemporaryDirectory() as folder:
            errors, warnings, env, _out = self.collect(
                Path(folder), 'pass\n', ['tkinter.ttk'])
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        self.assertTrue(env.needs_tk)

    def test_business_submodule_copies_parent_and_dependencies(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            package = root / 'pkg'
            package.mkdir()
            (package / '__init__.py').write_text(
                'from . import init_dep\nINIT = 1\n', encoding='utf-8')
            (package / 'sub.py').write_text(
                'from .other import VALUE\n', encoding='utf-8')
            (package / 'other.py').write_text(
                'import helper\nVALUE = helper.VALUE\n', encoding='utf-8')
            (package / 'init_dep.py').write_text('X = 1\n', encoding='utf-8')
            (root / 'helper.py').write_text('VALUE = 2\n', encoding='utf-8')
            errors, warnings, _env, output = self.collect(
                root, 'pass\n', ['pkg.sub'], dry_run=False)
            self.assertEqual(errors, [])
            self.assertEqual(warnings, [])
            self.assertEqual(self.files_in(output), [
                'helper.py', 'pkg/__init__.py', 'pkg/init_dep.py',
                'pkg/other.py', 'pkg/sub.py'])

    def test_site_submodule_pulls_owning_dist(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            site_dir = root / 'site'
            site_dir.mkdir()
            write_dist(site_dir, 'demo', '1.0', {
                '__init__.py': 'INIT = 1\n',
                'sub.py': 'from .extra import VALUE\n',
                'extra.py': 'VALUE = 42\n',
            })
            errors, warnings, env, output = self.collect(
                root, 'pass\n', ['demo.sub'], dry_run=True,
                site_dir=site_dir)
            self.assertEqual(errors, [])
            self.assertEqual(warnings, [])
            self.assertIn(
                (str(site_dir), packer.norm_dist('demo')), env.planned_dists)
            errors, warnings, env, output = self.collect(
                root, 'pass\n', ['demo.sub'], dry_run=False,
                site_dir=site_dir)
            self.assertEqual(errors, [])
            self.assertEqual(warnings, [])
            self.assertIn('demo', env.by_name)
            self.assertEqual(self.files_in(output), [
                'site-packages/demo-1.0.dist-info/METADATA',
                'site-packages/demo/__init__.py',
                'site-packages/demo/extra.py',
                'site-packages/demo/sub.py'])

    def test_runtime_discovery_includes_explicit_module(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            script = root / 'main.py'
            script.write_text('pass\n', encoding='utf-8')
            env = packer.Environment(str(script), [], 'launcher')
            if not (Path(env.dll_dir) / '_sqlite3.pyd').is_file():
                self.skipTest('_sqlite3 extension unavailable')
            roots, errors = packer.discover_runtime_roots(
                env, str(script), include_modules=['sqlite3'])
            self.assertEqual(errors, [])
            self.assertIn('_sqlite3.pyd',
                          {Path(path).name.lower() for path in roots})


@unittest.skipUnless(sys.platform == 'win32' and PACKER.is_file() and
                     LAUNCHER.is_file(), 'PackGo x64 build not available')
class IncludeModulePackTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(('PACKGO_', 'PYTHON'))}
        self.env.update(TMP=str(self.root), TEMP=str(self.root),
                        PYTHONNOUSERSITE='1')

    def pack(self, script, output, *options):
        command = [
            str(PACKER), *options, '--python', sys.executable,
            '--out', str(self.root / output), '--name', 'Probe',
            str(script)]
        result = subprocess.run(command, cwd=self.root, env=self.env,
                                capture_output=True, timeout=180)
        return result, (result.stdout + result.stderr).decode(
            'utf-8', 'replace')

    def test_help_lists_include_module(self):
        result = subprocess.run([str(PACKER), '--help'], capture_output=True,
                                timeout=30)
        self.assertEqual(result.returncode, 0)
        self.assertIn('--include-module',
                      result.stdout.decode('utf-8', 'replace'))

    def test_pack_business_submodule_and_run(self):
        script = self.root / 'app.py'
        script.write_text(
            'import importlib\n'
            'name = "pk" + "g"\n'
            'pkg = importlib.import_module(name)\n'
            'sub = importlib.import_module(name + "." + "sub")\n'
            'print(pkg.INIT, sub.VALUE, flush=True)\n',
            encoding='utf-8')
        package = self.root / 'pkg'
        package.mkdir()
        (package / '__init__.py').write_text(
            'from . import init_dep\nINIT = "init"\n', encoding='utf-8')
        (package / 'sub.py').write_text(
            'from .other import VALUE\n', encoding='utf-8')
        (package / 'other.py').write_text('VALUE = "ok"\n', encoding='utf-8')
        (package / 'init_dep.py').write_text('X = 1\n', encoding='utf-8')
        result, log = self.pack(
            script, 'inc', '--include-module', 'pkg.sub')
        self.assertEqual(result.returncode, 0, log)
        run = subprocess.run(
            [str(self.root / 'inc' / 'Probe.exe')], cwd=self.root,
            env=self.env, capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn(b'init ok', run.stdout)

    def test_include_module_with_runtime_dlls(self):
        try:
            import sqlite3  # noqa: F401
        except ImportError:
            self.skipTest('sqlite3 unavailable')
        script = self.root / 'app.py'
        script.write_text(
            'import importlib\n'
            'name = "sql" + "ite3"\n'
            'module = importlib.import_module(name)\n'
            'print("SQLITE", hasattr(module, "connect"), flush=True)\n',
            encoding='utf-8')
        result, log = self.pack(
            script, 'runtime', '--include-module', 'sqlite3',
            '--runtime-dlls')
        self.assertEqual(result.returncode, 0, log)
        run = subprocess.run(
            [str(self.root / 'runtime' / 'Probe.exe')], cwd=self.root,
            env=self.env, capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn(b'SQLITE True', run.stdout)


if __name__ == '__main__':
    unittest.main()
