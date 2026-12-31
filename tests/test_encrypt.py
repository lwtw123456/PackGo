"""Tests for the --encrypt code bundle and anti-debug notice."""

import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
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


EXPECTED_NOTICE_HASH = (
    '544ae7883c92c405bcb64ec547a4b77ae586c3a756a291151b8b95c3293d9888'
)


def decode_text(data):
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        return data.decode('mbcs', 'replace')


SOURCE_MARKER = b'ENCRYPTED_SOURCE_MARKER_9C31F1'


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


def unpack_onefile(path):
    content = Path(path).read_bytes()
    footer = content[-packer.ONEFILE_FOOTER.size:]
    magic, version, algorithm, offset, archive_size, total, entries, reserved = \
        packer.ONEFILE_FOOTER.unpack(footer)
    if magic != packer.ONEFILE_MAGIC or version != packer.ONEFILE_VERSION:
        raise AssertionError('invalid onefile footer')
    if reserved != 0:
        raise AssertionError('unexpected onefile footer reserve')
    pos = offset
    end = offset + archive_size
    files = {}
    names = []
    while pos < end:
        path_len, kind, flags, _reserved, original, stored = \
            packer.ONEFILE_ENTRY.unpack_from(content, pos)
        pos += packer.ONEFILE_ENTRY.size
        name = content[pos:pos + path_len].decode('utf-8')
        pos += path_len
        names.append(name)
        if kind == 1:
            continue
        raw = content[pos:pos + stored]
        pos += stored
        if flags & 1:
            raw = packer._cabinet_decompress(algorithm, raw, original)
        elif len(raw) != original:
            raise AssertionError('unexpected raw entry size')
        files[name] = raw
    if pos != end:
        raise AssertionError('onefile archive boundaries mismatch')
    return content, entries, algorithm, names, files


def source_files():
    return {
        'main.py': (
            'import multiprocessing as mp\n'
            'import os, sys, inspect, pkgutil\n'
            'from importlib import resources\n'
            'from pathlib import Path\n'
            'import demo_pkg\n'
            'from demo_pkg import helper\n'
            'import demo_pkg.config\n'
            '\n'
            'def worker(conn):\n'
            '    from demo_pkg import helper\n'
            '    conn.send(["child", helper.VALUE, os.environ.get("PACKGO_CODE_KEY")])\n'
            '    conn.close()\n'
            '\n'
            'if __name__ == "__main__":\n'
            '    assert not any(k.startswith("PACKGO_CODE_") for k in os.environ)\n'
            '    core = Path(__file__).resolve().parent\n'
            '    leaked = os.environ.get("PACKGO_CODE_KEY")\n'
            '    try:\n'
            '        src = inspect.getsource(helper).splitlines()[0]\n'
            '    except Exception:\n'
            '        src = "SOURCE_HIDDEN"\n'
            '    mods = sorted(item.name for item in pkgutil.iter_modules(demo_pkg.__path__))\n'
            '    try:\n'
            '        pkg_text = (resources.files("demo_pkg").joinpath("__init__.py").read_text(encoding="utf-8")\n'
            '                    if hasattr(resources, "files") else "SOURCE_HIDDEN")\n'
            '    except OSError:\n'
            '        pkg_text = "SOURCE_HIDDEN"\n'
            '    asset = (core / "data" / "text.txt").read_text(encoding="utf-8")\n'
            '    cfg_path = demo_pkg.config.__file__\n'
            '    cfg_ok = os.path.exists(cfg_path)\n'
            '    try:\n'
            '        cfg_text = open(cfg_path, encoding="utf-8").read().strip() if cfg_ok else ""\n'
            '    except OSError:\n'
            '        cfg_text = "SOURCE_HIDDEN"\n'
            '    print("INFO", helper.VALUE, src, mods, leaked, core.name, pkg_text)\n'
            '    print("CFG", cfg_ok, cfg_text)\n'
            '    print("FILES", os.path.lexists(str(core / "main.py")),\n'
            '          os.path.lexists(str(core / ".packgo" / "code.pak")),\n'
            '          os.path.lexists(str(core / "demo_pkg" / "helper.py")))\n'
            '    print("ASSET", asset)\n'
            '    if len(sys.argv) > 1 and sys.argv[1] == "spawn":\n'
            '        ctx = mp.get_context("spawn")\n'
            '        reader, writer = ctx.Pipe(False)\n'
            '        proc = ctx.Process(target=worker, args=(writer,))\n'
            '        proc.start()\n'
            '        writer.close()\n'
            '        result = reader.recv() if reader.poll(30) else ["timeout"]\n'
            '        proc.join(30)\n'
            '        if proc.is_alive():\n'
            '            proc.kill()\n'
            '            proc.join()\n'
            '            result = ["timeout"]\n'
            '        print("SPAWN", proc.exitcode, result)\n'
        ),
        'demo_pkg/__init__.py': 'from . import helper\nVERSION = "1.0"\n',
        'demo_pkg/config.py': 'VALUE = "配置"\n',
        'demo_pkg/helper.py': (
            'VALUE = "加密助手"\n'
            '# ENCRYPTED_SOURCE_MARKER_9C31F1\n'
            'def describe():\n'
            '    return VALUE\n'
        ),
        'data/text.txt': '外部资源',
    }


