"""Build the embedded bytecode used by PackGo code bundle protection."""
import argparse
from pathlib import Path
import struct

OP_PUSH = 1
OP_LOAD = 2
OP_STORE = 3
OP_LD32 = 4
OP_ADD = 16
OP_SUB = 17
OP_AND = 18
OP_OR = 19
OP_XOR = 20
OP_SHL = 21
OP_SHR = 22
OP_EQ = 32
OP_NE = 33
OP_LT = 34
OP_GT = 35
OP_JMP = 48
OP_JZ = 49
OP_JNZ = 50
OP_SYS = 64
OP_RET = 80

ERR_OK = 0
ERR_TRUNCATED = 1
ERR_HEADER = 2
ERR_SIZE = 3
ERR_ALGORITHM = 4
ERR_TOO_LARGE = 5
ERR_KEY = 6
ERR_PAYLOAD_SIZE = 7
ERR_CRYPTO = 8
ERR_DECOMPRESS = 9
ERR_DECOMPRESS_SIZE = 10
ERR_RAW_COPY = 11

GUARD_BYTECODE_SEED = 0x5A17C9E3

HEADER = 0
NOTICE = 64
KEY = 832
NOTICE_MAX = 768

SLOTS = {
    'arg': 0,
    'raw': 1,
    'version': 2,
    'algorithm': 3,
    'comp_lo': 4,
    'comp_hi': 5,
    'plain_lo': 6,
    'plain_hi': 7,
    'length': 8,
}


class Assembler:
    def __init__(self):
        self.code = bytearray()
        self.labels = {}
        self.fixups = []

    def mark(self, name):
        self.labels[name] = len(self.code)

    def push(self, value):
        self.code.append(OP_PUSH)
        self.code.extend(struct.pack('<I', value & 0xFFFFFFFF))

    def load(self, slot):
        self.code.extend((OP_LOAD, SLOTS[slot]))

    def store(self, slot):
        self.code.extend((OP_STORE, SLOTS[slot]))

    def op(self, opcode):
        self.code.append(opcode)

    def syscall(self, syscall_id, *args):
        for arg in args:
            if isinstance(arg, str):
                self.load(arg)
            else:
                self.push(arg)
        self.code.extend((OP_SYS, syscall_id, len(args)))

    def branch(self, opcode, label):
        self.code.append(opcode)
        pos = len(self.code)
        self.code.extend(b'\0\0\0\0')
        self.fixups.append((pos, label))

    def jmp(self, label):
        self.branch(OP_JMP, label)

    def jz(self, label):
        self.branch(OP_JZ, label)

    def jnz(self, label):
        self.branch(OP_JNZ, label)

    def ret(self):
        self.code.append(OP_RET)

    def finish(self):
        for pos, label in self.fixups:
            target = self.labels[label]
            rel = target - (pos + 4)
            self.code[pos:pos + 4] = struct.pack('<i', rel)
        return bytes(self.code)


