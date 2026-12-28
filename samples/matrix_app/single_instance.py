"""Regression probe: secondary launches must stop, but spawn workers must run."""
import argparse
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys


def worker(writer):
    with writer:
        writer.send(os.getpid())


def check_duplicates(report):
    marker = '--multiprocessing-fork'
    pid = 'parent_pid=%d' % os.getpid()
    code = 'from multiprocessing.spawn import spawn_main; spawn_main(%s, pipe_handle=0)' % pid
    normal = ['--report', str(report), '--duplicate']
    clean = {k: v for k, v in os.environ.items() if k != 'PACKGO' and not k.startswith('PACKGO_')}
    # Ordinary relaunches from this process inherit PACKGO and have the right parent PID.
    for name, argv, env in [
        ('inherited', normal, None), ('clean', normal, clean),
        ('marker only', normal + [marker], None),
        ('fake command', ['-I', '-c', 'import sys; sys.exit(17)', marker], None),
        ('invalid pipe', ['-S', '-I', '-c', code, marker], None),
        ('invalid frozen pipe', [marker, pid, 'pipe_handle=0'], None),
    ]:
        duplicate = subprocess.run([sys.executable, *argv], env=env, timeout=10)
        if duplicate.returncode != 0:
            return '%s escaped single-instance check (exit %s)' % (name, duplicate.returncode)
    return 'pass'


def check_spawn():
    ctx = mp.get_context('spawn')
    reader, writer = ctx.Pipe(False)
    with reader, writer:
        child = ctx.Process(target=worker, args=(writer,))
        child.start()
        writer.close()
        child.join(10)
        if child.is_alive():
            child.kill()
            child.join(5)
        try:
            pid = reader.recv() if reader.poll(2) else None
        except EOFError:
            pid = None
        result = 'pass' if pid == child.pid and child.exitcode == 0 else 'no worker reply (exit %s)' % child.exitcode
        child.close()
        return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--duplicate', action='store_true')
    args = parser.parse_args()
    if args.duplicate:
        return 17  # Only reached if single-instance enforcement failed.
    results = {'duplicate': check_duplicates(args.report), 'spawn': check_spawn()}
    # Exercise the alternate command line used when an app sets sys.frozen.
    if results['spawn'] == 'pass':
        original = getattr(sys, 'frozen', None)
        try:
            sys.frozen = True
            results['spawn'] = check_spawn()
        finally:
            if original is None:
                del sys.frozen
            else:
                sys.frozen = original
    args.report.write_text(json.dumps(results), encoding='utf-8')
    return int(any(value != 'pass' for value in results.values()))


if __name__ == '__main__':
    mp.freeze_support()
    sys.exit(main())
