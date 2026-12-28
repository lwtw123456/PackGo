"""Stage Qt wheels in build/gui without changing the installed interpreters."""
import argparse
import subprocess
from run_matrix import ROOT, VERSIONS, discover


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', nargs='+', choices=VERSIONS, default=VERSIONS)
    args = parser.parse_args()
    failed = False
    for version, python in discover():
        if version not in args.version:
            continue
        if not python:
            print('Missing Python', version)
            failed = True
            continue
        dest = ROOT / 'build/gui' / ('Python' + version.replace('.', '')) / 'site-packages'
        minor = int(version.split('.')[1])
        packages = ['PyQt5', 'PyQt6', 'PySide6-Essentials']
        if minor <= 10:
            packages.append('PySide2')
        for package in packages:
            print(version, package, flush=True)
            rc = subprocess.call(['uv', 'pip', 'install', '--only-binary', ':all:', '--target', str(dest),
                                  '--python', python, package])
            failed |= bool(rc)
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