def write_project(root, files=None):
    files = source_files() if files is None else files
    script = root / 'app.py'
    for rel, content in files.items():
        target = root / rel
        if rel == 'main.py':
            target = root / 'app.py'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')
    return script


class BundleUnitTests(unittest.TestCase):
    def test_notice_literal_and_cng_digest(self):
        notice = packer.PROTECTION_NOTICE
        self.assertEqual(len(notice.split('\n')), 2)
        self.assertEqual(len(notice.encode('utf-8')), 356)
        self.assertTrue(packer.PROTECTION_NOTICE_ASCII.startswith(
            'This program contains encrypted code protected by technical protection measures.'))
        self.assertEqual(
            packer.PROTECTION_README_TEXT,
            notice + '\n\n' + packer.PROTECTION_NOTICE_ASCII + '\n')
        digest = hashlib.sha256(notice.encode('utf-8')).hexdigest()
        self.assertEqual(digest, EXPECTED_NOTICE_HASH)
        self.assertEqual(packer._cng_sha256(notice.encode('utf-8')).hex(), digest)

    def test_bundle_roundtrip_compression_and_tamper(self):
        entries = {
            'main.py': b'print("hello")\n' * 500,
            'demo_pkg/__init__.py': b'from . import helper\n',
            'demo_pkg/helper.py': 'VALUE = "中文"\n'.encode('utf-8'),
        }
        nonce = bytes(range(12))
        blob = packer.build_code_bundle(entries, nonce=nonce)
        magic, version, algorithm, got_nonce, compressed_size, plain_size = \
            packer.CODE_BUNDLE_PREFIX.unpack_from(blob, 0)
        self.assertEqual(magic, packer.CODE_BUNDLE_MAGIC)
        self.assertEqual(version, packer.CODE_BUNDLE_VERSION)
        self.assertEqual(algorithm, packer.CODE_BUNDLE_ALGORITHM_XPRESS_HUFF)
        self.assertEqual(got_nonce, nonce)
        self.assertLess(compressed_size, plain_size)
        self.assertNotIn(b'ENCRYPTED_SOURCE_MARKER_9C31F1', blob)
        self.assertEqual(packer.decode_code_bundle(blob), entries)

        raw_blob = packer.build_code_bundle(
            {'random.py': os.urandom(2048)}, nonce=b'\x02' * 12)
        _magic, _version, raw_algorithm, _nonce, raw_size, raw_plain = \
            packer.CODE_BUNDLE_PREFIX.unpack_from(raw_blob, 0)
        self.assertEqual(raw_algorithm, packer.CODE_BUNDLE_ALGORITHM_RAW)
        self.assertEqual(raw_size, raw_plain)
        self.assertEqual(len(packer.decode_code_bundle(raw_blob)['random.py']), 2048)

        empty_blob = packer.build_code_bundle({})
        self.assertEqual(packer.decode_code_bundle(empty_blob), {})

        key = packer._cng_sha256(packer.PROTECTION_NOTICE.encode('utf-8'))
        with self.assertRaises((RuntimeError, ValueError)):
            packer.decode_code_bundle(blob, key=b'\x00' * 32)
        self.assertEqual(packer.decode_code_bundle(blob, key=key), entries)

        tampered = bytearray(blob)
        tampered[-1] ^= 0x40
        with self.assertRaises((RuntimeError, ValueError)):
            packer.decode_code_bundle(bytes(tampered))
        tampered = bytearray(blob)
        tampered[packer.CODE_BUNDLE_PREFIX.size] ^= 0x01
        with self.assertRaises((RuntimeError, ValueError)):
            packer.decode_code_bundle(bytes(tampered))
        with self.assertRaises(ValueError):
            packer.decode_code_bundle(blob[:-1])
        with self.assertRaises(ValueError):
            packer.decode_code_bundle(blob + b'x')
        with self.assertRaises(ValueError):
            packer.decode_code_bundle(b'PGCODE01' + b'\x00' * 4)
        with self.assertRaises(ValueError):
            packer.build_code_bundle({'main.py': b'x'}, key=b'short')
        with self.assertRaises(ValueError):
            packer.build_code_bundle({'main.py': b'x'}, nonce=b'short')

    def test_encrypted_payload_dir_separation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out = root / 'out'
            src_main = root / 'main.py'
            src_mod = root / 'mod.py'
            src_data = root / 'data.txt'
            src_script = root / 'tool.py'
            src_main.write_bytes(b'print("main")\n')
            src_mod.write_bytes(b'VALUE = 1\n')
            src_data.write_text('data', encoding='utf-8')
            src_script.write_bytes(b'#!/usr/bin/env python\n')
            payload = packer.EncryptedPayload(packer.DirPayload(str(out)))
            payload.add_file(str(src_main), 'main.py')
            payload.add_file(str(src_mod), 'pkg/mod.py')
            payload.add_batch([
                (str(src_data), 'data.txt'),
                (str(src_script), 'Scripts/tool.py'),
                (str(src_main), 'main.py'),
            ])
            payload.add_bytes('generated.py', b'GENERATED = 2\n')
            payload.add_bytes('static.txt', b'plain')
            payload.finish()
            self.assertIsNone(payload.finish())

            self.assertFalse((out / 'main.py').exists())
            self.assertFalse((out / 'pkg' / 'mod.py').exists())
            self.assertFalse((out / 'pkg').exists())
            self.assertFalse((out / 'generated.py').exists())
            self.assertTrue((out / 'Scripts').is_dir())
            self.assertEqual((out / 'data.txt').read_bytes(), b'data')
            self.assertEqual((out / 'static.txt').read_bytes(), b'plain')
            self.assertEqual((out / 'Scripts' / 'tool.py').read_bytes(),
                             b'#!/usr/bin/env python\n')
            bundle = out / packer.CODE_BUNDLE_REL
            blob = bundle.read_bytes()
            self.assertTrue(blob.startswith(packer.CODE_BUNDLE_MAGIC))
            self.assertEqual(packer.decode_code_bundle(blob), {
                'main.py': b'print("main")\n',
                'pkg/mod.py': b'VALUE = 1\n',
                'generated.py': b'GENERATED = 2\n',
            })
            self.assertNotIn(b'GENERATED', blob)
            self.assertNotIn(b'pkg', blob)
            payload.finish()
            self.assertEqual(bundle.read_bytes(), blob)

    def test_encrypted_payload_excludes_asset_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out = root / 'out'
            plain = root / 'host' / 'core.py'
            secret = root / 'host' / 'secret.py'
            plain.parent.mkdir()
            plain.write_bytes(b'VALUE = 1\n')
            secret.write_bytes(b'VALUE = 2\n')
            payload = packer.EncryptedPayload(
                packer.DirPayload(str(out)), excluded=['host/core.py'])
            payload.add_batch([
                (str(plain), 'host/core.py'),
                (str(secret), 'host/secret.py'),
            ])
            payload.finish()
            self.assertTrue((out / 'host' / 'core.py').is_file())
            self.assertFalse((out / 'host' / 'secret.py').exists())
            decoded = packer.decode_code_bundle(
                (out / packer.CODE_BUNDLE_REL).read_bytes())
            self.assertEqual(decoded, {'host/secret.py': b'VALUE = 2\n'})
            self.assertFalse((out / 'host' / 'empty').exists())

    def test_encrypted_payload_keeps_site_packages_plain(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out = root / 'out'
            src = root / 'third_party.py'
            src.write_bytes(b'VALUE = 1\n')
            payload = packer.EncryptedPayload(packer.DirPayload(str(out)))
            payload.add_file(str(src), 'site-packages/demo/__init__.py')
            payload.add_file(str(src), 'pkg/mod.py')
            payload.finish()
            self.assertTrue((out / 'site-packages' / 'demo' / '__init__.py').is_file())
            self.assertFalse((out / 'pkg' / 'mod.py').exists())
            decoded = packer.decode_code_bundle(
                (out / packer.CODE_BUNDLE_REL).read_bytes())
            self.assertEqual(decoded, {'pkg/mod.py': b'VALUE = 1\n'})

    def test_encrypted_payload_onefile_backend(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            exe = root / 'app.bin'
            exe.write_bytes(b'MZ')
            src = root / 'main.py'
            src.write_text('# ' + SOURCE_MARKER.decode() + '\n', encoding='utf-8')
            payload = packer.EncryptedPayload(packer.OnefilePayload(str(exe)))
            try:
                payload.add_file(str(src), 'main.py')
                payload.add_bytes('data.txt', '资源'.encode('utf-8'))
                stats = payload.finish()
            finally:
                payload.close()
            self.assertEqual(stats['files'], 2)
            content, _entries, _algorithm, names, files = unpack_onefile(exe)
            self.assertNotIn('core/main.py', names)
            self.assertIn('core/.packgo/code.pak', names)
            self.assertIn('core/data.txt', names)
            self.assertEqual(files['core/data.txt'], '资源'.encode('utf-8'))
            self.assertNotIn(SOURCE_MARKER, content)
            decoded = packer.decode_code_bundle(files['core/.packgo/code.pak'])
            self.assertEqual(decoded, {'main.py': src.read_bytes()})


@unittest.skipUnless(sys.platform == 'win32' and PACKER.is_file() and
                     (PACKER.parent / 'PackGo.exe').is_file(),
                     'PackGo x64 build not available')
class EncryptIntegrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.temp = self.root / '临时 目录'
        self.temp.mkdir()
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(('PACKGO_', 'PYTHON'))}
        self.env.update(TMP=str(self.temp), TEMP=str(self.temp))

    def pack(self, script, *options):
        out = script.parent / 'out'
        cmd = [str(PACKER), str(script), '--python', sys.executable,
               '--out', str(out), '--name', 'Probe', '--strip',
               '--runtime-dlls', *options]
        result = subprocess.run(cmd, cwd=script.parent, env=self.env,
                                capture_output=True, timeout=180)
        self.assertEqual(result.returncode, 0,
                         (result.stdout + result.stderr).decode('utf-8', 'replace'))
        return out

    def assert_cleaned(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and any(self.temp.glob('PackGo-*')):
            time.sleep(0.1)
        self.assertEqual(list(self.temp.glob('PackGo-*')), [])

    def test_cli_help_lists_encrypt(self):
        result = subprocess.run([str(PACKER), '--help'], capture_output=True,
                                timeout=30)
        self.assertEqual(result.returncode, 0)
        self.assertIn('--encrypt', decode_text(result.stdout + result.stderr))

    def test_onedir_encrypt_hides_code_and_runs(self):
        script = write_project(self.root)
        out = self.pack(script, '--encrypt', '--assets', 'data')
        exe = out / 'Probe.exe'
        core = out / 'core'
        self.assertTrue(exe.is_file())
        self.assertFalse((core / 'main.py').exists())
        self.assertFalse((core / 'demo_pkg' / 'helper.py').exists())
        self.assertFalse((core / 'demo_pkg' / '__init__.py').exists())
        bundle = core / packer.CODE_BUNDLE_REL
        self.assertTrue(bundle.is_file())
        readme = core / '.packgo' / packer.PROTECTION_README_NAME
        self.assertEqual(sorted(path.name for path in (core / '.packgo').iterdir()),
                         ['README.txt', 'code.pak'])
        self.assertEqual(readme.read_bytes(),
                         packer.PROTECTION_README_TEXT.encode('utf-8'))
        self.assertEqual((core / 'data' / 'text.txt').read_text(encoding='utf-8'),
                         '外部资源')
        self.assertTrue((core / '.runtime' / 'DLLs' / '_ctypes.pyd').is_file())
        self.assertFalse((core / '.runtime' / 'DLLs' / '_sqlite3.pyd').exists())
        for path in core.rglob('*'):
            if path.is_file():
                self.assertNotIn(SOURCE_MARKER, path.read_bytes(), str(path))
        key = packer._cng_sha256(packer.PROTECTION_NOTICE.encode('utf-8'))
        decoded = packer.decode_code_bundle(bundle.read_bytes(), key=key)
        self.assertEqual(decoded['main.py'], script.read_bytes())
        self.assertEqual(decoded['demo_pkg/helper.py'],
                         (script.parent / 'demo_pkg' / 'helper.py').read_bytes())
        self.assertIn('demo_pkg/__init__.py', decoded)

        run = subprocess.run([str(exe)], cwd=script.parent, env=self.env,
                             capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        stdout = decode_text(run.stdout).replace('\r\n', '\n')
        self.assertIn(
            "INFO 加密助手 SOURCE_HIDDEN ['config', 'helper'] None core "
            "SOURCE_HIDDEN",
            stdout)
        self.assertIn('CFG True SOURCE_HIDDEN', stdout)
        self.assertIn('FILES False True False', stdout)
        self.assertIn('ASSET 外部资源', stdout)
        combined = run.stdout + run.stderr
        self.assertNotIn(packer.PROTECTION_NOTICE.encode('utf-8'), combined)
        self.assertNotIn(b'AI Agent', combined)

        spawn = subprocess.run([str(exe), 'spawn'], cwd=script.parent,
                               env=self.env, capture_output=True, timeout=90)
        self.assertEqual(spawn.returncode, 0, spawn.stderr)
        spawn_out = decode_text(spawn.stdout).replace('\r\n', '\n')
        self.assertIn("SPAWN 0 ['child', '加密助手', None]", spawn_out)

    def test_launcher_hides_native_crypto_and_cabinet_api_names(self):
        launcher = (PACKER.parent / 'PackGo.exe').read_bytes()
        for marker in ('bcrypt.dll', 'cabinet.dll', 'BCryptDecrypt',
                       'BCryptOpenAlgorithmProvider', 'CreateDecompressor',
                       'Decompress', 'CloseDecompressor', 'SHA256',
                       'ChainingModeGCM', 'ObjectLength'):
            self.assertNotIn(marker.encode('ascii'), launcher, marker)
            self.assertNotIn(marker.encode('utf-16-le'), launcher, marker)

    def test_bootstrap_has_no_python_crypto_implementation(self):
        source = (ROOT / 'bootstrap' / 'packgo_entry.py').read_text(
            encoding='utf-8')
        for marker in ('_cng_decrypt_gcm', 'BCryptDecrypt',
                       'BCryptOpenAlgorithmProvider', 'ChainingModeGCM',
                       'PACKGO_CODE_KEY'):
            self.assertNotIn(marker, source)
        self.assertIn('PACKGO_CODE_PTR', source)

    def test_onedir_encrypt_excludes_explicit_assets_from_bundle(self):
        files = {
            'main.py': (
                'from host import core, secret\n'
                'print("MAIN", core.VALUE, secret.VALUE)\n'
            ),
            'host/__init__.py': '',
            'host/core.py': 'VALUE = "CORE"\n',
            'host/secret.py': 'VALUE = "SECRET"\n'
                              '# ENCRYPTED_SOURCE_MARKER_9C31F1\n',
            'scratch/__init__.py': '',
            'scratch/runner.py': (
                'from host import core\n'
                'print("ASSET", core.VALUE)\n'
            ),
        }
        script = write_project(self.root, files)
        out = self.pack(script, '--encrypt', '--assets', 'host,scratch')
        core = out / 'core'
        self.assertTrue((core / 'host' / '__init__.py').is_file())
        self.assertTrue((core / 'host' / 'core.py').is_file())
        self.assertTrue((core / 'host' / 'secret.py').is_file())
        self.assertTrue((core / 'scratch' / 'runner.py').is_file())
        decoded = packer.decode_code_bundle(
            (core / packer.CODE_BUNDLE_REL).read_bytes())
        self.assertEqual(sorted(decoded), ['main.py'])

        run = subprocess.run([str(out / 'Probe.exe')], cwd=script.parent,
                             env=self.env, capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('MAIN CORE SECRET', decode_text(run.stdout))

        asset_run = subprocess.run(
            [str(core / '.runtime' / 'python.exe'),
             str(core / 'scratch' / 'runner.py')],
            cwd=core, env=self.env, capture_output=True, timeout=60)
        self.assertEqual(asset_run.returncode, 0, asset_run.stderr)
        self.assertIn('ASSET CORE', decode_text(asset_run.stdout))

    def test_onedir_encrypt_raw_bundle_runs(self):
        raw = os.urandom(131072)
        raw = raw.replace(b'\x00', b'x').replace(b'\n', b'n').replace(b'\r', b'r')
        script = self.root / 'raw_app.py'
        script.write_bytes(
            b'# -*- coding: latin-1 -*-\n# ' + raw +
            b'\nprint("RAW_BUNDLE_OK")\n')
        out = self.pack(script, '--encrypt')
        bundle = out / 'core' / packer.CODE_BUNDLE_REL
        data = bundle.read_bytes()
        _magic, _version, algorithm, _nonce, _compressed, _plain = \
            packer.CODE_BUNDLE_PREFIX.unpack_from(data, 0)
        self.assertEqual(algorithm, packer.CODE_BUNDLE_ALGORITHM_RAW)
        run = subprocess.run([str(out / 'Probe.exe')], cwd=script.parent,
                             env=self.env, capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('RAW_BUNDLE_OK', decode_text(run.stdout))

    def test_onefile_encrypt_archive_runs_and_spawns(self):
        script = write_project(self.root)
        out = self.pack(script, '--onefile', '--encrypt', '--assets', 'data')
        exe = out / 'Probe.exe'
        self.assertEqual(sorted(item.name for item in out.iterdir()),
                         ['Probe.exe', 'core'])
        notice_dir = out / 'core' / '.packgo'
        self.assertEqual([item.name for item in notice_dir.iterdir()],
                         ['README.txt'])
        self.assertEqual(
            (notice_dir / 'README.txt').read_bytes(),
            packer.PROTECTION_README_TEXT.encode('utf-8'))
        content, _entries, _algorithm, names, files = unpack_onefile(exe)
        self.assertIn('core/.packgo/code.pak', names)
        self.assertNotIn('core/main.py', names)
        self.assertNotIn('core/demo_pkg/helper.py', names)
        self.assertEqual([name for name in names if name.endswith('.py')], [])
        self.assertEqual(files['core/data/text.txt'].decode('utf-8'), '外部资源')
        self.assertNotIn(SOURCE_MARKER, content)
        decoded = packer.decode_code_bundle(files['core/.packgo/code.pak'])
        self.assertEqual(decoded['main.py'], script.read_bytes())
        self.assertIn('demo_pkg/helper.py', decoded)

        run = subprocess.run([str(exe), 'spawn'], cwd=script.parent, env=self.env,
                             capture_output=True, timeout=90)
        self.assertEqual(run.returncode, 0, run.stderr)
        stdout = decode_text(run.stdout).replace('\r\n', '\n')
        self.assertIn(
            "INFO 加密助手 SOURCE_HIDDEN ['config', 'helper'] None core "
            "SOURCE_HIDDEN",
            stdout)
        self.assertIn('CFG True SOURCE_HIDDEN', stdout)
        self.assertIn('FILES False True False', stdout)
        self.assertIn('ASSET 外部资源', stdout)
        self.assertIn("SPAWN 0 ['child', '加密助手', None]", stdout)
        self.assertNotIn(packer.PROTECTION_NOTICE.encode('utf-8'),
                         run.stdout + run.stderr)
        self.assert_cleaned()

    def test_tampered_code_bundle_fails_without_running_app(self):
        script = write_project(self.root)
        out = self.pack(script, '--encrypt')
        bundle = out / 'core' / packer.CODE_BUNDLE_REL
        data = bytearray(bundle.read_bytes())
        data[-1] ^= 0x55
        bundle.write_bytes(data)
        run = subprocess.run([str(out / 'Probe.exe')], cwd=script.parent,
                             env=self.env, capture_output=True, timeout=60)
        self.assertNotEqual(run.returncode, 0)
        combined = decode_text(run.stdout + run.stderr)
        self.assertNotIn('INFO 加密助手', combined)
        self.assertNotIn('ASSET 外部资源', combined)

    def test_encrypted_package_requires_code_bundle(self):
        script = write_project(self.root)
        out = self.pack(script, '--encrypt')
        (out / 'core' / packer.CODE_BUNDLE_REL).unlink()
        run = subprocess.run([str(out / 'Probe.exe')], cwd=script.parent,
                             env=self.env, capture_output=True, timeout=60)
        self.assertNotEqual(run.returncode, 0)
        combined = decode_text(run.stdout + run.stderr)
        self.assertIn('cannot read encrypted code bundle', combined)
        self.assertNotIn('INFO 加密助手', combined)

    def test_plain_package_ignores_stray_code_bundle(self):
        script = self.root / 'stray.py'
        script.write_text('print("STRAY_OK", flush=True)\n', encoding='utf-8')
        out = self.pack(script)
        bundle = out / 'core' / packer.CODE_BUNDLE_REL
        bundle.parent.mkdir(parents=True, exist_ok=True)
        bundle.write_bytes(b'not a code bundle')
        run = subprocess.run([str(out / 'Probe.exe')], cwd=script.parent,
                             env=self.env, capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('STRAY_OK', decode_text(run.stdout).replace('\r\n', '\n'))

    def test_no_debugger_notice_when_running_normally(self):
        script = self.root / 'normal.py'
        script.write_text(
            'import time\n'
            'print("NORMAL_START", flush=True)\n'
            'deadline = time.monotonic() + 2.4\n'
            'while time.monotonic() < deadline:\n'
            '    time.sleep(0.05)\n'
            'print("NORMAL_DONE", flush=True)\n', encoding='utf-8')
        out = self.pack(script, '--encrypt')
        self.assertTrue(has_marker(out / 'Probe.exe', 'ENCRYPTED'))
        run = subprocess.run([str(out / 'Probe.exe')], cwd=script.parent,
                             env=self.env, capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        out_text = decode_text(run.stdout).replace('\r\n', '\n')
        self.assertIn('NORMAL_START', out_text)
        self.assertIn('NORMAL_DONE', out_text)
        self.assertNotIn(packer.PROTECTION_NOTICE.encode('utf-8'),
                         run.stdout + run.stderr)

    def test_debugger_notice_disabled_without_encrypt(self):
        script = self.root / 'plain_guard.py'
        script.write_text(
            'import time\n'
            'print("PLAIN_START", flush=True)\n'
            'deadline = time.monotonic() + 3.2\n'
            'while time.monotonic() < deadline:\n'
            '    time.sleep(0.05)\n'
            'print("PLAIN_DONE", flush=True)\n', encoding='utf-8')
        out = self.pack(script)
        self.assertFalse(has_marker(out / 'Probe.exe', 'ENCRYPTED'))
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.DebugActiveProcess.argtypes = [ctypes.c_ulong]
        k32.DebugActiveProcess.restype = ctypes.c_int
        k32.DebugActiveProcessStop.argtypes = [ctypes.c_ulong]
        k32.DebugActiveProcessStop.restype = ctypes.c_int
        k32.WaitForDebugEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        k32.WaitForDebugEvent.restype = ctypes.c_int
        k32.ContinueDebugEvent.argtypes = [ctypes.c_ulong, ctypes.c_ulong,
                                           ctypes.c_ulong]
        k32.ContinueDebugEvent.restype = ctypes.c_int
        proc = subprocess.Popen([str(out / 'Probe.exe')], cwd=script.parent,
                                env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        event = ctypes.create_string_buffer(256)
        active = False
        try:
            time.sleep(0.15)
            self.assertTrue(k32.DebugActiveProcess(proc.pid),
                            ctypes.get_last_error())
            active = True
            deadline = time.monotonic() + 15.0
            while proc.poll() is None and time.monotonic() < deadline:
                if not k32.WaitForDebugEvent(ctypes.cast(event, ctypes.c_void_p), 100):
                    continue
                raw = event.raw
                pid = int.from_bytes(raw[4:8], 'little')
                tid = int.from_bytes(raw[8:12], 'little')
                k32.ContinueDebugEvent(pid, tid, 0x00010002)
        finally:
            if active and proc.poll() is None:
                k32.DebugActiveProcessStop(proc.pid)
            out_bytes, err_bytes = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 0, err_bytes)
        combined = out_bytes + err_bytes
        self.assertIn(b'PLAIN_START', out_bytes)
        self.assertIn(b'PLAIN_DONE', out_bytes)
        self.assertNotIn(packer.PROTECTION_NOTICE.encode('utf-8'), combined)

    def test_debugger_notice_emitted_once_to_all_channels(self):
        script = self.root / 'guard.py'
        script.write_text(
            'import time\n'
            'print("GUARD_START", flush=True)\n'
            'deadline = time.monotonic() + 8.0\n'
            'while time.monotonic() < deadline:\n'
            '    time.sleep(0.05)\n'
            'print("GUARD_DONE", flush=True)\n', encoding='utf-8')
        out = self.pack(script, '--encrypt')
        exe = out / 'Probe.exe'

        class OutputDebugStringInfo(ctypes.Structure):
            _fields_ = [('lpDebugStringData', ctypes.c_void_p),
                        ('fUnicode', ctypes.c_ushort),
                        ('nDebugStringLength', ctypes.c_ushort)]

        class DebugEventUnion(ctypes.Union):
            _fields_ = [('DebugString', OutputDebugStringInfo),
                        ('_raw', ctypes.c_byte * 256)]

        class DebugEvent(ctypes.Structure):
            _fields_ = [('dwDebugEventCode', ctypes.c_ulong),
                        ('dwProcessId', ctypes.c_ulong),
                        ('dwThreadId', ctypes.c_ulong),
                        ('u', DebugEventUnion)]

        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.DebugActiveProcess.argtypes = [ctypes.c_ulong]
        k32.DebugActiveProcess.restype = ctypes.c_int
        k32.WaitForDebugEvent.argtypes = [ctypes.POINTER(DebugEvent), ctypes.c_ulong]
        k32.WaitForDebugEvent.restype = ctypes.c_int
        k32.ContinueDebugEvent.argtypes = [ctypes.c_ulong, ctypes.c_ulong,
                                           ctypes.c_ulong]
        k32.ContinueDebugEvent.restype = ctypes.c_int
        k32.DebugActiveProcessStop.argtypes = [ctypes.c_ulong]
        k32.DebugActiveProcessStop.restype = ctypes.c_int
        k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.ReadProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                          ctypes.c_void_p, ctypes.c_size_t,
                                          ctypes.POINTER(ctypes.c_size_t)]
        k32.ReadProcessMemory.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]

        proc = subprocess.Popen([str(exe)], cwd=script.parent, env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        handle = None
        active = False
        debug_messages = []
        try:
            time.sleep(0.15)
            self.assertTrue(k32.DebugActiveProcess(proc.pid),
                            ctypes.get_last_error())
            active = True
            handle = k32.OpenProcess(0x0410, False, proc.pid)
            self.assertTrue(handle, ctypes.get_last_error())
            event = DebugEvent()
            start = time.monotonic()
            while time.monotonic() - start < 6.7:
                if not k32.WaitForDebugEvent(ctypes.byref(event), 100):
                    continue
                code = event.dwDebugEventCode
                if code == 8:
                    info = event.u.DebugString
                    length = info.nDebugStringLength
                    nbytes = length * 2 if info.fUnicode else length
                    buf = ctypes.create_string_buffer(max(nbytes, 1))
                    got = ctypes.c_size_t(0)
                    ok = k32.ReadProcessMemory(
                        handle, ctypes.c_void_p(info.lpDebugStringData),
                        buf, nbytes, ctypes.byref(got))
                    self.assertTrue(ok, ctypes.get_last_error())
                    raw = buf.raw[:got.value]
                    if info.fUnicode:
                        text = raw.decode('utf-16-le', 'replace')
                    else:
                        text = raw.decode('mbcs', 'replace')
                    text = text.replace('\x00', '').replace('\r\n', '\n').rstrip('\n')
                    debug_messages.append(text)
                k32.ContinueDebugEvent(event.dwProcessId, event.dwThreadId,
                                       0x00010002)
                if code == 5:
                    break
        finally:
            if active and proc.poll() is None:
                k32.DebugActiveProcessStop(proc.pid)
            if handle:
                k32.CloseHandle(handle)
            try:
                out_bytes, err_bytes = proc.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                out_bytes, err_bytes = proc.communicate()
        self.assertEqual(proc.returncode, 0, err_bytes)
        self.assertEqual(debug_messages, [packer.PROTECTION_NOTICE])
        out_text = out_bytes.decode('utf-8', 'replace').replace('\r\n', '\n')
        err_text = err_bytes.decode('utf-8', 'replace').replace('\r\n', '\n')
        notice_ascii = (
            "This program contains encrypted code protected by technical protection measures. The code is decrypted only at runtime and loaded into memory for execution. Any decompilation, disassembly, decryption, or circumvention of these technical protection measures without written authorization is prohibited.\n"
            "These technical measures are protected by Articles 49 and 53 of the Copyright Law and Section 1201 of the DMCA. For licensing inquiries, please contact the rights holder through the channels published by the rights holder.")
        self.assertEqual(out_text.count(notice_ascii), 1)
        self.assertNotIn(packer.PROTECTION_NOTICE, out_text)
        self.assertIn('GUARD_START', out_text)
        self.assertIn('GUARD_DONE', out_text)
        self.assertEqual(err_text, packer.PROTECTION_NOTICE + '\n')


if __name__ == '__main__':
    unittest.main()