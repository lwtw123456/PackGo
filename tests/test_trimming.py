"""Fast regressions for dependency detection, independent of installed wheels."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'packer')] + sys.path):
    import packgo_pack as packer


class TrimTests(unittest.TestCase):
    def parse_stub(self, source):
        with tempfile.TemporaryDirectory() as folder:
            stub = Path(folder) / 'QtGui.pyi'
            stub.write_text(source, encoding='utf-8')
            return packer.pyside6_stub_imports(str(stub))

    def test_invalid_class_body_keeps_imports(self):
        header = 'from PySide6 import QtCore\nimport PySide6.QtGui\n'
        malformed = 'class QColorConstants:\n    x = 1\n  y = 2\n'
        self.assertEqual(self.parse_stub(header + malformed), {'QtCore', 'QtGui'})

    def test_bad_import_section_still_falls_back(self):
        self.assertIsNone(self.parse_stub('from PySide6 import (\nclass Broken:\n    pass\n'))

    def test_nicegui_eager_elements(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as folder:
            ui = Path(folder) / 'nicegui/ui.py'
            ui.parent.mkdir()
            ui.write_text('from .elements.aggrid import AgGrid\n'
                          'if TYPE_CHECKING:\n    from .elements.leaflet import Leaflet\n', encoding='utf-8')
            env = SimpleNamespace(script_dir=str(Path(folder) / 'app'),
                                  by_name={'nicegui': SimpleNamespace(site_root=folder)})
            with patch.object(packer, 'log'):
                self.assertEqual(packer.build_nicegui_plan(env)['used'], {'aggrid'})

    def test_nicegui_worker_and_optional_elements(self):
        plan = {'used': {'plotly'}}
        for path in ('_nicegui_worker.py', '_nicegui_worker/__init__.py', 'nicegui/elements/plotly/a.js'):
            self.assertTrue(packer.nicegui_allows(path, plan))
        for path in ('_nicegui_worker_extra.py', 'nicegui/elements/leaflet/a.js'):
            self.assertFalse(packer.nicegui_allows(path, plan))


class RuntimeDiscoveryTests(unittest.TestCase):
    def test_no_unconditional_runtime_probe(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / 'main.py'
            script.write_text('pass\n', encoding='utf-8')
            env = packer.Environment(str(script), [], 'launcher')
            roots, errors = packer.discover_runtime_roots(env, str(script))
            self.assertEqual(errors, [])
            self.assertEqual(roots, set())

    def test_asset_python_imports_trigger_runtime_extensions(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            script = root / 'main.py'
            script.write_text('pass\n', encoding='utf-8')
            payload = root / 'payload'
            payload.mkdir()
            (payload / 'runtime.py').write_text('import asyncio\n', encoding='utf-8')
            env = packer.Environment(str(script), [], 'launcher')
            sources = packer.asset_python_sources(env, ['payload'], str(root / 'out'))
            self.assertEqual([rel for _path, rel in sources], ['payload/runtime.py'])
            roots, errors = packer.discover_runtime_roots(env, str(script), '', sources)
            self.assertEqual(errors, [])
            names = {Path(path).name.lower() for path in roots}
            if (Path(env.dll_dir) / '_asyncio.pyd').is_file():
                self.assertIn('_asyncio.pyd', names)
            for forbidden in ('_sqlite3.pyd', '_ssl.pyd', '_zstd.pyd', '_hashlib.pyd'):
                self.assertNotIn(forbidden, names)

    def test_explicit_runtime_modules_are_included(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / 'main.py'
            script.write_text('pass\n', encoding='utf-8')
            env = packer.Environment(str(script), [], 'launcher')
            if not (Path(env.dll_dir) / '_ssl.pyd').is_file():
                self.skipTest('_ssl extension unavailable')
            roots, errors = packer.discover_runtime_roots(env, str(script), 'ssl')
            self.assertEqual(errors, [])
            self.assertIn('_ssl.pyd', {Path(path).name.lower() for path in roots})

    def test_multiprocessing_includes_ctypes_runtime(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / 'main.py'
            script.write_text('import multiprocessing\n', encoding='utf-8')
            env = packer.Environment(str(script), [], 'launcher')
            if not (Path(env.dll_dir) / '_ctypes.pyd').is_file():
                self.skipTest('_ctypes extension unavailable')
            roots, errors = packer.discover_runtime_roots(env, str(script))
            self.assertEqual(errors, [])
            self.assertIn('_ctypes.pyd', {Path(path).name.lower() for path in roots})
            for forbidden in ('_sqlite3.pyd', '_ssl.pyd', '_zstd.pyd', '_hashlib.pyd'):
                self.assertNotIn(forbidden, {Path(path).name.lower() for path in roots})

    def test_site_imports_follow_planned_dists(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            site_dir = root / 'site'
            package = site_dir / 'demo'
            package.mkdir(parents=True)
            (package / '__init__.py').write_text('from . import helper\n', encoding='utf-8')
            (package / 'helper.py').write_text('import ssl\n', encoding='utf-8')
            info = site_dir / 'demo-1.0.dist-info'
            info.mkdir()
            (info / 'METADATA').write_text('Metadata-Version: 2.1\nName: demo\nVersion: 1.0\n', encoding='utf-8')
            (info / 'top_level.txt').write_text('demo\n', encoding='utf-8')
            (info / 'RECORD').write_text('demo/__init__.py,,\ndemo/helper.py,,\n', encoding='utf-8')
            script = root / 'main.py'
            script.write_text('import demo\n', encoding='utf-8')
            env = packer.Environment(str(script), [str(site_dir)], 'launcher')
            if not (Path(env.dll_dir) / '_ssl.pyd').is_file():
                self.skipTest('_ssl extension unavailable')
            env.planned_dists = set()
            roots, _errors = packer.discover_runtime_roots(env, str(script))
            self.assertNotIn('_ssl.pyd', {Path(path).name.lower() for path in roots})
            env.planned_dists = {(str(site_dir), packer.norm_dist('demo'))}
            roots, _errors = packer.discover_runtime_roots(env, str(script))
            self.assertIn('_ssl.pyd', {Path(path).name.lower() for path in roots})


if __name__ == '__main__':
    unittest.main()
