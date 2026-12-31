"""Tests for the --version-info PE VERSIONINFO option."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import shutil
import struct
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


class PeVersionInfo:
    def __init__(self, path):
        self.api = ctypes.WinDLL('version', use_last_error=True)
        self.api.GetFileVersionInfoSizeW.argtypes = [
            wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        self.api.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        self.api.GetFileVersionInfoW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        self.api.GetFileVersionInfoW.restype = wintypes.BOOL
        self.api.VerQueryValueW.argtypes = [
            ctypes.c_void_p, wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
        self.api.VerQueryValueW.restype = wintypes.BOOL
        dummy = wintypes.DWORD()
        size = self.api.GetFileVersionInfoSizeW(str(path), ctypes.byref(dummy))
        if not size:
            raise AssertionError('exe has no version resource: %d' %
                                 ctypes.get_last_error())
        self.buffer = ctypes.create_string_buffer(size)
        if not self.api.GetFileVersionInfoW(str(path), 0, size, self.buffer):
            raise AssertionError('GetFileVersionInfoW failed: %d' %
                                 ctypes.get_last_error())

    def query(self, sub_block):
        pointer = ctypes.c_void_p()
        length = wintypes.UINT()
        if not self.api.VerQueryValueW(
                self.buffer, sub_block, ctypes.byref(pointer),
                ctypes.byref(length)):
            return None
        return pointer.value, length.value

    def fixed(self):
        result = self.query('\\')
        if result is None:
            raise AssertionError('missing VS_FIXEDFILEINFO')
        return struct.unpack('<13I', ctypes.string_at(result[0], 52))

    def translations(self):
        result = self.query('\\VarFileInfo\\Translation')
        if result is None:
            return []
        raw = ctypes.string_at(result[0], result[1])
        return [struct.unpack_from('<HH', raw, offset)
                for offset in range(0, len(raw), 4)]

    def string(self, language, codepage, name):
        key = '\\StringFileInfo\\%04X%04X\\%s' % (
            language, codepage, name)
        result = self.query(key)
        if result is None:
            return None
        return ctypes.wstring_at(result[0])


class VersionJsonTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def load_json(self, value):
        path = self.root / 'version.json'
        if isinstance(value, str):
            path.write_text(value, encoding='utf-8')
        else:
            path.write_text(json.dumps(value, ensure_ascii=False),
                            encoding='utf-8')
        return packer._load_version_info(str(path))

    def test_loads_canonical_and_snake_case_fields(self):
        info = self.load_json({
            'FileVersion': '1.2.3.4',
            'product_version': [5, 6],
            'file_description': 'Demo',
            'CompanyName': 'Example 公司',
            'LegalCopyright': 'Copyright (C) 2026 Example',
            'OriginalFilename': 'Probe.exe',
            'Comments': 'line1\nline2',
            'FileFlags': 1,
            'FileOS': '0x00040004',
            'Language': 2052,
            'CodePage': '0x04B0',
            'Strings': {'CustomKey': 'CustomValue'},
        })
        self.assertEqual(info['file_version'], (1, 2, 3, 4))
        self.assertEqual(info['product_version'], (5, 6, 0, 0))
        self.assertEqual(info['fileos'], 0x00040004)
        self.assertEqual(info['language'], 2052)
        self.assertEqual(info['codepage'], 1200)
        self.assertEqual(info['fileflags'], 1)
        strings = dict(info['strings'])
        self.assertEqual(strings['FileDescription'], 'Demo')
        self.assertEqual(strings['FileVersion'], '1.2.3.4')
        self.assertEqual(strings['ProductVersion'], '5.6.0.0')
        self.assertEqual(strings['CompanyName'], 'Example 公司')
        self.assertEqual(strings['Comments'], 'line1\nline2')
        self.assertEqual(strings['CustomKey'], 'CustomValue')

    def test_product_version_defaults_to_file_version(self):
        info = self.load_json({'FileVersion': '1.2.3'})
        self.assertEqual(info['file_version'], (1, 2, 3, 0))
        self.assertEqual(info['product_version'], (1, 2, 3, 0))
        strings = dict(info['strings'])
        self.assertEqual(strings['FileVersion'], '1.2.3.0')
        self.assertEqual(strings['ProductVersion'], '1.2.3.0')

    def test_empty_object_uses_defaults(self):
        info = self.load_json({})
        self.assertEqual(info['file_version'], (0, 0, 0, 0))
        self.assertEqual(info['fileflagsmask'], 0x3F)
        self.assertEqual(info['fileos'], 0x00040004)
        self.assertEqual(info['filetype'], 1)
        self.assertEqual(info['language'], 0x0409)
        self.assertEqual(info['codepage'], 0x04B0)
        self.assertEqual(info['strings'], [])

    def test_rejects_invalid_json_and_fields(self):
        bad_cases = [
            ('{broken', 'invalid JSON'),
            ('[]', 'must be an object'),
            ({'UnknownField': 'x'}, 'unknown version info field'),
            ('{"FileVersion":"1.0.0.0","FileVersion":"2.0.0.0"}',
             'duplicate JSON key'),
            ({'FileVersion': '1.0.0.0', 'file_version': '2.0.0.0'},
             'duplicate version info field'),
            ({'FileVersion': '1.2.x'}, 'FileVersion'),
            ({'FileVersion': '1.2.3.4.5'}, 'FileVersion'),
            ({'FileVersion': '70000.0.0.0'}, 'FileVersion'),
            ({'ProductVersion': True}, 'ProductVersion'),
            ({'FileDescription': 12}, 'must be a string'),
            ({'FileDescription': 'bad\x00text'}, 'must not contain NUL'),
            ({'Language': 70000}, 'Language'),
            ({'FileFlags': -1}, 'FileFlags'),
            ({'FileOS': True}, 'FileOS'),
            ({'Strings': []}, 'Strings must be an object'),
            ({'Strings': {'': 'x'}}, 'must not be empty'),
            ({'CompanyName': 'Acme', 'Strings': {'company_name': 'Other'}},
             'duplicate version info field'),
        ]
        for value, message in bad_cases:
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, message):
                    self.load_json(value)

    def test_rejects_oversized_resource(self):
        with self.assertRaisesRegex(ValueError, 'too large'):
            self.load_json({'FileDescription': 'x' * 40000})


@unittest.skipUnless(sys.platform == 'win32' and PACKER.is_file() and
                     LAUNCHER.is_file(), 'PackGo x64 build not available')
class VersionInfoHelperTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.exe = self.root / 'Probe.exe'
        shutil.copy2(LAUNCHER, self.exe)
        self.json = self.root / 'version.json'

    def apply(self, data):
        self.json.write_text(json.dumps(data, ensure_ascii=False),
                             encoding='utf-8')
        info = packer._load_version_info(str(self.json))
        packer._apply_version_info(self.exe, info, str(PACKER))

    def test_writes_fixed_translation_and_unicode_strings(self):
        self.apply({
            'CompanyName': 'Example 公司',
            'FileDescription': '演示程序',
            'FileVersion': '1.2.3.4',
            'ProductVersion': '5.6.7.8',
            'ProductName': 'Probe 产品',
            'LegalCopyright': 'Copyright (C) 2026 Example',
            'OriginalFilename': 'Probe.exe',
            'InternalName': 'Probe',
            'Comments': 'line1\nline2',
            'FileFlags': 1,
            'FileOS': 0x00040004,
            'FileType': 1,
            'Language': 2052,
            'CodePage': 1200,
            'Strings': {'CustomKey': 'CustomValue'},
        })
        version = PeVersionInfo(self.exe)
        fixed = version.fixed()
        self.assertEqual(fixed[0], 0xFEEF04BD)
        self.assertEqual(fixed[1], 0x00010000)
        self.assertEqual(fixed[2], 0x00010002)
        self.assertEqual(fixed[3], 0x00030004)
        self.assertEqual(fixed[4], 0x00050006)
        self.assertEqual(fixed[5], 0x00070008)
        self.assertEqual(fixed[6], 0x3F)
        self.assertEqual(fixed[7], 1)
        self.assertEqual(fixed[8], 0x00040004)
        self.assertEqual(fixed[9], 1)
        self.assertEqual(fixed[10], 0)
        self.assertEqual(version.translations(), [(2052, 1200)])
        expected = {
            'CompanyName': 'Example 公司',
            'FileDescription': '演示程序',
            'FileVersion': '1.2.3.4',
            'ProductVersion': '5.6.7.8',
            'ProductName': 'Probe 产品',
            'LegalCopyright': 'Copyright (C) 2026 Example',
            'OriginalFilename': 'Probe.exe',
            'InternalName': 'Probe',
            'Comments': 'line1\nline2',
            'CustomKey': 'CustomValue',
        }
        for name, value in expected.items():
            self.assertEqual(version.string(2052, 1200, name), value, name)

    def test_replaces_existing_version_resource(self):
        self.apply({'FileVersion': '1.0.0.1', 'CompanyName': 'First',
                    'Language': 1033})
        self.apply({'FileVersion': '1.0.0.2', 'CompanyName': 'Second',
                    'Language': 2052})
        version = PeVersionInfo(self.exe)
        self.assertEqual(version.translations(), [(2052, 1200)])
        self.assertEqual(version.string(2052, 1200, 'CompanyName'), 'Second')
        self.assertIsNone(version.string(1033, 1200, 'CompanyName'))
        self.assertEqual(version.fixed()[3], 0x00000002)

    def test_keeps_existing_launcher_marker(self):
        subprocess.run([str(PACKER), '--set-anti-vm', str(self.exe)],
                       check=True, capture_output=True, timeout=30)
        self.apply({'FileVersion': '1.0.0.0'})
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.LoadLibraryExW.argtypes = [
            wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD]
        kernel32.LoadLibraryExW.restype = wintypes.HMODULE
        kernel32.FindResourceW.argtypes = [
            wintypes.HMODULE, wintypes.LPCWSTR, wintypes.LPCWSTR]
        kernel32.FindResourceW.restype = wintypes.HRSRC
        kernel32.FreeLibrary.argtypes = [wintypes.HMODULE]
        module = kernel32.LoadLibraryExW(str(self.exe), None, 2)
        try:
            self.assertTrue(kernel32.FindResourceW(
                module, 'ANTI_VM', 'PACKGO'))
        finally:
            kernel32.FreeLibrary(module)

    def test_reports_missing_helper(self):
        self.json.write_text('{"FileVersion":"1.0.0.0"}', encoding='utf-8')
        info = packer._load_version_info(str(self.json))
        with self.assertRaisesRegex(RuntimeError, 'packgo_pack.exe not found'):
            packer._apply_version_info(
                self.exe, info, str(self.root / 'missing.exe'))


@unittest.skipUnless(sys.platform == 'win32' and PACKER.is_file() and
                     LAUNCHER.is_file(), 'PackGo x64 build not available')
class VersionInfoPackTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.script = self.root / 'app.py'
        self.script.write_text('print("VERSION_APP", flush=True)\n',
                               encoding='utf-8')
        self.json = self.root / 'version.json'
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(('PACKGO_', 'PYTHON'))}
        self.env.update(TMP=str(self.root), TEMP=str(self.root),
                        PYTHONNOUSERSITE='1')

    def run_packer(self, output, *options):
        command = [
            str(PACKER), str(self.script), '--python', sys.executable,
            '--out', str(self.root / output), '--name', 'Probe', *options]
        result = subprocess.run(command, cwd=self.root, env=self.env,
                                capture_output=True, timeout=180)
        return result, (result.stdout + result.stderr).decode(
            'utf-8', 'replace')

    def test_help_lists_version_info(self):
        result = subprocess.run([str(PACKER), '--help'], capture_output=True,
                                timeout=30)
        self.assertEqual(result.returncode, 0)
        self.assertIn('--version-info',
                      result.stdout.decode('utf-8', 'replace'))

    def test_pack_embeds_version_info_in_onedir_and_onefile(self):
        self.json.write_text(json.dumps({
            'FileVersion': '2.3.4.5',
            'ProductVersion': '2.3.4.5',
            'FileDescription': 'Version Probe',
            'ProductName': 'Probe Product',
            'CompanyName': 'Example Corp',
            'LegalCopyright': 'Copyright (C) 2026 Example Corp',
            'OriginalFilename': 'Probe.exe',
        }, ensure_ascii=False), encoding='utf-8')
        for output, extra in (('onedir', ()), ('onefile', ('--onefile',))):
            with self.subTest(output=output):
                result, log = self.run_packer(
                    output, '--version-info', str(self.json), *extra)
                self.assertEqual(result.returncode, 0, log)
                self.assertIn('+ version-info:', log)
                exe = self.root / output / 'Probe.exe'
                version = PeVersionInfo(exe)
                self.assertEqual(version.fixed()[2], 0x00020003)
                self.assertEqual(version.fixed()[3], 0x00040005)
                self.assertEqual(version.string(1033, 1200, 'CompanyName'),
                                 'Example Corp')
                self.assertEqual(
                    version.string(1033, 1200, 'FileDescription'),
                    'Version Probe')
                run = subprocess.run(
                    [str(exe)], cwd=self.root, env=self.env,
                    capture_output=True, timeout=60)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertIn(b'VERSION_APP', run.stdout)

    def test_invalid_json_does_not_delete_force_output(self):
        existing = self.root / 'existing'
        existing.mkdir()
        keep = existing / 'keep.txt'
        keep.write_text('keep', encoding='utf-8')
        self.json.write_text('{"FileVersion": []}', encoding='utf-8')
        result, log = self.run_packer(
            'existing', '--force', '--version-info', str(self.json))
        self.assertEqual(result.returncode, 2, log)
        self.assertIn('invalid version info', log)
        self.assertEqual(keep.read_text(encoding='utf-8'), 'keep')


if __name__ == '__main__':
    unittest.main()
