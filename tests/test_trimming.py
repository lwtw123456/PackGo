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


if __name__ == '__main__':
    unittest.main()
