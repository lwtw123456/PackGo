"""PackGo / PyInstaller / Nuitka Ghost-Downloader-3 packaging speed and size benchmark. See docs/BENCHMARK.md."""
import argparse
import csv
import os
from pathlib import Path
import statistics
import subprocess
import time

from benchmark_packaging import BASE, GHOST, PACKER, find_python, smoke, stage_ghost, workspace

ROOT = Path(__file__).resolve().parents[1]
DEPS = BASE / 'deps/Python313/site-packages'
TOOLS = BASE / 'tools'
PACKERS = ['packgo-trim', 'packgo-qt', 'pyinstaller', 'nuitka']
DATA = 'app,features'
FLAGS = {
    'packgo-trim': '--strip --runtime-dlls=unicodedata --pyside6-minimal',
    'packgo-qt': '--pyside6-minimal',
    'pyinstaller': '--onedir --windowed --contents-directory .',
    'nuitka': 'scripts/deploy.py (--standalone --plugin-enable=pyside6)',
}


def environment():
    env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'PACKGO', 'QT_', 'QML'))}
    root = os.environ.get('SystemRoot', r'C:\Windows')
    env['PATH'] = os.pathsep.join([root + r'\System32', root, root + r'\System32\Wbem', root + r'\System32\WindowsPowerShell\v1.0'])
    env['PYTHONUSERBASE'] = str(BASE / 'deps')
    env['PYTHONUTF8'] = '1'
    return env


def package_size(folder):
    files = [p for p in folder.rglob('*') if p.is_file()]
    return len(files), sum(p.stat().st_size for p in files)


def check_assets(core, packer, ghost):
    rels = ['app/assets/resources.rcc', 'features/http_pack/pack.py']
    if packer.startswith('packgo'):
        rels.extend(['app/platform/_sysio.cp313-win_amd64.pyd', 'site-packages/qfluentwidgets/_rc/resource.rcc'])
    else:
        rels.append('qfluentwidgets/_rc/resource.rcc')
    for rel in rels:
        if not (core / rel).exists():
            raise RuntimeError('missing asset: ' + rel)
    for rel in ('Ghost-Downloader-3.py', 'app/assets/resources.rcc', 'features'):
        if not (ghost / rel).exists():
            raise RuntimeError('missing Ghost-Downloader-3 source: ' + rel)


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


def run_packgo(work, ghost, profile, env, logfile, python):
    src = stage_ghost(ghost, work)
    dest = work / 'app'
    flags = {
        'qt': ['--pyside6-minimal'],
        'trim': ['--strip', '--runtime-dlls=unicodedata', '--pyside6-minimal'],
    }[profile]
    cmd = [PACKER, src / (GHOST + '.py'), '--python', python, '--out', dest, '--name', GHOST,
           '--assets', DATA, *flags]
    seconds = execute(cmd, work, env, logfile)
    exe = dest / (GHOST + '.exe')
    if not exe.is_file() or not (dest / 'core/main.py').is_file():
        raise RuntimeError('incomplete package')
    check_assets(dest / 'core', 'packgo', src)
    text = logfile.read_text(encoding='utf-8', errors='replace')
    if profile in ('qt', 'trim'):
        if 'pyside6-minimal:' not in text:
            raise RuntimeError('Qt trimming did not run: ' + str(logfile))
    if profile == 'trim':
        if 'runtime DLL closure (' not in text:
            raise RuntimeError('missing runtime DLL closure')
        if any(part.endswith('.dist-info') for p in dest.rglob('*') for part in p.parts):
            raise RuntimeError('unstripped metadata')
    files, size = package_size(dest)
    verified = verify(exe, work, logfile, exe.parent)
    return seconds, files, size, verified


def run_pyinstaller(work, ghost, env, logfile, python):
    src = stage_ghost(ghost, work)
    env = dict(env, PYTHONPATH=str(TOOLS / 'pyinstaller'))
    dist = work / 'dist'
    cmd = [python, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onedir', '--windowed',
           '--contents-directory', '.', '--name', GHOST, '--distpath', dist,
           '--workpath', work / 'build', '--specpath', work / 'spec',
           '--paths', DEPS, '--paths', src,
           '--add-data', f'{src / "app/assets"};app/assets',
           '--add-data', f'{src / "features"};features',
           '--add-data', f'{DEPS / "qfluentwidgets/_rc/resource.rcc"};qfluentwidgets/_rc',
           '--collect-all', 'qfluentwidgets', '--collect-all', 'qframelesswindow',
           '--hidden-import', 'aioftp', '--hidden-import', 'libtorrent', '--hidden-import', 'qrcode',
           '--copy-metadata', 'aioftp']
    for path in sorted((src / 'app').rglob('*.py')):
        if '__pycache__' in path.parts or path.name == '__init__.py':
            continue
        dotted = '.'.join(path.relative_to(src).with_suffix('').parts)
        cmd.extend(['--hidden-import', dotted])
    cmd.append(src / (GHOST + '.py'))
    seconds = execute(cmd, work, env, logfile)
    app = dist / GHOST
    exe = app / (GHOST + '.exe')
    if not exe.is_file():
        raise RuntimeError('incomplete package')
    check_assets(app, 'pyinstaller', ghost)
    files, size = package_size(app)
    verified = verify(exe, work, logfile, app)
    return seconds, files, size, verified


