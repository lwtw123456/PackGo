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
import struct
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'build/bench'
PACKER = ROOT / 'build/x64/bin/packgo_pack.exe'
ENTRY = {'LabelImg': 'labelImg.labelImg', 'img2pdf': 'img2pdf', 'HTTPie': 'httpie.__main__'}
PROJECTS = ['Umi-OCR', *ENTRY]
ONEFILE_METRICS = ['window_seconds', 'cli_seconds', 'peak_tree_rss', 'cleanup_seconds']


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


def onefile_child(parent, exe):
    # The window belongs to the application, not the launcher that cleans up.
    import psutil
    try:
        for child in psutil.Process(parent).children():
            if Path(child.exe()) == exe:
                return child
    except psutil.NoSuchProcess:
        pass
    return None


@contextmanager
def measure_process(proc, metrics):
    if metrics is None:
        yield
        return
    import psutil
    stop = threading.Event()

    def sample():
        try:
            parent = psutil.Process(proc.pid)
            while not stop.is_set():
                rss = 0
                for process in [parent, *parent.children(recursive=True)]:
                    try:
                        rss += process.memory_info().rss
                    except psutil.NoSuchProcess:
                        continue
                metrics['peak_tree_rss'] = max(metrics.get('peak_tree_rss', 0), rss)
                stop.wait(.05)
        except psutil.NoSuchProcess:
            pass

    thread = threading.Thread(target=sample)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def smoke(exe, name, work, log, onefile=False, metrics=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'PACKGO', 'QT_', 'QML'))}
    env['PATH'] = os.environ['SystemRoot'] + r'\System32;' + os.environ['SystemRoot']
    env.update(HOME=str(work), USERPROFILE=str(work), HTTPIE_CONFIG_DIR=str(work / 'httpie-config'))
    if onefile:
        temp = work / 'tmp'
        temp.mkdir()
        env.update(TEMP=str(temp), TMP=str(temp))
    if name in ('HTTPie', 'img2pdf'):
        if name == 'HTTPie':
            # --offline does not stop HTTPie's detached fetch_updates process.
            # It would re-extract the EXE and hold the first extraction as cwd.
            config = Path(env['HTTPIE_CONFIG_DIR'])
            config.mkdir(exist_ok=True)
            (config / 'config.json').write_text(
                '{"disable_update_warnings": true}\n', encoding='utf-8')
        args = ['--offline', '--ignore-stdin', 'GET', 'https://example.org/packgo']
        if name == 'img2pdf':
            from PIL import Image
            image = work / 'test.png'
            Image.new('RGB', (100, 100), 'red').save(image)
            args = [str(image), '-o', str(work / 'result.pdf')]
        start = time.perf_counter()
        with subprocess.Popen([exe, *args], env=env, cwd=work, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as proc, measure_process(proc, metrics):
            try:
                stdout, stderr = proc.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
            if metrics is not None:
                metrics['cli_seconds'] = round(time.perf_counter() - start, 4)
        log.write(stdout + stderr)
        if proc.returncode:
            raise RuntimeError('app exit %s' % proc.returncode)
        if name == 'HTTPie' and b'GET /packgo HTTP/' in stdout:
            return 'offline GET'
        if name == 'img2pdf' and (work / 'result.pdf').read_bytes().startswith(b'%PDF-'):
            return 'PNG to PDF'
        raise RuntimeError('unexpected command output')
    start = time.perf_counter()
    with subprocess.Popen([exe], cwd=work, env=env, stdin=subprocess.DEVNULL,
                          stdout=log, stderr=log) as proc, measure_process(proc, metrics):
        try:
            expected = 'Umi-OCR v2.1.5' if name == 'Umi-OCR' else 'labelImg'
            deadline = time.monotonic() + 30
            titles = []
            child = None
            while proc.poll() is None and time.monotonic() < deadline:
                if onefile and not child:
                    child = onefile_child(proc.pid, exe)
                    if not child:
                        time.sleep(.15)
                        continue
                pid = child.pid if child else proc.pid
                titles = window_titles(pid)
                if any('Warning' in title or 'Error' in title for title in titles):
                    raise RuntimeError('startup dialog: %r' % titles)
                if expected in titles:
                    if metrics is not None:
                        metrics['window_seconds'] = round(time.perf_counter() - start, 4)
                    time.sleep(1)
                    if expected in window_titles(pid):
                        return 'visible: ' + repr(titles)
                time.sleep(.15)
            raise RuntimeError('no main window: %r exit=%s' % (titles, proc.poll()))
        finally:
            if child:
                if child.is_running():
                    child.terminate()
                proc.wait(15)
            elif proc.poll() is None:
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


def archive_paths(exe):
    footer = struct.Struct('<8sIIQQQII')
    entry = struct.Struct('<IBBHQQ')
    with exe.open('rb') as stream:
        end = stream.seek(-footer.size, 2)
        magic, version, _, offset, size, _, count, _ = footer.unpack(stream.read(footer.size))
        if magic != b'PGONE001' or version != 1 or offset + size != end:
            raise RuntimeError('invalid onefile footer')
        stream.seek(offset)
        paths = set()
        for _ in range(count):
            length, _, _, _, _, stored = entry.unpack(stream.read(entry.size))
            paths.add(Path(stream.read(length).decode('utf-8')))
            stream.seek(stored, 1)
        if stream.tell() != end:
            raise RuntimeError('incorrect onefile entry count')
        return paths


def run(name, profile, index, umi, out, onefile=False):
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
        if onefile:
            flags.append('--onefile')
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
            if onefile and list(dest.iterdir()) != [exe]:
                raise RuntimeError('expected a standalone executable')
            paths = archive_paths(exe) if onefile else {p.relative_to(dest) for p in dest.rglob('*')}
            if not exe.is_file() or Path('core/main.py') not in paths:
                raise RuntimeError('incomplete package')
            if name == 'Umi-OCR':
                for rel in ('qt_res/qml/Main.qml', 'py_src/imports/umi_log.py', 'about.json'):
                    if Path('core', rel) not in paths:
                        raise RuntimeError('missing: ' + rel)
            text = logfile.read_text(encoding='utf-8', errors='replace')
            if QT.get(name) in flags and QT[name][2:] + ':' not in text:
                raise RuntimeError('Qt trimming did not run: ' + str(logfile))
            if profile == 'cli-no-tk' and any(p.name.lower() in ('_tkinter.pyd', 'tcl') for p in paths):
                raise RuntimeError('unexpected Tk resources')
            if any(f.startswith('--runtime-dlls') for f in flags) and 'runtime DLL closure (' not in text:
                raise RuntimeError('missing runtime DLL closure')
            if '--strip' in flags and any(part.endswith('.dist-info') for p in paths for part in p.parts):
                raise RuntimeError('unstripped metadata')
            metrics = {} if onefile else None
            verified = smoke(exe, name, work, log, onefile, metrics)
            if onefile:
                temp = work / 'tmp'
                start = time.monotonic()
                while any(temp.glob('PackGo-*')):
                    if time.monotonic() - start > 15:
                        raise RuntimeError('extraction directory leaked: %s' % list(temp.glob('PackGo-*')))
                    time.sleep(.1)
                metrics['cleanup_seconds'] = round(time.monotonic() - start, 4)
                if not metrics.get('peak_tree_rss'):
                    raise RuntimeError('no process memory samples collected')
        row = [name, profile, index, round(seconds, 4), len(files), size, verified, ' '.join(flags)]
        if onefile:
            row.extend(metrics.get(key, '') for key in ONEFILE_METRICS)
        return row


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--umi', type=Path, default=BASE / 'source/UmiOCR-data')
    ap.add_argument('--projects', nargs='+', choices=PROJECTS, default=PROJECTS)
    ap.add_argument('--profiles', nargs='+', choices=PROFILES, default=['full', 'trim'])
    ap.add_argument('--runs', type=int, default=5)
    ap.add_argument('--onefile', action='store_true')
    ap.add_argument('--out', type=Path)
    args = ap.parse_args()
    if args.out is None:
        args.out = ROOT / 'matrix-results' / ('onefile-speed' if args.onefile else 'speed')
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
        fields = ['project', 'profile', 'round_zero_is_warmup', 'seconds', 'files', 'bytes', 'verification', 'flags']
        writer.writerow(fields + (ONEFILE_METRICS if args.onefile else []))
        for index in range(args.runs + 1):
            for name, profile in timings:
                row = run(name, profile, index, args.umi.resolve(), args.out, args.onefile)
                print(*row, flush=True)
                writer.writerow(row)
                f.flush()
                if index:
                    timings[name, profile].append(row[3])
    for name, values in timings.items():
        print(name, 'median', statistics.median(values), 'min', min(values), 'max', max(values))


if __name__ == '__main__':
    main()
