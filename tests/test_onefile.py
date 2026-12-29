"""Tests for onefile archive format and end-to-end packaging."""

from concurrent.futures import ThreadPoolExecutor
import ctypes
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PACKER = ROOT / 'build' / 'x64' / 'bin' / 'packgo_pack.exe'

with patch.object(sys, 'path', [str(ROOT / 'packer')] + sys.path):
    import packgo_pack as packer


def _decompress(algorithm, data, expected_size):
    from ctypes import wintypes
    dll = ctypes.WinDLL('cabinet', use_last_error=True)
    create = dll.CreateDecompressor
    create.argtypes = [wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.HANDLE)]
    create.restype = wintypes.BOOL
    decompress = dll.Decompress
    decompress.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
                           ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    decompress.restype = wintypes.BOOL
    close = dll.CloseDecompressor
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    handle = wintypes.HANDLE()
    if not create(algorithm, None, ctypes.byref(handle)):
        raise OSError('CreateDecompressor failed: %d' % ctypes.get_last_error())
    try:
        out = ctypes.create_string_buffer(expected_size)
        size = ctypes.c_size_t(0)
        if not decompress(handle, ctypes.c_char_p(data), len(data), out, expected_size,
                          ctypes.byref(size)):
            raise OSError('Decompress failed: %d' % ctypes.get_last_error())
        if size.value != expected_size:
            raise OSError('unexpected decompressed size')
        return out.raw[:size.value]
    finally:
        close(handle)


