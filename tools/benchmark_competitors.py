"""PackGo / PyInstaller / Nuitka Umi-OCR packaging speed and size benchmark. See docs/BENCHMARK.md."""
import argparse
import csv
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

from benchmark_packaging import BASE, PACKER, smoke, workspace

ROOT = Path(__file__).resolve().parents[1]
DEPS = BASE / 'deps/Python310/site-packages'
TOOLS = BASE / 'tools'
PACKERS = ['packgo-full', 'packgo-trim', 'packgo-qt', 'pyinstaller', 'nuitka']
DATA = ('qt_res', 'i18n', 'about.json', 'py_src')
FLAGS = {
    'packgo-full': '',
    'packgo-trim': '--strip --runtime-dlls --pyside2-minimal',
    'packgo-qt': '--pyside2-minimal',
    'pyinstaller': '--onedir --windowed',
    'nuitka': '--standalone --enable-plugin=pyside2 --windows-console-mode=disable',
}


def environment():
    env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'PACKGO', 'QT_', 'QML'))}
    root = os.environ.get('SystemRoot', r'C:\Windows')
    env['PATH'] = os.pathsep.join([root + r'\System32', root, root + r'\System32\Wbem', root + r'\System32\WindowsPowerShell\v1.0'])
    env['PYTHONUSERBASE'] = str(BASE / 'deps')
    env['PYTHONUTF8'] = '1'
    return env


def tool_version(packer, env):
    if packer.startswith('packgo'):
        out = subprocess.run([str(PACKER), '--version'], env=env, capture_output=True, text=True, check=True)
        return out.stdout.strip()
    folder = TOOLS / ('pyinstaller' if packer == 'pyinstaller' else 'nuitka')
    extra = dict(env, PYTHONPATH=str(folder))
    module = 'PyInstaller' if packer == 'pyinstaller' else 'nuitka'
    out = subprocess.run([sys.executable, '-m', module, '--version'], env=extra,
                         capture_output=True, text=True, check=True)
    return out.stdout.splitlines()[0].strip()


def package_size(folder):
    files = [p for p in folder.rglob('*') if p.is_file()]
    return len(files), sum(p.stat().st_size for p in files)


def check_assets(folder, umi):
    for rel in ('qt_res/qml/Main.qml', 'i18n', 'about.json'):
        if not (folder / rel).exists():
            raise RuntimeError('missing asset: ' + rel)
    if not (umi / 'main.py').is_file():
        raise RuntimeError('missing Umi-OCR main.py')


def execute(cmd, cwd, env, logfile):
    logfile.parent.mkdir(parents=True, exist_ok=True)
    with logfile.open('wb') as log:
        log.write((subprocess.list2cmdline(list(map(str, cmd))) + '\n').encode())
        log.flush()
        start = time.perf_counter()
        result = subprocess.run(list(map(str, cmd)), cwd=cwd, env=env, stdout=log, stderr=log, timeout=7200)
        seconds = time.perf_counter() - start
        result.check_returncode()
    return seconds


def run_packgo(work, umi, profile, env, logfile):
    dest = work / 'app'
    flags = {
        'full': [],
        'qt': ['--pyside2-minimal'],
        'trim': ['--strip', '--runtime-dlls', '--pyside2-minimal'],
    }[profile]
    cmd = [PACKER, umi / 'main.py', '--python', sys.executable, '--out', dest, '--name', 'Umi-OCR',
           '--assets', ','.join(DATA), *flags]
    seconds = execute(cmd, work, env, logfile)
    exe = dest / 'Umi-OCR.exe'
    if not exe.is_file() or not (dest / 'core/main.py').is_file():
        raise RuntimeError('incomplete package')
    check_assets(dest / 'core', umi)
    text = logfile.read_text(encoding='utf-8', errors='replace')
    if profile in ('qt', 'trim'):
        if 'pyside2-minimal:' not in text:
            raise RuntimeError('Qt trimming did not run: ' + str(logfile))
    if profile == 'trim':
        if 'runtime DLL closure (' not in text:
            raise RuntimeError('missing runtime DLL closure')
        if any(part.endswith('.dist-info') for p in dest.rglob('*') for part in p.parts):
            raise RuntimeError('unstripped metadata')
    files, size = package_size(dest)
    verified = verify(exe, work, logfile)
    return seconds, files, size, verified


