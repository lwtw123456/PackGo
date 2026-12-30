"""Tests for the --anti-vm launcher marker."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKER = ROOT / 'build' / 'x64' / 'bin' / 'packgo_pack.exe'


def has_marker(exe, name):
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.LoadLibraryExW.argtypes = [wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD]
    k32.LoadLibraryExW.restype = wintypes.HMODULE
    k32.FindResourceW.argtypes = [wintypes.HMODULE, wintypes.LPCWSTR, wintypes.LPCWSTR]
    k32.FindResourceW.restype = wintypes.HRSRC
    k32.FreeLibrary.argtypes = [wintypes.HMODULE]
    k32.FreeLibrary.restype = wintypes.BOOL
    handle = k32.LoadLibraryExW(str(exe), None, 2)
    if not handle:
        raise OSError('LoadLibraryExW failed: %d' % ctypes.get_last_error())
    try:
        return bool(k32.FindResourceW(handle, name, 'PACKGO'))
    finally:
        k32.FreeLibrary(handle)


@unittest.skipUnless(sys.platform == 'win32' and PACKER.is_file() and
                     (PACKER.parent / 'PackGo.exe').is_file(),
                     'PackGo x64 build not available')
class AntiVmTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.script = self.root / 'app.py'
        self.script.write_text('print("ANTI_VM_APP", flush=True)\n', encoding='utf-8')
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(('PACKGO_', 'PYTHON'))}
        self.env.update(TMP=str(self.root), TEMP=str(self.root), PYTHONNOUSERSITE='1')

    def pack(self, output, *options):
        cmd = [str(PACKER), str(self.script), '--python', sys.executable,
               '--out', str(self.root / output), '--name', 'Probe', *options]
        result = subprocess.run(cmd, cwd=self.root, env=self.env,
                                capture_output=True, timeout=180)
        self.assertEqual(result.returncode, 0,
                         (result.stdout + result.stderr).decode('utf-8', 'replace'))
        return self.root / output

    def test_help_lists_anti_vm(self):
        result = subprocess.run([str(PACKER), '--help'], capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0)
        self.assertIn('--anti-vm', result.stdout.decode('utf-8', 'replace'))

    def test_marker_only_added_when_requested(self):
        plain = self.pack('plain')
        protected = self.pack('protected', '--anti-vm')
        self.assertFalse(has_marker(plain / 'Probe.exe', 'ANTI_VM'))
        self.assertTrue(has_marker(protected / 'Probe.exe', 'ANTI_VM'))

    def test_marker_kept_in_onefile_output(self):
        out = self.pack('onefile', '--onefile', '--anti-vm')
        self.assertEqual([item.name for item in out.iterdir()], ['Probe.exe'])
        self.assertTrue(has_marker(out / 'Probe.exe', 'ANTI_VM'))


if __name__ == '__main__':
    unittest.main()