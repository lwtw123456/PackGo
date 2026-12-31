"""Integration tests for runtime configuration repair and failure reporting."""

import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKER = ROOT / 'build' / 'x64' / 'bin' / 'packgo_pack.exe'


@unittest.skipUnless(sys.platform == 'win32' and PACKER.is_file() and
                     (PACKER.parent / 'PackGo.exe').is_file(),
                     'PackGo x64 build not available')
class RuntimePthTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.script = self.root / 'app.py'
        self.script.write_text('print("PTH_OK", flush=True)\n', encoding='utf-8')
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(('PACKGO_', 'PYTHON'))}
        self.env['PYTHONNOUSERSITE'] = '1'

    def pack(self):
        out = self.root / 'out'
        result = subprocess.run(
            [str(PACKER), str(self.script), '--python', sys.executable,
             '--out', str(out), '--name', 'Probe', '--strip',
             '--runtime-dlls'],
            cwd=self.root, env=self.env, capture_output=True, timeout=180)
        self.assertEqual(result.returncode, 0,
                         (result.stdout + result.stderr).decode('utf-8', 'replace'))
        return out

    def run_exe(self, exe):
        return subprocess.run([str(exe)], cwd=self.root, env=self.env,
                              capture_output=True, timeout=60)

    def test_runtime_pth_repair_and_failure_reporting(self):
        out = self.pack()
        exe = out / 'Probe.exe'
        pth_files = list((out / 'core' / '.runtime').glob('python*._pth'))
        self.assertEqual(len(pth_files), 1, pth_files)
        pth = pth_files[0]

        run = self.run_exe(exe)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn(b'PTH_OK', run.stdout)

        pth.write_text('broken\r\n', encoding='utf-8')
        run = self.run_exe(exe)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn(b'PTH_OK', run.stdout)
        repaired = pth.read_text(encoding='utf-8')
        self.assertNotIn('broken', repaired)
        self.assertIn('..\\site-packages', repaired)

        pth.write_text('broken\r\n', encoding='utf-8')
        os.chmod(pth, stat.S_IREAD)
        self.addCleanup(
            lambda: os.chmod(pth, stat.S_IWRITE | stat.S_IREAD) if pth.exists() else None)
        try:
            run = self.run_exe(exe)
            self.assertEqual(run.returncode, 1, run.stdout)
            stderr = run.stderr.decode('utf-8', 'replace')
            self.assertIn('无法更新运行时配置文件', stderr)
            self.assertIn(str(pth), stderr)
            self.assertFalse(Path(str(pth) + '.packgo-tmp').exists())
        finally:
            os.chmod(pth, stat.S_IWRITE | stat.S_IREAD)

        pth.unlink()
        run = self.run_exe(exe)
        self.assertEqual(run.returncode, 1, run.stdout)
        stderr = run.stderr.decode('utf-8', 'replace')
        self.assertIn('运行环境缺少运行时配置文件', stderr)
        self.assertIn('python', stderr)
        self.assertIn('._pth', stderr)


if __name__ == '__main__':
    unittest.main()