def run_pyinstaller(work, umi, env, logfile):
    env = dict(env, PYTHONPATH=str(TOOLS / 'pyinstaller'))
    dist = work / 'dist'
    cmd = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onedir', '--windowed',
           '--name', 'Umi-OCR', '--distpath', dist, '--workpath', work / 'build', '--specpath', work / 'spec',
           '--paths', DEPS]
    for name in DATA:
        target = '.' if name == 'about.json' else name
        cmd += ['--add-data', f'{umi / name}{os.pathsep}{target}']
    cmd.append(umi / 'main.py')
    seconds = execute(cmd, work, env, logfile)
    app = dist / 'Umi-OCR'
    exe = app / 'Umi-OCR.exe'
    if not exe.is_file():
        raise RuntimeError('incomplete package')
    check_assets(app / '_internal', umi)
    files, size = package_size(app)
    verified = verify(exe, work, logfile)
    return seconds, files, size, verified


def run_nuitka(work, umi, env, logfile):
    env = dict(env, PYTHONPATH=os.pathsep.join([str(TOOLS / 'nuitka'), str(umi / 'py_src/imports')]))
    dist = work / 'dist'
    cmd = [sys.executable, '-m', 'nuitka', '--standalone', '--enable-plugin=pyside2',
           '--windows-console-mode=disable', '--assume-yes-for-downloads',
           f'--output-dir={dist}', '--output-filename=Umi-OCR.exe',
           '--include-package=py_src', '--include-module=umi_about', '--include-module=umi_log',
           '--include-module=call_func', '--include-module=plugin_i18n',
           f'--include-data-dir={umi / "qt_res"}=qt_res',
           f'--include-data-dir={umi / "i18n"}=i18n',
           f'--include-data-files={umi / "about.json"}=about.json',
           umi / 'main.py']
    seconds = execute(cmd, work, env, logfile)
    exes = list(dist.rglob('Umi-OCR.exe'))
    if len(exes) != 1:
        raise RuntimeError('incomplete package: %r' % exes)
    exe = exes[0]
    app = exe.parent
    check_assets(app, umi)
    files, size = package_size(app)
    verified = verify(exe, work, logfile)
    return seconds, files, size, verified


def verify(exe, work, logfile):
    with logfile.open('ab') as log:
        return smoke(exe, 'Umi-OCR', work, log)


def run(packer, umi, env, work, out, index):
    logfile = out / ('%s-%d-%s.log' % (packer, index, work.name))
    if packer.startswith('packgo'):
        return run_packgo(work, umi, packer.removeprefix('packgo-'), env, logfile)
    if packer == 'pyinstaller':
        return run_pyinstaller(work, umi, env, logfile)
    if packer == 'nuitka':
        return run_nuitka(work, umi, env, logfile)
    raise ValueError(packer)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--umi', type=Path, default=BASE / 'source/UmiOCR-data')
    ap.add_argument('--packers', nargs='+', choices=PACKERS, default=PACKERS)
    ap.add_argument('--runs', type=int, default=1)
    ap.add_argument('--warmup', action='store_true')
    ap.add_argument('--out', type=Path, default=ROOT / 'matrix-results/competitors')
    args = ap.parse_args()
    if args.runs < 1:
        ap.error('--runs must be positive')
    umi = args.umi.resolve()
    if not (umi / 'main.py').is_file():
        ap.error('missing Umi-OCR source: ' + str(umi))
    args.out.mkdir(parents=True, exist_ok=True)
    BASE.mkdir(parents=True, exist_ok=True)
    env = environment()
    versions = {packer: tool_version(packer, env) for packer in args.packers}
    rows = {packer: [] for packer in args.packers}
    with (args.out / 'timings.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['project', 'packer', 'version', 'round_zero_is_warmup', 'seconds', 'files', 'bytes', 'verification', 'flags'])
        for index in range(0 if args.warmup else 1, args.runs + 1):
            for packer in args.packers:
                with workspace() as work:
                    seconds, files, size, verified = run(packer, umi, env, work, args.out, index)
                    row = ['Umi-OCR', packer, versions[packer], index, round(seconds, 4), files, size, verified, FLAGS[packer]]
                    print(*row, flush=True)
                    writer.writerow(row)
                    f.flush()
                    if index:
                        rows[packer].append((seconds, files, size))
    for packer, values in rows.items():
        seconds = [value[0] for value in values]
        files, size = values[-1][1:]
        print(packer, 'median', round(statistics.median(seconds), 4), 'min', min(seconds), 'max', max(seconds),
              'files', files, 'bytes', size)


if __name__ == '__main__':
    main()