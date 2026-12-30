"""Compile the q3vm bytecode used by PackGo and embed it as a C header."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys


def run(command, cwd):
    proc = subprocess.run(command, cwd=str(cwd), capture_output=True, text=True,
                          errors='replace')
    if proc.returncode:
        raise RuntimeError('%s failed (%s): %s%s' % (
            command[0], proc.returncode, proc.stdout, proc.stderr))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lcc', type=Path, required=True)
    parser.add_argument('--q3asm', type=Path, required=True)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--syscalls', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    source = work / args.source.name
    syscalls = work / args.syscalls.name
    shutil.copyfile(args.source, source)
    shutil.copyfile(args.syscalls, syscalls)
    asm = work / (args.source.stem + '.asm')
    run([str(args.lcc.resolve()), '-S', '-Wf-target=bytecode',
         '-o', asm.name, source.name], work)
    qvm = work / 'packgo_guard.qvm'
    run([str(args.q3asm.resolve()), '-o', 'packgo_guard',
         asm.name, syscalls.name], work)
    data = qvm.read_bytes()
    lines = []
    for offset in range(0, len(data), 16):
        chunk = data[offset:offset + 16]
        lines.append('    ' + ', '.join('0x%02x' % byte for byte in chunk) + ',')
    header = (
        '#ifndef PACKGO_QVM_CODE_H\n'
        '#define PACKGO_QVM_CODE_H\n'
        '\n'
        'namespace packgo\n'
        '{\n'
        'static const unsigned char kPackGoQvmBytecode[] = {\n'
        + '\n'.join(lines) + '\n'
        '};\n'
        'static const unsigned int kPackGoQvmBytecodeSize = %d;\n'
        '}\n'
        '\n'
        '#endif\n'
    ) % len(data)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(header, encoding='ascii', newline='\n')
    print('q3vm bytecode: %d bytes' % len(data))
    return 0


if __name__ == '__main__':
    sys.exit(main())