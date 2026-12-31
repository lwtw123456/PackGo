"""Safety regressions for forced output removal, cleanup, and asset links."""

import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'packer')] + sys.path):
    import packgo_pack as packer


class StubEnvironment:
    needs_tk = False

    def __init__(self, *args, **kwargs):
        self.by_name = {}


class ForceOutputTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.script = self.root / 'app.py'
        self.script.write_text('print("ok")\n', encoding='utf-8')
        self.launcher = self.root / 'PackGo.exe'
        self.launcher.write_bytes(b'launcher')
        self.helper = self.root / 'packgo_pack.exe'
        self.helper.write_bytes(b'helper')

    def run_main(self, out_dir, *options):
        logs = []
        args = [str(self.script),
                '--packgo-launcher', str(self.launcher),
                '--packgo-helper', str(self.helper),
                '--out', str(out_dir), '--name', 'Probe', *options]
        with patch.object(packer, 'log', side_effect=logs.append):
            code = packer.main(args)
        return code, '\n'.join(logs)

    def test_refuses_dangerous_output_targets(self):
        self.assertIn('filesystem root',
                      packer.force_delete_refusal(str(Path(self.root.anchor)),
                                                  str(self.script)))
        self.assertIn('protected output directory',
                      packer.force_delete_refusal(str(Path.home()),
                                                  str(self.script)))
        self.assertIn('entry script',
                      packer.force_delete_refusal(str(self.root),
                                                  str(self.script)))
        cwd = self.root / 'cwd'
        cwd.mkdir()
        with patch.object(packer.os, 'getcwd', return_value=str(cwd)):
            self.assertIn('current directory',
                          packer.force_delete_refusal(str(cwd),
                                                      str(self.script)))
        self.assertIn('protected output directory',
                      packer.force_delete_refusal(sys.prefix, str(self.script)))

    def test_force_previews_then_deletes(self):
        out = self.root / 'out'
        (out / 'sub').mkdir(parents=True)
        (out / 'keep.txt').write_text('keep', encoding='utf-8')
        (out / 'sub' / 'nested.txt').write_text('nested', encoding='utf-8')
        logs = []
        args = [str(self.script),
                '--packgo-launcher', str(self.launcher),
                '--packgo-helper', str(self.helper),
                '--out', str(out), '--name', 'Probe', '--force']
        with patch.object(packer, 'Environment',
                          side_effect=RuntimeError('stop after delete')), \
                patch.object(packer, 'log', side_effect=logs.append):
            with self.assertRaisesRegex(RuntimeError, 'stop after delete'):
                packer.main(args)
        self.assertFalse(out.exists())
        text = '\n'.join(logs)
        self.assertIn(str(out), text)
        self.assertIn('contents: 2 files, 1 folders', text)

    def test_protected_target_refused_with_force(self):
        code, logs = self.run_main(self.root, '--force')
        self.assertEqual(code, 2)
        self.assertTrue(self.script.is_file())
        self.assertIn('refusing to remove protected output directory', logs)

    def test_describe_existing_output_skips_linked_directories(self):
        out = self.root / 'out'
        (out / 'sub').mkdir(parents=True)
        (out / 'a.txt').write_bytes(b'abc')
        (out / 'sub' / 'b.txt').write_bytes(b'12345')
        files, folders, total, sample = packer.describe_existing_output(str(out))
        self.assertEqual((files, folders, total), (2, 1, 8))
        self.assertEqual(sample, ['a.txt', 'sub/'])


class CleanupOnFailureTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.script = self.root / 'app.py'
        self.script.write_text('print("ok")\n', encoding='utf-8')
        self.launcher = self.root / 'PackGo.exe'
        self.launcher.write_bytes(b'launcher')
        self.helper = self.root / 'packgo_pack.exe'
        self.helper.write_bytes(b'helper')
        self.out = self.root / 'out'

    def run_with_failure(self, extra_patches, error):
        args = [str(self.script),
                '--packgo-launcher', str(self.launcher),
                '--packgo-helper', str(self.helper),
                '--out', str(self.out), '--name', 'Probe']
        patches = [
            patch.object(packer, 'Environment', return_value=StubEnvironment()),
            patch.object(packer, 'collect', return_value=[]),
            patch.object(packer, 'asset_python_sources', return_value=[]),
            patch.object(packer, '_apply_icon'),
            patch.object(packer, 'log'),
        ]
        patches.extend(extra_patches)
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            with self.assertRaisesRegex(RuntimeError, error):
                packer.main(args)
        self.assertFalse(self.out.exists())

    def test_runtime_copy_failure_removes_partial_output(self):
        self.run_with_failure([
            patch.object(packer, 'copy_runtime',
                         side_effect=RuntimeError('runtime boom'))],
            'runtime boom')

    def test_asset_copy_failure_removes_partial_output(self):
        self.run_with_failure([
            patch.object(packer, 'copy_runtime'),
            patch.object(packer, 'copy_assets',
                         side_effect=RuntimeError('asset boom'))],
            'asset boom')

    def test_final_stats_failure_removes_partial_output(self):
        self.run_with_failure([
            patch.object(packer, 'copy_runtime'),
            patch.object(packer, 'copy_assets', return_value=[]),
            patch.object(packer, 'output_stats',
                         side_effect=RuntimeError('stats boom'))],
            'stats boom')

    def test_payload_close_failure_removes_partial_output(self):
        self.run_with_failure([
            patch.object(packer, 'copy_runtime'),
            patch.object(packer, 'copy_assets', return_value=[]),
            patch.object(packer.DirPayload, 'close',
                         side_effect=RuntimeError('close boom'))],
            'close boom')


class NormalAssetTests(unittest.TestCase):
    def test_regular_assets_still_plan_and_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'project'
            data = project / 'data'
            data.mkdir(parents=True)
            (data / 'ok.txt').write_text('ok', encoding='utf-8')
            env = type('Env', (), {'script_dir': str(project)})()
            plans, errors = packer.plan_assets(env, ['data'], str(root / 'out'))
            self.assertEqual(errors, [])
            self.assertEqual(len(plans), 1)
            copied = []

            class Payload:
                def add_file(self, src, rel):
                    copied.append((src, rel))

                def add_batch(self, pairs):
                    copied.extend(list(pairs))

            with patch.object(packer, 'log'):
                errors = packer.copy_assets(env, Payload(), ['data'], str(root / 'out'))
            self.assertEqual(errors, [])
            self.assertEqual(len(copied), 1)
            self.assertTrue(copied[0][0].endswith('ok.txt'))


@unittest.skipUnless(sys.platform == 'win32', 'Windows junction test')
class AssetLinkTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.project = self.root / 'project'
        self.project.mkdir()
        self.external = self.root / 'external'
        self.external.mkdir()
        (self.external / 'secret.txt').write_text('secret', encoding='utf-8')
        self.env = type('Env', (), {'script_dir': str(self.project)})()

    def make_junction(self, link, target):
        result = subprocess.run(
            ['cmd', '/c', 'mklink', '/J', str(link), str(target)],
            capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            self.skipTest('cannot create junction: ' + (result.stderr or result.stdout))

    def test_junction_outside_script_folder_is_rejected(self):
        self.make_junction(self.project / 'asset', self.external)
        plans, errors = packer.plan_assets(
            self.env, ['asset'], str(self.root / 'out'))
        self.assertEqual(plans, [])
        self.assertTrue(any('resolves outside the script folder' in item
                            for item in errors), errors)

    def test_nested_junction_outside_script_folder_is_rejected(self):
        data = self.project / 'data'
        data.mkdir()
        (data / 'ok.txt').write_text('ok', encoding='utf-8')
        self.make_junction(data / 'linked', self.external)
        plans, errors = packer.plan_assets(
            self.env, ['data'], str(self.root / 'out'))
        self.assertEqual(plans, [])
        self.assertTrue(any('link resolves outside the script folder' in item
                            for item in errors), errors)


if __name__ == '__main__':
    unittest.main()