class OnefileBundleTests(unittest.TestCase):
    def test_bundle_footer_and_payload_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            exe = root / 'app.bin'
            prefix = b'MZ' + bytes(range(256))
            exe.write_bytes(prefix)
            data = root / 'core'
            (data / 'pkg').mkdir(parents=True)
            main = b'print("hello")\n' * 500
            (data / 'main.py').write_bytes(main)
            blob = os.urandom(2048)
            (data / 'pkg' / 'blob.bin').write_bytes(blob)
            text = '数据'.encode('utf-8')
            (data / 'pkg' / '资源.txt').write_bytes(text)
            stats = packer.write_onefile_bundle(str(exe), str(data))
            content = exe.read_bytes()
            self.assertTrue(content.startswith(prefix))
            self.assertEqual(stats['exe_size'], len(content))
            self.assertEqual(stats['files'], 3)
            self.assertEqual(stats['uncompressed'], len(main) + len(blob) + len(text))
            footer = content[-packer.ONEFILE_FOOTER.size:]
            magic, version, algorithm, offset, archive_size, total, entries, reserved = \
                packer.ONEFILE_FOOTER.unpack(footer)
            self.assertEqual(magic, packer.ONEFILE_MAGIC)
            self.assertEqual(version, packer.ONEFILE_VERSION)
            self.assertEqual(reserved, 0)
            self.assertEqual(offset, len(prefix))
            self.assertEqual(offset + archive_size + packer.ONEFILE_FOOTER.size, len(content))
            self.assertEqual(total, stats['uncompressed'])
            self.assertEqual(entries, stats['entries'])
            pos = offset
            end = offset + archive_size
            seen = {}
            while pos < end:
                path_len, kind, flags, _reserved, original, stored = \
                    packer.ONEFILE_ENTRY.unpack_from(content, pos)
                pos += packer.ONEFILE_ENTRY.size
                name = content[pos:pos + path_len].decode('utf-8')
                pos += path_len
                if kind == 1:
                    continue
                raw = content[pos:pos + stored]
                pos += stored
                if name == 'core/main.py' and os.name == 'nt':
                    self.assertEqual(flags, 1)
                    self.assertLess(stored, original)
                if name == 'core/pkg/资源.txt':
                    self.assertEqual(flags, 0)
                if flags & 1:
                    self.assertEqual(algorithm, packer.ONEFILE_ALGORITHM_XPRESS_HUFF)
                    raw = _decompress(algorithm, raw, original)
                else:
                    self.assertEqual(len(raw), original)
                seen[name] = raw
            self.assertEqual(pos, end)
            self.assertEqual(seen['core/main.py'], main)
            self.assertEqual(seen['core/pkg/blob.bin'], blob)
            self.assertEqual(seen['core/pkg/资源.txt'], text)

    def test_streaming_payload_writes_directly_without_staging(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            exe = root / 'app.bin'
            prefix = b'MZ' + bytes(range(256))
            exe.write_bytes(prefix)
            source = root / 'source'
            source.mkdir()
            blob = os.urandom(2048)
            blob_file = source / 'blob.bin'
            blob_file.write_bytes(blob)
            old_file = source / 'old.txt'
            old_file.write_text('old', encoding='utf-8')
            new_file = source / 'new.txt'
            new_file.write_text('新内容', encoding='utf-8')
            payload = packer.OnefilePayload(str(exe))
            try:
                payload.ensure_dir('')
                payload.ensure_dir('pkg')
                payload.ensure_dir('core')
                payload.add_file(str(blob_file), 'pkg/blob.bin')
                payload.add_bytes('core/nested.txt', b'core-child')
                text = '数据'.encode('utf-8')
                payload.add_bytes('pkg/资源.txt', text)
                payload.add_batch([(str(old_file), 'dup.txt'),
                                   (str(new_file), 'dup.txt')])
                stats = payload.finish()
            finally:
                payload.close()
            self.assertFalse((root / 'core').exists())
            content = exe.read_bytes()
            self.assertTrue(content.startswith(prefix))
            self.assertEqual(stats['files'], 4)
            self.assertEqual(stats['entries'], 7)
            self.assertEqual(stats['exe_size'], len(content))
            footer = content[-packer.ONEFILE_FOOTER.size:]
            _magic, _version, algorithm, offset, archive_size, total, entries, _reserved = \
                packer.ONEFILE_FOOTER.unpack(footer)
            self.assertEqual(offset, len(prefix))
            self.assertEqual(total, len(blob) + len(text) +
                             len('新内容'.encode('utf-8')) + len(b'core-child'))
            self.assertEqual(entries, stats['entries'])
            pos = offset
            end = offset + archive_size
            dirs = []
            seen = {}
            while pos < end:
                path_len, kind, flags, _reserved, original, stored = \
                    packer.ONEFILE_ENTRY.unpack_from(content, pos)
                pos += packer.ONEFILE_ENTRY.size
                name = content[pos:pos + path_len].decode('utf-8')
                pos += path_len
                if kind == 1:
                    dirs.append(name)
                    continue
                raw = content[pos:pos + stored]
                pos += stored
                if flags & 1:
                    raw = _decompress(algorithm, raw, original)
                else:
                    self.assertEqual(len(raw), original)
                seen[name] = raw
            self.assertEqual(pos, end)
            self.assertEqual(dirs, ['core', 'core/pkg', 'core/core'])
            self.assertEqual(set(seen), {'core/pkg/blob.bin',
                                         'core/pkg/资源.txt', 'core/dup.txt',
                                         'core/core/nested.txt'})
            self.assertEqual(seen['core/pkg/blob.bin'], blob)
            self.assertEqual(seen['core/pkg/资源.txt'], text)
            self.assertEqual(seen['core/dup.txt'], '新内容'.encode('utf-8'))
            self.assertEqual(seen['core/core/nested.txt'], b'core-child')


class OnefilePayloadTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.exe = Path(folder.name) / 'app.bin'
        self.exe.write_bytes(b'MZ')
        self.payload = packer.OnefilePayload(str(self.exe))
        self.addCleanup(self.payload.close)

    def test_empty_entries_and_normalized_parents(self):
        self.payload.ensure_dir(r'pkg\empty')
        self.payload.ensure_dir('pkg//./empty/')
        self.payload.add_bytes(r'pkg\nested\zero.bin', b'')
        stats = self.payload.finish()
        self.assertEqual((stats['entries'], stats['files'], stats['uncompressed']), (5, 1, 0))
        # Check v1 layout independently of the writer's struct definitions.
        expected = bytearray(b'MZ')
        for name in (b'core', b'core/pkg', b'core/pkg/empty', b'core/pkg/nested',
                     b'core/pkg/nested/zero.bin'):
            kind = 0 if name.endswith(b'.bin') else 1
            expected.extend(struct.pack('<IBBHQQ', len(name), kind, 0, 0, 0, 0))
            expected.extend(name)
        self.assertEqual(self.exe.read_bytes()[:-48], expected)

    def test_invalid_paths_do_not_add_entries(self):
        for name in ('', './', '../file', r'pkg\..\file', 'C:/file', 'name:stream'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.payload.add_bytes(name, b'bad')
        self.payload.add_bytes('ok', b'x')
        stats = self.payload.finish()
        self.assertEqual((stats['entries'], stats['files'], stats['uncompressed']), (2, 1, 1))

    def test_path_limit_counts_utf8_bytes_including_root(self):
        name = '数' * 10920 + 'ab'
        self.assertEqual(len(('core/' + name).encode('utf-8')), 32767)
        with self.assertRaisesRegex(RuntimeError, 'invalid onefile entry path'):
            self.payload.add_bytes(name + 'c', b'')
        self.payload.add_bytes(name, b'')
        self.assertEqual(self.payload.finish()['files'], 1)

    def test_batch_deduplicates_before_opening_sources(self):
        src = self.exe.parent / 'input'
        src.write_bytes(b'last')
        first = r'PKG\File' if os.name == 'nt' else r'pkg\file'
        self.payload.add_batch([(str(src) + '.missing', first), (str(src), 'pkg/./file')])
        stats = self.payload.finish()
        self.assertEqual((stats['entries'], stats['files']), (3, 1))
        self.assertTrue(self.exe.read_bytes()[:-48].endswith(b'core/pkg/filelast'))

    def test_finish_is_idempotent_and_returns_independent_stats(self):
        stats = self.payload.finish()
        content = self.exe.read_bytes()
        stats['entries'] = -1
        self.assertEqual(self.payload.finish()['entries'], 1)
        with self.assertRaisesRegex(RuntimeError, 'closed'):
            self.payload.add_bytes('late', b'x')
        self.assertEqual(self.exe.read_bytes(), content)

    def test_close_without_finish_does_not_commit_footer(self):
        self.payload.close()
        self.payload.close()
        with self.assertRaisesRegex(RuntimeError, 'closed'):
            self.payload.finish()
        self.assertNotIn(packer.ONEFILE_MAGIC, self.exe.read_bytes())


@unittest.skipUnless(sys.platform == 'win32' and PACKER.is_file() and
                     (PACKER.parent / 'PackGo.exe').is_file(),
                     'PackGo x64 build not available')
class OnefileIntegrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name) / '临时 目录'
        self.temp.mkdir()
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(('PACKGO_', 'PYTHON'))}
        self.env.update(TMP=str(self.temp), TEMP=str(self.temp))

    def assert_cleaned(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and any(self.temp.glob('PackGo-*')):
            time.sleep(0.1)
        self.assertEqual(list(self.temp.glob('PackGo-*')), [])

    def pack(self, script, *options):
        out = script.parent / 'out'
        result = subprocess.run(
            [str(PACKER), str(script), '--python', sys.executable, '--out', str(out),
             '--name', 'Probe', '--onefile', '--strip', '--runtime-dlls', *options],
            cwd=script.parent, env=self.env, capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0,
                         (result.stdout + result.stderr).decode('utf-8', 'replace'))
        self.assertEqual([item.name for item in out.iterdir()], ['Probe.exe'])
        return out / 'Probe.exe'

    def test_concurrent_runs_isolate_files_and_propagate_exit_codes(self):
        root = self.temp.parent
        script = root / 'app.py'
        script.write_text(
            'import os, sys, time\n'
            'from pathlib import Path\n'
            'mine, count, code = sys.argv[1:]\n'
            'local = Path(sys._MEIPASS) / "instance.txt"\n'
            'with local.open("x") as f:\n'
            '    f.write(code)\n'
            'Path(mine).write_text(sys._MEIPASS, encoding="utf-8")\n'
            'deadline = time.monotonic() + 30\n'
            'while len(list(Path(mine).parent.glob("ready-*.txt"))) < int(count):\n'
            '    if time.monotonic() > deadline: raise RuntimeError("peer timeout")\n'
            '    time.sleep(0.05)\n'
            'os._exit(int(local.read_text()))\n', encoding='utf-8')
        exe = self.pack(script)
        count = 16
        reports = [root / ('ready-%d.txt' % i) for i in range(count)]

        def run(index):
            return subprocess.run(
                [str(exe), str(reports[index]), str(count), str(17 + index)],
                cwd=root, env=self.env, capture_output=True, timeout=60)

        with ThreadPoolExecutor(max_workers=count) as pool:
            results = list(pool.map(run, range(count)))
        for index, result in enumerate(results):
            self.assertEqual(result.returncode, 17 + index, result.stderr)
        paths = [Path(report.read_text(encoding='utf-8')) for report in reports]
        self.assertEqual(len(set(paths)), count)
        for path in paths:
            self.assertEqual(path.parent.parent, self.temp)
        self.assert_cleaned()

    def test_spawn_reuses_extraction_and_leaves_parent_assets_intact(self):
        root = self.temp.parent
        script = root / 'app.py'
        script.write_text('''import multiprocessing as mp
import os, sys, json
from pathlib import Path


def worker(pipe):
    shared = Path(sys._MEIPASS) / 'shared.txt'
    pipe.send([os.getpid(), sys._MEIPASS, shared.read_text()])
    pipe.close()


if __name__ == '__main__':
    mp.freeze_support()
    ctx = mp.get_context('spawn')
    shared = Path(sys._MEIPASS) / 'shared.txt'
    shared.write_text('parent')
    reader, writer = ctx.Pipe(False)
    child = ctx.Process(target=worker, args=(writer,))
    child.start()
    writer.close()
    child.join(20)
    if child.is_alive():
        child.kill()
        child.join()
        raise RuntimeError('worker timeout')
    result = [child.pid, child.exitcode, sys._MEIPASS, shared.read_text(), reader.recv()]
    Path(sys.argv[1]).write_text(json.dumps(result))
''', encoding='utf-8')
        exe = self.pack(script)
        report = root / 'worker.json'
        run = subprocess.run([str(exe), str(report)], cwd=root, env=self.env,
                             capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        pid, code, path, remaining, worker = json.loads(report.read_text())
        self.assertEqual(code, 0)
        self.assertEqual(worker, [pid, path, 'parent'])
        self.assertEqual(remaining, 'parent')
        self.assert_cleaned()

    def test_independent_relaunch_releases_inherited_working_directory(self):
        root = self.temp.parent
        script = root / 'app.py'
        script.write_text('''import subprocess, sys, time
from pathlib import Path

mode, folder = sys.argv[1:]
folder = Path(folder)
if Path.cwd() != Path(sys._MEIPASS):
    raise RuntimeError('unexpected application cwd')
(folder / mode).write_text(sys._MEIPASS, encoding='utf-8')
if mode == 'first':
    subprocess.Popen([sys.executable, 'second', str(folder)], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    marker = folder / 'second'
else:
    marker = folder / 'release'
deadline = time.monotonic() + 30
while not marker.exists():
    if time.monotonic() > deadline: raise RuntimeError('marker timeout')
    time.sleep(.05)
if mode == 'second':
    (folder / 'done').write_bytes(Path('main.py').read_bytes()[:10])
''', encoding='utf-8')
        exe = self.pack(script)
        try:
            run = subprocess.run([str(exe), 'first', str(root)], cwd=root, env=self.env,
                                 capture_output=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            first, second = [Path((root / name).read_text(encoding='utf-8'))
                             for name in ('first', 'second')]
            self.assertNotEqual(first, second)
            self.assertTrue(second.is_dir())
            # The independent child is still alive. No cleanup helper should
            # have to wait for it to release the first application's cwd.
            self.assertFalse(first.parent.exists(), first)
        finally:
            (root / 'release').touch()
            self.assert_cleaned()
        self.assertEqual((root / 'done').read_bytes(), script.read_bytes()[:10])

    def test_helper_removes_locked_file_after_launcher_exits(self):
        root = self.temp.parent
        script = root / 'app.py'
        script.write_text('''import sys, time
from pathlib import Path

ready, release = map(Path, sys.argv[1:])
locked = Path(sys._MEIPASS) / 'held.txt'
locked.write_bytes(b'held')
ready.touch()
deadline = time.monotonic() + 30
while not release.exists():
    if time.monotonic() > deadline: raise RuntimeError('lock timeout')
    time.sleep(.05)
''', encoding='utf-8')
        exe = self.pack(script)
        ready, release = root / 'ready', root / 'release'
        with subprocess.Popen([str(exe), str(ready), str(release)], cwd=root,
                              env=self.env, stderr=subprocess.PIPE) as proc:
            try:
                deadline = time.monotonic() + 30
                while not ready.exists() and proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertTrue(ready.exists(), 'application did not signal readiness')
                locked, = self.temp.glob('PackGo-*/core/held.txt')
                # Keep the handle open beyond the launcher's synchronous retries.
                with locked.open('rb') as handle:
                    release.touch()
                    _, err = proc.communicate(timeout=20)
                    self.assertEqual(proc.returncode, 0, err)
                    self.assertTrue(locked.exists())
                    self.assertEqual(handle.read(), b'held')
                self.assert_cleaned()
            finally:
                release.touch()

    def test_corrupt_archive_rejected_and_partial_extraction_cleaned(self):
        exe = self.temp.parent / 'broken.exe'
        launcher = (PACKER.parent / 'PackGo.exe').read_bytes()
        directory = packer.ONEFILE_ENTRY.pack(4, 1, 0, 0, 0, 0) + b'core'
        file_entry = packer.ONEFILE_ENTRY.pack(6, 0, 0, 0, 1, 1) + b'core/x' + b'x'
        for case, entry, total, count, error in (
                ('truncated', file_entry[:-1], 1, 2, '归档数据不完整'),
                ('wrong total', file_entry, 2, 2, '归档总大小不符'),
                ('extra bytes', file_entry, 1, 1, '归档末尾存在多余数据')):
            with self.subTest(case=case):
                archive = directory + entry
                footer = packer.ONEFILE_FOOTER.pack(
                    packer.ONEFILE_MAGIC, 1, 0, len(launcher), len(archive), total, count, 0)
                exe.write_bytes(launcher + archive + footer)
                result = subprocess.run([str(exe)], cwd=exe.parent, env=self.env,
                                        capture_output=True, timeout=15)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(error, result.stderr.decode('utf-8', 'replace'))
                self.assert_cleaned()

    def test_onefile_package_and_run(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            assets = root / 'data'
            assets.mkdir()
            (assets / 'message.txt').write_text('asset-ok', encoding='utf-8')
            script = root / 'app.py'
            script.write_text(
                'import json, os, sys\n'
                'from pathlib import Path\n'
                'report = Path(sys.argv[1])\n'
                'data = {\n'
                '    "args": sys.argv[2:],\n'
                '    "meipass": getattr(sys, "_MEIPASS", None),\n'
                '    "frozen": getattr(sys, "frozen", None),\n'
                '    "cwd": os.getcwd(),\n'
                '    "exe": sys.executable,\n'
                '    "asset": (Path(sys._MEIPASS) / "data" / "message.txt").read_text(encoding="utf-8"),\n'
                '}\n'
                'report.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")\n'
                'print("onefile-ok")\n',
                encoding='utf-8')
            exe = self.pack(script, '--assets', 'data')
            report = root / 'report.json'
            args = ['带 空格', '', 'a"b', 'trailing slash\\']
            run = subprocess.run(
                [str(exe), str(report), *args],
                cwd=root, env=self.env, capture_output=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr.decode('utf-8', 'replace'))
            self.assertEqual(run.stdout.decode('utf-8', 'replace').strip(), 'onefile-ok')
            info = json.loads(report.read_text(encoding='utf-8'))
            self.assertEqual(info['args'], args)
            self.assertIs(info['frozen'], True)
            self.assertEqual(Path(info['meipass']).name, 'core')
            self.assertEqual(info['cwd'], info['meipass'])
            self.assertEqual(Path(info['exe']), exe)
            self.assertEqual(info['asset'], 'asset-ok')
            self.assertEqual(Path(info['meipass']).parent.parent, self.temp)
            self.assert_cleaned()


if __name__ == '__main__':
    unittest.main()