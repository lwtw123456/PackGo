"""Tests for the --anti-vm launcher marker."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKER = ROOT / 'build' / 'x64' / 'bin' / 'packgo_pack.exe'


def _user32():
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.EnumWindows.argtypes = [
        ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
        wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.EnumChildWindows.argtypes = [
        wintypes.HWND,
        ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
        wintypes.LPARAM]
    user32.EnumChildWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.PostMessageW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    return user32


def _find_dialog(pid):
    user32 = _user32()
    found = []

    def callback(hwnd, _lparam):
        process_id = wintypes.DWORD()
        if user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id)):
            if process_id.value == pid:
                name = ctypes.create_unicode_buffer(256)
                if user32.GetClassNameW(hwnd, name, len(name)) and name.value == '#32770':
                    found.append(hwnd)
        return True

    user32.EnumWindows(ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(callback), 0)
    return found[0] if found else None


def _dialog_children(hwnd):
    user32 = _user32()
    children = []

    def callback(child, _lparam):
        children.append(child)
        return True

    user32.EnumChildWindows(hwnd, ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(callback), 0)
    return children


def _dialog_texts(hwnd):
    user32 = _user32()
    texts = []
    for child in _dialog_children(hwnd):
        buffer = ctypes.create_unicode_buffer(2048)
        if user32.GetWindowTextW(child, buffer, len(buffer)):
            texts.append(buffer.value)
    return texts


def _dialog_button(hwnd):
    user32 = _user32()
    for child in _dialog_children(hwnd):
        name = ctypes.create_unicode_buffer(256)
        if (user32.GetClassNameW(child, name, len(name)) and
                name.value.lower() == 'button'):
            return child
    return None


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

    def test_anti_vm_launch_dialog_or_normal_run(self):
        out = self.pack('launch', '--anti-vm')
        proc = subprocess.Popen(
            [str(out / 'Probe.exe')], cwd=self.root, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            dialog = None
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                dialog = _find_dialog(proc.pid)
                if dialog is not None or proc.poll() is not None:
                    break
                time.sleep(0.1)
            if dialog is not None:
                texts = []
                for _ in range(20):
                    texts = _dialog_texts(dialog)
                    if any('虚拟机' in text for text in texts):
                        break
                    time.sleep(0.05)
                self.assertTrue(any(
                    '检测到当前运行环境为虚拟机，程序无法继续运行。' in text
                    for text in texts), texts)
                button = _dialog_button(dialog)
                if button is not None:
                    _user32().PostMessageW(button, 0x00F5, 0, 0)
                else:
                    _user32().PostMessageW(dialog, 0x0010, 0, 0)
                _stdout, stderr = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 1, stderr)
            else:
                self.assertIsNotNone(proc.poll(), 'launcher did not exit')
                stdout, stderr = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, stderr)
                self.assertIn(b'ANTI_VM_APP', stdout)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=10)


if __name__ == '__main__':
    unittest.main()