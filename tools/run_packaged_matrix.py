"""Build and run Windows PackGo applications, not just their source scripts."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from run_matrix import ROOT, VERSIONS, discover

from install_frameworks import BASE, PACKAGES

QT = ['PyQt5', 'PyQt6', 'PySide2', 'PySide6']
TRIMMABLE = {'nicegui', 'opencv', 'onnxruntime', 'scipy', 'pywin32'}
ALL = ['core', 'dashboard', 'single', *QT, *PACKAGES]
PACKER = Path(os.environ.get('PACKGO_PACKER', ROOT / 'build/x64/bin/packgo_pack.exe')).resolve()
CORE = 'tkinter threading threadpool asyncio process queue_pipe manager shared_memory processpool_executor pool spawn'.split()


def execute(command, cwd, env, log, timeout):
    with log.open('ab') as stream:
        with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              stdout=stream, stderr=subprocess.STDOUT) as proc:
            try:
                return proc.wait(timeout)
            except subprocess.TimeoutExpired:
                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], stdout=stream, stderr=stream)
                proc.kill()
                raise


def package(python, name, profile, env, log, onefile=False, encrypt=False):
    sample = ROOT / 'samples'
    if name == 'single':
        script = sample / 'matrix_app/single_instance.py'
        expected = {'duplicate': 'pass', 'spawn': 'pass'}
        flags = ['--single-instance']
    elif name in ('core', 'dashboard'):
        if name == 'core':
            script = sample / 'matrix_app/main.py'
            expected = dict.fromkeys(CORE, 'pass')
            expected.update(fork='skip', forkserver='skip')
        else:
            script = sample / 'matrix_app/dashboard.py'
            expected = {'dashboard': 'pass'}
        flags = ['--strip', '--runtime-dlls'] if profile == 'minimal' else []
    else:
        if name in PACKAGES:
            script = sample / 'frameworks' / ('app_' + name + '.py')
        else:
            script = sample / 'gui_matrix' / ('gui_' + name.lower() + '.py')
        expected = {name: 'pass'}
        flags = ['--' + name.lower() + '-minimal'] if profile == 'minimal' else []
    with tempfile.TemporaryDirectory(prefix='PackGo test ') as tmp:
        work = Path(tmp)
        dest = work / 'app'
        report = work / 'report.json'
        cmd = [PACKER, script, '--python', python, '--out', dest, '--name', 'Probe', *flags]
        if onefile:
            cmd.append('--onefile')
        if encrypt:
            cmd.append('--encrypt')
        log.write_text(subprocess.list2cmdline(list(map(str, cmd))) + '\n', encoding='utf-8')
        rc = execute(cmd, work, env, log, 180)
        if rc:
            raise RuntimeError('packer exit %s' % rc)
        clean = {k: v for k, v in env.items() if not k.startswith(('PYTHON', 'PACKGO', 'QT_', 'QML', 'TCL_', 'TK_'))}
        win = Path(os.environ['SystemRoot'])
        clean['PATH'] = os.pathsep.join(map(str, [win / 'System32', win]))
        if onefile:
            if list(dest.iterdir()) != [dest / 'Probe.exe']:
                raise RuntimeError('expected only Probe.exe')
            temp = work / 'tmp'
            temp.mkdir()
            clean.update(TEMP=str(temp), TMP=str(temp))
        rc = execute([dest / 'Probe.exe', '--report', report], work, clean, log, 90)
        if onefile:
            deadline = time.monotonic() + 10
            while any(temp.glob('PackGo-*')) and time.monotonic() < deadline:
                time.sleep(.1)
            if any(temp.glob('PackGo-*')):
                raise RuntimeError('extraction directory leaked')
        result = json.loads(report.read_text(encoding='utf-8')) if report.exists() else {}
        if rc or result != expected:
            raise RuntimeError('application exit %s: %s' % (rc, result))
        if profile == 'minimal':
            marker = name.lower() + '-minimal:' if name in QT or name in TRIMMABLE else 'runtime DLL closure ('
            if marker not in log.read_text(encoding='utf-8', errors='replace'):
                raise RuntimeError('application passed but missing trimming evidence: ' + marker)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', nargs='+', choices=VERSIONS, default=VERSIONS)
    parser.add_argument('--apps', nargs='+', choices=ALL + ['frameworks'], default=ALL)
    parser.add_argument('--profiles', nargs='+', choices=['full', 'minimal'], default=['full', 'minimal'])
    parser.add_argument('--onefile', action='store_true')
    parser.add_argument('--encrypt', action='store_true')
    parser.add_argument('--out', type=Path)
    parser.add_argument('--require-gui', action='store_true', help='fail on missing Qt packages')
    args = parser.parse_args()
    if not PACKER.is_file():
        parser.error('build first: build.bat x64')
    if args.out is None:
        folder = 'onefile' if args.onefile else 'packaged'
        if args.encrypt:
            folder = 'encrypt-' + folder
        args.out = ROOT / 'matrix-results' / folder
    args.out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONUSERBASE=str(ROOT / 'build/gui'), PYTHONUTF8='1')
    paths = dict(discover())
    rows = []
    for version in args.version:
        python = paths[version]
        apps = set(args.apps)
        if 'frameworks' in apps:
            apps.update(PACKAGES)
        for app in ALL:
            if app not in apps:
                continue
            full_only = app == 'single' or (app in PACKAGES and app not in TRIMMABLE)
            for profile in (['full'] if full_only else args.profiles):
                start = time.monotonic()
                log = args.out / ('%s-%s-%s.log' % (version, app, profile))
                row = dict(version=version, app=app, profile=profile, status='fail')
                try:
                    if not python:
                        raise RuntimeError('interpreter missing')
                    probe = 'import sys,importlib.util as u;print(sys.version.split()[0],int(bool(u.find_spec(%r))))' % app
                    actual, present = subprocess.check_output([python, '-c', probe], env=env, timeout=15, text=True).split()
                    if not actual.startswith(version + '.'):
                        raise RuntimeError('wrong version: ' + actual)
                    row['python'] = actual
                    package_env = env.copy()
                    if app in PACKAGES:
                        package_env['PYTHONUSERBASE'] = str(BASE)
                        folder = BASE / ('Python' + version.replace('.', ''))
                        installation = folder / 'install.json'
                        state = json.loads(installation.read_text(encoding='utf-8')).get(app)
                        if state == 'unavailable':
                            row.update(status='skip', detail=(folder / (app + '.log')).read_text(encoding='utf-8')[-1200:])
                        elif state != 'installed':
                            raise RuntimeError('run tools/install_frameworks.py first: %s' % state)
                    if app in QT and present == '0':
                        # Fall back to the interpreter's normal user site, e.g. pip --user.
                        package_env.pop('PYTHONUSERBASE')
                        _, present = subprocess.check_output([python, '-c', probe], env=package_env, timeout=15, text=True).split()
                    if app in QT and present == '0':
                        row.update(status='fail' if args.require_gui else 'skip', detail='binding not installed')
                    elif row['status'] != 'skip':
                        row['cases'] = package(python, app, profile, package_env, log, args.onefile, args.encrypt)
                        row['status'] = 'pass'
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                    row['detail'] = str(exc)
                row['seconds'] = round(time.monotonic() - start, 2)
                print(version, app, profile, row['status'], row.get('detail', '')[:250], flush=True)
                rows.append(row)
                (args.out / 'results.json').write_text(json.dumps(rows, indent=2), encoding='utf-8')
    return int(any(r['status'] == 'fail' for r in rows) or not any(r['status'] == 'pass' for r in rows))


if __name__ == '__main__':
    raise SystemExit(main())