def build_program():
    a = Assembler()
    magic0 = int.from_bytes(b'PGCO', 'little')
    magic1 = int.from_bytes(b'DE01', 'little')

    a.load('arg')
    a.push(1)
    a.op(OP_NE)
    a.jz('command_ok')
    a.push(0xFFFFFFFF)
    a.ret()
    a.mark('command_ok')

    a.syscall(1)
    a.store('raw')
    a.load('raw')
    a.push(60)
    a.op(OP_LT)
    a.jz('raw_ok')
    a.push(ERR_TRUNCATED)
    a.ret()
    a.mark('raw_ok')

    a.syscall(2, 0, HEADER, 44)
    a.jnz('read_ok')
    a.push(ERR_HEADER)
    a.ret()
    a.mark('read_ok')

    a.push(HEADER)
    a.op(OP_LD32)
    a.push(magic0)
    a.op(OP_NE)
    a.jz('magic0_ok')
    a.push(ERR_HEADER)
    a.ret()
    a.mark('magic0_ok')
    a.push(HEADER + 4)
    a.op(OP_LD32)
    a.push(magic1)
    a.op(OP_NE)
    a.jz('magic1_ok')
    a.push(ERR_HEADER)
    a.ret()
    a.mark('magic1_ok')

    for offset, slot in ((8, 'version'), (12, 'algorithm'),
                         (28, 'comp_lo'), (32, 'comp_hi'),
                         (36, 'plain_lo'), (40, 'plain_hi')):
        a.push(HEADER + offset)
        a.op(OP_LD32)
        a.store(slot)

    a.load('version')
    a.push(1)
    a.op(OP_NE)
    a.jz('version_ok')
    a.push(ERR_HEADER)
    a.ret()
    a.mark('version_ok')

    a.load('comp_hi')
    a.jz('comp_hi_ok')
    a.push(ERR_SIZE)
    a.ret()
    a.mark('comp_hi_ok')
    a.load('comp_lo')
    a.load('raw')
    a.push(60)
    a.op(OP_SUB)
    a.op(OP_NE)
    a.jz('size_ok')
    a.push(ERR_SIZE)
    a.ret()
    a.mark('size_ok')

    a.load('algorithm')
    a.jz('algorithm_ok')
    a.load('algorithm')
    a.push(4)
    a.op(OP_NE)
    a.jz('algorithm_ok')
    a.push(ERR_ALGORITHM)
    a.ret()
    a.mark('algorithm_ok')

    a.load('plain_hi')
    a.jz('plain_hi_ok')
    a.push(ERR_TOO_LARGE)
    a.ret()
    a.mark('plain_hi_ok')
    a.load('plain_lo')
    a.push(0x80000000)
    a.op(OP_GT)
    a.jz('plain_lo_ok')
    a.push(ERR_TOO_LARGE)
    a.ret()
    a.mark('plain_lo_ok')

    a.syscall(3, NOTICE, NOTICE_MAX)
    a.store('length')
    a.load('length')
    a.jz('key_fail')
    a.load('length')
    a.push(NOTICE_MAX)
    a.op(OP_GT)
    a.jz('notice_ok')
    a.mark('key_fail')
    a.push(ERR_KEY)
    a.ret()
    a.mark('notice_ok')

    a.syscall(4, NOTICE, 'length', KEY)
    a.jnz('key_ok')
    a.push(ERR_KEY)
    a.ret()
    a.mark('key_ok')

    a.syscall(5, KEY, 'comp_lo')
    a.jnz('crypto_ok')
    a.push(ERR_CRYPTO)
    a.ret()
    a.mark('crypto_ok')

    a.load('algorithm')
    a.push(4)
    a.op(OP_EQ)
    a.jz('raw_branch')

    a.syscall(7, 4, 'plain_lo')
    a.jnz('decompress_ok')
    a.push(ERR_DECOMPRESS)
    a.ret()
    a.mark('decompress_ok')
    a.syscall(8)
    a.load('plain_lo')
    a.op(OP_NE)
    a.jz('decompress_size_ok')
    a.push(ERR_DECOMPRESS_SIZE)
    a.ret()
    a.mark('decompress_size_ok')
    a.jmp('done')

    a.mark('raw_branch')
    a.syscall(6)
    a.load('plain_lo')
    a.op(OP_NE)
    a.jz('raw_size_ok')
    a.push(ERR_PAYLOAD_SIZE)
    a.ret()
    a.mark('raw_size_ok')
    a.syscall(9)
    a.jnz('raw_store_ok')
    a.push(ERR_RAW_COPY)
    a.ret()
    a.mark('raw_store_ok')

    a.mark('done')
    a.push(ERR_OK)
    a.ret()
    return a.finish()


def encode_bytecode(data, seed):
    state = seed & 0xFFFFFFFF
    encoded = bytearray()
    for byte in data:
        state ^= (state << 13) & 0xFFFFFFFF
        state ^= state >> 17
        state ^= (state << 5) & 0xFFFFFFFF
        state &= 0xFFFFFFFF
        encoded.append(byte ^ (state & 0xFF))
    return bytes(encoded)


def render_header(data, seed):
    lines = []
    for offset in range(0, len(data), 16):
        chunk = data[offset:offset + 16]
        lines.append('    ' + ', '.join('0x%02x' % byte for byte in chunk) + ',')
    return (
        '#ifndef PACKGO_GUARD_CODE_H\n'
        '#define PACKGO_GUARD_CODE_H\n'
        '\n'
        'namespace packgo\n'
        '{\n'
        'static const unsigned char kPackGoGuardBytecode[] = {\n'
        + '\n'.join(lines) + '\n'
        '};\n'
        'static const unsigned int kPackGoGuardBytecodeSize = %d;\n'
        'static const unsigned int kPackGoGuardBytecodeSeed = 0x%08xu;\n'
        '}\n'
        '\n'
        '#endif\n'
    ) % (len(data), seed & 0xFFFFFFFF)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    plain = build_program()
    data = encode_bytecode(plain, GUARD_BYTECODE_SEED)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render_header(data, GUARD_BYTECODE_SEED),
                        encoding='ascii', newline='\n')
    print('guard bytecode: %d bytes' % len(data))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
