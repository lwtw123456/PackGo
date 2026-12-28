"""Serial PackGo wall-clock benchmarks. See docs/BENCHMARK.md for setup."""
import argparse
import csv
import ctypes
from ctypes import wintypes
from contextlib import contextmanager
import shutil
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'build/bench'
PACKER = ROOT / 'build/x64/bin/packgo_pack.exe'
ENTRY = {'LabelImg': 'labelImg.labelImg', 'img2pdf': 'img2pdf', 'HTTPie': 'httpie.__main__'}
PROJECTS = ['Umi-OCR', *ENTRY]


def window_titles(pid):
    user = ctypes.WinDLL('user32')
    titles = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(handle, param):
        hwnd = wintypes.HWND(handle)
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(hwnd):
            text = ctypes.create_unicode_buffer(512)
            user.GetWindowTextW(hwnd, text, len(text))
            if text.value:
                titles.append(text.value)
        return True

    user.EnumWindows(visit, 0)
    return titles


def smoke(exe, name, work, log):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'PACKGO', 'QT_', 'QML'))}
    env['PATH'] = os.environ['SystemRoot'] + r'\System32;' + os.environ['SystemRoot']
    env.update(HOME=str(work), USERPROFILE=str(work), HTTPIE_CONFIG_DIR=str(work / 'httpie-config'))
    if name in ('HTTPie', 'img2pdf'):
        args = ['--offline', '--ignore-stdin', 'GET', 'https://example.org/packgo']
        if name == 'img2pdf':
            from PIL import Image
            image = work / 'test.png'
            Image.new('RGB', (100, 100), 'red').save(image)
            args = [str(image), '-o', str(work / 'result.pdf')]
        run = subprocess.run([exe, *args], env=env, cwd=work, capture_output=True, timeout=30)
        log.write(run.stdout + run.stderr)
        if run.returncode:
            raise RuntimeError('app exit %s' % run.returncode)
        if name == 'HTTPie' and b'GET /packgo HTTP/' in run.stdout:
            return 'offline GET'
        if name == 'img2pdf' and (work / 'result.pdf').read_bytes().startswith(b'%PDF-'):
            return 'PNG to PDF'
        raise RuntimeError('unexpected command output')
    with subprocess.Popen([exe], cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log) as proc:
        try:
            expected = 'Umi-OCR v2.1.5' if name == 'Umi-OCR' else 'labelImg'
            deadline = time.monotonic() + 30
            titles = []
            while proc.poll() is None and time.monotonic() < deadline:
                titles = window_titles(proc.pid)
                if any('Warning' in title or 'Error' in title for title in titles):
                    raise RuntimeError('startup dialog: %r' % titles)
                if expected in titles:
                    time.sleep(1)
                    if expected in window_titles(proc.pid):
                        return 'visible: ' + repr(titles)
                time.sleep(.15)
            raise RuntimeError('no main window: %r exit=%s' % (titles, proc.poll()))
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(10)


@contextmanager
def workspace():
    # Windows may briefly keep mapped DLLs locked after the child exits.
    path = Path(tempfile.mkdtemp(dir=BASE, prefix='run-')).resolve()
    if path.parent != BASE.resolve() or not path.name.startswith('run-'):
        raise RuntimeError('unexpected temporary path')
    try:
        yield path
    finally:
        for attempt in range(20):
            try:
                shutil.rmtree(path)
                break
            except OSError:
                if attempt == 19:
                    raise
                time.sleep(.25)


QT = {'Umi-OCR': '--pyside2-minimal', 'LabelImg': '--pyqt5-minimal'}
PROFILES = ['full', 'trim', 'strip', 'runtime', 'qt', 'cli-no-tk']


def options(name, profile):
    if profile == 'cli-no-tk':
        return ['--strip', '--runtime-dlls=-tkinter']
    flags = []
    if profile in ('strip', 'trim'):
        flags.append('--strip')
    if profile in ('qt', 'trim') and name in QT:
        flags.append(QT[name])
    if profile in ('runtime', 'trim'):
        flags.append('--runtime-dlls')
    return flags