def run_nuitka(work, ghost, env, logfile, python):
    src = stage_ghost(ghost, work, hints=False)
    env = dict(env, PYTHONPATH=str(TOOLS / 'nuitka'))
    deploy = src / 'scripts/deploy.py'
    if not deploy.is_file():
        raise RuntimeError('missing Ghost-Downloader-3 deploy script')
    seconds = execute([python, deploy], src, env, logfile)
    dist = src / 'dist'
    exes = list(dist.rglob(GHOST + '.exe'))
    if len(exes) != 1:
        raise RuntimeError('incomplete package: %r' % exes)
    exe = exes[0]
    app = exe.parent
    check_assets(app, 'nuitka', ghost)
    files, size = package_size(app)
    verified = verify(exe, work, logfile, app)
    return seconds, files, size, verified


def tool_version(packer, env, python):
    if packer.startswith('packgo'):
        out = subprocess.run([str(PACKER), '--version'], env=env, capture_output=True, text=True, check=True)
        return out.stdout.strip()
    folder = TOOLS / ('pyinstaller' if packer == 'pyinstaller' else 'nuitka')
    extra = dict(env, PYTHONPATH=str(folder))
    module = 'PyInstaller' if packer == 'pyinstaller' else 'nuitka'
    out = subprocess.run([str(python), '-m', module, '--version'], env=extra,
                         capture_output=True, text=True, check=True)
    return out.stdout.splitlines()[0].strip()


def verify(exe, work, logfile, cwd=None):
    with logfile.open('ab') as log:
        return smoke(exe, GHOST, work, log, cwd=cwd)


def run(packer, ghost, env, work, out, index, python):
    logfile = out / ('%s-%d-%s.log' % (packer, index, work.name))
    if packer.startswith('packgo'):
        return run_packgo(work, ghost, packer.removeprefix('packgo-'), env, logfile, python)
    if packer == 'pyinstaller':
        return run_pyinstaller(work, ghost, env, logfile, python)
    if packer == 'nuitka':
        return run_nuitka(work, ghost, env, logfile, python)
    raise ValueError(packer)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--ghost', type=Path, default=BASE / 'source/Ghost-Downloader-3')
    ap.add_argument('--python', type=Path)
    ap.add_argument('--packers', nargs='+', choices=PACKERS, default=PACKERS)
    ap.add_argument('--runs', type=int, default=1)
    ap.add_argument('--warmup', action='store_true')
    ap.add_argument('--out', type=Path, default=ROOT / 'matrix-results/competitors')
    args = ap.parse_args()
    if args.runs < 1:
        ap.error('--runs must be positive')
    ghost = args.ghost.resolve()
    python = args.python or find_python('3.13')
    if python is None or not Path(python).is_file():
        ap.error('Python 3.13 is required; pass --python')
    if not (ghost / 'Ghost-Downloader-3.py').is_file():
        ap.error('missing Ghost-Downloader-3 source: ' + str(ghost))
    args.out.mkdir(parents=True, exist_ok=True)
    BASE.mkdir(parents=True, exist_ok=True)
    env = environment()
    versions = {packer: tool_version(packer, env, python) for packer in args.packers}
    rows = {packer: [] for packer in args.packers}
    with (args.out / 'timings.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['project', 'packer', 'version', 'round_zero_is_warmup', 'seconds', 'files', 'bytes', 'verification', 'flags'])
        for index in range(0 if args.warmup else 1, args.runs + 1):
            for packer in args.packers:
                with workspace() as work:
                    seconds, files, size, verified = run(packer, ghost, env, work, args.out, index, python)
                    row = [GHOST, packer, versions[packer], index, round(seconds, 4), files, size, verified, FLAGS[packer]]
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