"""Tests for the no-argument GUI entry point."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]

with patch.object(sys, 'path', [str(ROOT / 'src')] + sys.path):
    import packgo.cli as cli
    import packgo.gui as gui


class CommandBuildTests(unittest.TestCase):
    def test_minimal_command(self):
        command = gui.build_command('/opt/packgo_pack.exe', {
            'script': 'app.py',
            'out': 'out',
            'name': 'Demo',
        })
        self.assertEqual(command, [
            '/opt/packgo_pack.exe', 'app.py',
            '--out', 'out', '--name', 'Demo'])

    def test_command_with_all_options(self):
        options = {
            'script': 'app.py',
            'out': 'out',
            'name': 'Demo',
            'python': 'python.exe',
            'icon': 'app.ico',
            'version_info': 'version.json',
            'include_modules': ['pkg.sub', 'pkg.other'],
            'onefile': True,
            'encrypt': True,
            'force': True,
            'require_admin': True,
            'single_instance': True,
            'anti_vm': True,
            'runtime_dlls': True,
            'strip': True,
            'scripts': True,
        }
        command = gui.build_command('packgo_pack.exe', options)
        self.assertEqual(command[:3], ['packgo_pack.exe', 'app.py', '--out'])
        for token in ('--python', 'python.exe', '--icon', 'app.ico',
                      '--version-info', 'version.json', '--include-module',
                      'pkg.sub', 'pkg.other', '--onefile',
                      '--encrypt', '--force', '--require-admin',
                      '--single-instance', '--anti-vm', '--runtime-dlls',
                      '--strip', '--scripts'):
            self.assertIn(token, command)
        self.assertEqual(command.count('--include-module'), 2)
        self.assertEqual(command.count('--out'), 1)
        self.assertEqual(command.count('--name'), 1)


@unittest.skipUnless(sys.platform == 'win32', 'Windows-only CLI dispatch')
class CliDispatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.packer = self.root / 'packgo_pack.exe'
        self.packer.write_bytes(b'helper')

    def test_no_args_opens_gui(self):
        with patch.object(cli, '_packer_path', return_value=self.packer), \
                patch.object(gui, 'main', return_value=17) as launched:
            code = cli.main([])
        self.assertEqual(code, 17)
        launched.assert_called_once_with(self.packer)

    def test_arguments_still_forward_to_packer(self):
        with patch.object(cli, '_packer_path', return_value=self.packer), \
                patch.object(cli.subprocess, 'call', return_value=0) as called:
            code = cli.main(['--version'])
        self.assertEqual(code, 0)
        called.assert_called_once_with([str(self.packer), '--version'])

    def test_gui_import_error_is_reported(self):
        err = io.StringIO()
        with patch.object(cli, '_packer_path', return_value=self.packer), \
                patch.dict(sys.modules, {'packgo.gui': None}), \
                contextlib.redirect_stderr(err):
            code = cli.main([])
        self.assertEqual(code, 2)
        self.assertIn('tkinter', err.getvalue())


@unittest.skipUnless(sys.platform == 'win32', 'Windows Tk UI')
class GuiSmokeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.packer = self.root / 'packgo_pack.exe'
        self.packer.write_bytes(b'helper')

    def test_window_builds_and_collects_form(self):
        try:
            app = gui.PackGoApp(self.packer)
        except Exception as exc:
            self.skipTest('Tk unavailable: %s' % exc)
        try:
            app.update_idletasks()
            self.assertEqual(app.title(), 'PackGo 打包工具')
            self.assertEqual(app.python_var.get(), sys.executable)
            script = self.root / 'app.py'
            script.write_text('print("ok")\n', encoding='utf-8')
            output = self.root / 'dist-app'
            app.script_var.set(str(script))
            app.name_var.set('Demo')
            app.output_var.set(str(output))
            app.include_var.set('pkg.sub, pkg.other')
            app.option_vars['onefile'].set(True)
            options = app._collect_options()
            self.assertEqual(options['script'], str(script.resolve()))
            self.assertEqual(options['out'], str(output.resolve()))
            self.assertEqual(options['name'], 'Demo')
            self.assertEqual(options['include_modules'],
                             ['pkg.sub', 'pkg.other'])
            self.assertTrue(options['onefile'])
            command = gui.build_command(self.packer, options)
            self.assertIn('--onefile', command)
            self.assertIn(str(output.resolve()), command)
        finally:
            app._on_close()

    def test_missing_script_reports_validation_error(self):
        try:
            app = gui.PackGoApp(self.packer)
        except Exception as exc:
            self.skipTest('Tk unavailable: %s' % exc)
        try:
            with self.assertRaisesRegex(ValueError, '请选择入口脚本'):
                app._collect_options()
        finally:
            app._on_close()


if __name__ == '__main__':
    unittest.main()