def run(name, profile, index, umi, out):
    env = dict(os.environ, PYTHONUSERBASE=str(BASE / 'deps'), PYTHONUTF8='1')
    with workspace() as work:
        dest = work / 'app'
        extra = []
        if name == 'Umi-OCR':
            script = umi / 'main.py'
            extra = ['--assets', 'qt_res,i18n,about.json,py_src']
        else:
            script = work / 'entry.py'
            # The installed LabelImg package hides Qt imports from the entry scanner.
            hint = 'from PyQt5 import QtCore, QtGui, QtWidgets\n' if name == 'LabelImg' else ''
            script.write_text(hint + 'from %s import main\nif __name__ == "__main__":\n    raise SystemExit(main())\n' % ENTRY[name], encoding='utf-8')
        cmd = [PACKER, script, '--python', sys.executable, '--out', dest, '--name', name, *extra]
        flags = options(name, profile)
        cmd.extend(flags)
        logfile = out / ('%s-%s-%d.log' % (name, profile, index))
        with logfile.open('wb') as log:
            log.write((subprocess.list2cmdline(list(map(str, cmd))) + '\n').encode())
            log.flush()
            start = time.perf_counter()
            result = subprocess.run(cmd, cwd=work, env=env, stdout=log, stderr=log, timeout=300)
            seconds = time.perf_counter() - start
            result.check_returncode()
            files = [p for p in dest.rglob('*') if p.is_file()]
            size = sum(p.stat().st_size for p in files)
            exe = dest / (name + '.exe')
            if not exe.is_file() or not (dest / 'core/main.py').is_file():
                raise RuntimeError('incomplete package')
            if name == 'Umi-OCR':
                for rel in ('qt_res/qml/Main.qml', 'py_src/imports/umi_log.py', 'about.json'):
                    if not (dest / 'core' / rel).is_file():
                        raise RuntimeError('missing: ' + rel)
            text = logfile.read_text(encoding='utf-8', errors='replace')
            if QT.get(name) in flags and QT[name][2:] + ':' not in text:
                raise RuntimeError('Qt trimming did not run: ' + str(logfile))
            if profile == 'cli-no-tk' and any(p.name.lower() in ('_tkinter.pyd', 'tcl') for p in dest.rglob('*')):
                raise RuntimeError('unexpected Tk resources')
            if any(f.startswith('--runtime-dlls') for f in flags) and 'runtime DLL closure (' not in text:
                raise RuntimeError('missing runtime DLL closure')
            if '--strip' in flags and any(part.endswith('.dist-info') for p in files for part in p.parts):
                raise RuntimeError('unstripped metadata')
            verified = smoke(exe, name, work, log)
        return [name, profile, index, round(seconds, 4), len(files), size, verified, ' '.join(flags)]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--umi', type=Path, default=BASE / 'source/UmiOCR-data')
    ap.add_argument('--projects', nargs='+', choices=PROJECTS, default=PROJECTS)
    ap.add_argument('--profiles', nargs='+', choices=PROFILES, default=['full', 'trim'])
    ap.add_argument('--runs', type=int, default=5)
    ap.add_argument('--out', type=Path, default=ROOT / 'matrix-results/speed')
    args = ap.parse_args()
    if args.runs < 1:
        ap.error('--runs must be positive')
    args.out.mkdir(parents=True, exist_ok=True)
    BASE.mkdir(parents=True, exist_ok=True)
    timings = {(name, profile): [] for name in args.projects for profile in args.profiles
               if (profile != 'qt' or name in QT) and (profile != 'cli-no-tk' or name == 'img2pdf')}
    if not timings:
        ap.error('no applicable profiles selected')
    with (args.out / 'timings.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['project', 'profile', 'round_zero_is_warmup', 'seconds', 'files', 'bytes', 'verification', 'flags'])
        for index in range(args.runs + 1):
            for name, profile in timings:
                row = run(name, profile, index, args.umi.resolve(), args.out)
                print(*row, flush=True)
                writer.writerow(row)
                f.flush()
                if index:
                    timings[name, profile].append(row[3])
    for name, values in timings.items():
        print(name, 'median', statistics.median(values), 'min', min(values), 'max', max(values))


if __name__ == '__main__':
    main()
