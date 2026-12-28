"""Stage binary wheels in a separate user base for each interpreter."""
import argparse
import json
import subprocess
from run_matrix import ROOT, VERSIONS, discover

PACKAGES = dict(numpy='numpy', scipy='scipy', opencv='opencv-python',
                onnxruntime='onnxruntime', pywin32='pywin32', django='Django',
                flask='Flask', fastapi='fastapi', flet='flet', nicegui='nicegui')
BASE = ROOT / 'build/frameworks'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', nargs='+', choices=VERSIONS, default=VERSIONS)
    parser.add_argument('--apps', nargs='+', choices=list(PACKAGES), default=list(PACKAGES))
    args = parser.parse_args()
    paths = dict(discover())
    failed = False
    for version in args.version:
        if not paths[version]:
            raise RuntimeError('missing runtime: ' + version)
        folder = BASE / ('Python' + version.replace('.', ''))
        folder.mkdir(parents=True, exist_ok=True)
        manifest = folder / 'install.json'
        status = json.loads(manifest.read_text(encoding='utf-8')) if manifest.exists() else {}
        for app in args.apps:
            cmd = ['uv', 'pip', 'install', '--only-binary', ':all:', '--target', str(folder / 'site-packages'),
                   '--python', paths[version], PACKAGES[app]]
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding='utf-8', errors='replace')
            (folder / (app + '.log')).write_text(p.stdout, encoding='utf-8')
            no_wheel = ('No solution found' in p.stdout and
                        ('no wheels with a matching' in p.stdout or 'requires Python' in p.stdout))
            state = 'installed' if not p.returncode else ('unavailable' if no_wheel else 'error')
            status[app] = state
            failed |= state == 'error'
            print(version, app, state, flush=True)
            manifest.write_text(json.dumps(status, indent=2), encoding='utf-8')
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
