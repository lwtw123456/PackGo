"""Build the embedded Guard VM bytecode used by PackGo code bundle protection."""
import argparse
from pathlib import Path
import struct

OP_PUSH = 1
OP_LOAD = 2
OP_STORE = 3
OP_LD8 = 4
OP_ST8 = 5
OP_ST16 = 6
OP_LD32 = 7
OP_ST32 = 8
OP_LD64 = 9
OP_ST64 = 10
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

RAW_BASE = 0x40000000
PLAIN_BASE = 0x80000000
INNER_BASE = 0xC0000000

HEADER_SIZE = 44
TAG_SIZE = 16
NOTICE = 64
NOTICE_MAX = 768
KEY = 832
STR_SHA256 = 0x400
STR_OBJECT = 0x420
STR_AES = 0x440
STR_CHAIN = 0x460
STR_GCM = 0x480
STR_BCRYPT = 0x4C0
STR_CABINET = 0x4E0
AUTH = 0x600
ARGS = 0x700
S_ALG_HANDLE = 0x800
S_HASH_HANDLE = 0x808
S_KEY_HANDLE = 0x810
S_DECOMP_HANDLE = 0x818
S_OBJ_LEN = 0x820
S_RESULT = 0x824
S_GOT = 0x828
S_WRITTEN = 0x830
OBJ = 0x900
OBJ_MAX = 0x600

HASH_BCRYPT_OPEN_ALG = 0xAD3B3E2C
HASH_BCRYPT_GET_PROP = 0x211E1E4C
HASH_BCRYPT_SET_PROP = 0x211E1E4F
HASH_BCRYPT_CREATE_HASH = 0x8105A138
HASH_BCRYPT_HASH_DATA = 0xE3122629
HASH_BCRYPT_FINISH_HASH = 0xF825EA57
HASH_BCRYPT_DESTROY_HASH = 0x2616AE7A
HASH_BCRYPT_CLOSE_ALG = 0xF783037B
HASH_BCRYPT_GEN_KEY = 0x6AC778ED
HASH_BCRYPT_DECRYPT = 0x592029A4
HASH_BCRYPT_DESTROY_KEY = 0xD5E24588
HASH_CAB_CREATE = 0x753D1F9A
HASH_CAB_DECOMPRESS = 0xCE5D464A
HASH_CAB_CLOSE = 0x548E5583

SLOTS = {
    'arg': 0,
    'raw_size': 1,
    'algorithm': 2,
    'comp_size': 3,
    'plain_size': 4,
    'notice_len': 5,
    'bcrypt_mod': 6,
    'cab_mod': 7,
    'fn_open_alg': 8,
    'fn_get_prop': 9,
    'fn_set_prop': 10,
    'fn_create_hash': 11,
    'fn_hash_data': 12,
    'fn_finish_hash': 13,
    'fn_destroy_hash': 14,
    'fn_close_alg': 15,
    'fn_gen_key': 16,
    'fn_decrypt': 17,
    'fn_destroy_key': 18,
    'fn_create_decomp': 19,
    'fn_decompress': 20,
    'fn_close_decomp': 21,
    'h_alg': 22,
    'h_hash': 23,
    'h_key': 24,
    'h_decomp': 25,
    'obj_len': 26,
    'got': 27,
    'written': 28,
    'status': 29,
    'tmp': 30,
    'spare': 31,
}


class Assembler:
    def __init__(self):
        self.code = bytearray()
        self.labels = {}
        self.fixups = []
        self.serial = 0

    def mark(self, name):
        if name in self.labels:
            raise ValueError('duplicate label: %s' % name)
        self.labels[name] = len(self.code)

    def push(self, value):
        if not 0 <= value <= 0xFFFFFFFF:
            raise ValueError('immediate out of range: %r' % (value,))
        self.code.append(OP_PUSH)
        self.code.extend(struct.pack('<I', value))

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

    def call_native(self, fn_slot, argc):
        self.syscall(14, fn_slot, ARGS, argc)

    def set_arg_imm(self, index, value):
        self.push(ARGS + index * 8)
        self.push(value)
        self.op(OP_ST64)

    def set_arg_local(self, index, slot):
        self.push(ARGS + index * 8)
        self.load(slot)
        self.op(OP_ST64)

    def set_arg_ptr(self, index, vm_address):
        self.push(ARGS + index * 8)
        self.syscall(11, vm_address)
        self.op(OP_ST64)

    def set_arg_cond_ptr(self, index, cond_slot, vm_address):
        self.serial += 1
        zero_label = 'cond_zero_%d' % self.serial
        store_label = 'cond_store_%d' % self.serial
        self.load(cond_slot)
        self.jz(zero_label)
        self.syscall(11, vm_address)
        self.store('tmp')
        self.jmp(store_label)
        self.mark(zero_label)
        self.push(0)
        self.store('tmp')
        self.mark(store_label)
        self.push(ARGS + index * 8)
        self.load('tmp')
        self.op(OP_ST64)

    def mem_load(self, opcode, address):
        self.push(address)
        self.op(opcode)

    def mem_store_imm(self, opcode, address, value):
        self.push(address)
        self.push(value)
        self.op(opcode)

    def mem_store_scratch_ptr(self, address, source):
        self.push(address)
        self.syscall(11, source)
        self.op(OP_ST64)

    def write_wide(self, address, text):
        for index, ch in enumerate(text):
            self.push(address + index * 2)
            self.push(ord(ch))
            self.op(OP_ST16)
        self.push(address + len(text) * 2)
        self.push(0)
        self.op(OP_ST16)

    def check_ntstatus(self, fail_label):
        self.load('status')
        self.push(0x80000000)
        self.op(OP_AND)
        self.jnz(fail_label)

    def resolve_export(self, module_slot, export_hash, dest_slot, fail_label):
        self.syscall(13, module_slot, export_hash)
        self.store(dest_slot)
        self.load(dest_slot)
        self.jz(fail_label)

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


def emit_strings(a):
    a.write_wide(STR_SHA256, 'SHA256')
    a.write_wide(STR_OBJECT, 'ObjectLength')
    a.write_wide(STR_AES, 'AES')
    a.write_wide(STR_CHAIN, 'ChainingMode')
    a.write_wide(STR_GCM, 'ChainingModeGCM')
    a.write_wide(STR_BCRYPT, 'bcrypt.dll')
    a.write_wide(STR_CABINET, 'cabinet.dll')


def emit_header_checks(a):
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
    a.store('raw_size')
    a.load('raw_size')
    a.push(HEADER_SIZE + TAG_SIZE)
    a.op(OP_LT)
    a.jnz('err_truncated')

    a.mem_load(OP_LD32, RAW_BASE)
    a.push(magic0)
    a.op(OP_EQ)
    a.jz('err_header')
    a.mem_load(OP_LD32, RAW_BASE + 4)
    a.push(magic1)
    a.op(OP_EQ)
    a.jz('err_header')

    a.mem_load(OP_LD32, RAW_BASE + 8)
    a.push(1)
    a.op(OP_EQ)
    a.jz('err_header')

    a.mem_load(OP_LD32, RAW_BASE + 12)
    a.store('algorithm')
    a.load('algorithm')
    a.jz('algorithm_ok')
    a.load('algorithm')
    a.push(4)
    a.op(OP_EQ)
    a.jz('err_algorithm')
    a.mark('algorithm_ok')

    a.mem_load(OP_LD32, RAW_BASE + 32)
    a.jnz('err_size')
    a.mem_load(OP_LD32, RAW_BASE + 28)
    a.store('comp_size')
    a.load('raw_size')
    a.push(HEADER_SIZE + TAG_SIZE)
    a.op(OP_SUB)
    a.load('comp_size')
    a.op(OP_EQ)
    a.jz('err_size')

    a.mem_load(OP_LD32, RAW_BASE + 40)
    a.jnz('err_too_large')
    a.mem_load(OP_LD32, RAW_BASE + 36)
    a.store('plain_size')
    a.load('plain_size')
    a.push(0x80000000)
    a.op(OP_GT)
    a.jnz('err_too_large')

    a.syscall(3, NOTICE, NOTICE_MAX)
    a.store('notice_len')
    a.load('notice_len')
    a.jz('err_key')
    a.load('notice_len')
    a.push(NOTICE_MAX)
    a.op(OP_GT)
    a.jnz('err_key')


def emit_sha256(a):
    a.syscall(12, STR_BCRYPT)
    a.store('bcrypt_mod')
    a.load('bcrypt_mod')
    a.jz('err_key')

    a.resolve_export('bcrypt_mod', HASH_BCRYPT_OPEN_ALG, 'fn_open_alg', 'err_key')
    a.resolve_export('bcrypt_mod', HASH_BCRYPT_GET_PROP, 'fn_get_prop', 'err_key')
    a.resolve_export('bcrypt_mod', HASH_BCRYPT_CREATE_HASH, 'fn_create_hash', 'err_key')
    a.resolve_export('bcrypt_mod', HASH_BCRYPT_HASH_DATA, 'fn_hash_data', 'err_key')
    a.resolve_export('bcrypt_mod', HASH_BCRYPT_FINISH_HASH, 'fn_finish_hash', 'err_key')
    a.resolve_export('bcrypt_mod', HASH_BCRYPT_DESTROY_HASH, 'fn_destroy_hash', 'err_key')
    a.resolve_export('bcrypt_mod', HASH_BCRYPT_CLOSE_ALG, 'fn_close_alg', 'err_key')

    a.mem_store_imm(OP_ST64, S_ALG_HANDLE, 0)
    a.mem_store_imm(OP_ST64, S_HASH_HANDLE, 0)
    a.push(0)
    a.store('h_alg')
    a.push(0)
    a.store('h_hash')

    a.set_arg_ptr(0, S_ALG_HANDLE)
    a.set_arg_ptr(1, STR_SHA256)
    a.set_arg_imm(2, 0)
    a.set_arg_imm(3, 0)
    a.call_native('fn_open_alg', 4)
    a.store('status')
    a.load('status')
    a.push(0x80000000)
    a.op(OP_AND)
    a.jnz('err_key')
    a.mem_load(OP_LD64, S_ALG_HANDLE)
    a.store('h_alg')

    a.set_arg_local(0, 'h_alg')
    a.set_arg_ptr(1, STR_OBJECT)
    a.set_arg_ptr(2, S_OBJ_LEN)
    a.set_arg_imm(3, 4)
    a.set_arg_ptr(4, S_RESULT)
    a.set_arg_imm(5, 0)
    a.call_native('fn_get_prop', 6)
    a.store('status')
    a.check_ntstatus('sha_cleanup_error')

    a.mem_load(OP_LD32, S_OBJ_LEN)
    a.store('obj_len')
    a.load('obj_len')
    a.jz('sha_cleanup_error')
    a.load('obj_len')
    a.push(OBJ_MAX)
    a.op(OP_GT)
    a.jnz('sha_cleanup_error')

    a.set_arg_local(0, 'h_alg')
    a.set_arg_ptr(1, S_HASH_HANDLE)
    a.set_arg_ptr(2, OBJ)
    a.set_arg_local(3, 'obj_len')
    a.set_arg_imm(4, 0)
    a.set_arg_imm(5, 0)
    a.set_arg_imm(6, 0)
    a.call_native('fn_create_hash', 7)
    a.store('status')
    a.check_ntstatus('sha_cleanup_error')
    a.mem_load(OP_LD64, S_HASH_HANDLE)
    a.store('h_hash')

    a.set_arg_local(0, 'h_hash')
    a.set_arg_ptr(1, NOTICE)
    a.set_arg_local(2, 'notice_len')
    a.set_arg_imm(3, 0)
    a.call_native('fn_hash_data', 4)
    a.store('status')
    a.check_ntstatus('sha_cleanup_error')

    a.set_arg_local(0, 'h_hash')
    a.set_arg_ptr(1, KEY)
    a.set_arg_imm(2, 32)
    a.set_arg_imm(3, 0)
    a.call_native('fn_finish_hash', 4)
    a.store('status')
    a.check_ntstatus('sha_cleanup_error')

    a.set_arg_local(0, 'h_hash')
    a.call_native('fn_destroy_hash', 1)
    a.set_arg_local(0, 'h_alg')
    a.set_arg_imm(1, 0)
    a.call_native('fn_close_alg', 2)
    a.jmp('sha_done')

    a.mark('sha_cleanup_error')
    a.load('h_hash')
    a.jz('sha_close_alg')
    a.set_arg_local(0, 'h_hash')
    a.call_native('fn_destroy_hash', 1)
    a.mark('sha_close_alg')
    a.load('h_alg')
    a.jz('err_key')
    a.set_arg_local(0, 'h_alg')
    a.set_arg_imm(1, 0)
    a.call_native('fn_close_alg', 2)
    a.jmp('err_key')

    a.mark('sha_done')


def emit_aes_decrypt(a):
    a.resolve_export('bcrypt_mod', HASH_BCRYPT_SET_PROP, 'fn_set_prop', 'err_crypto')
    a.resolve_export('bcrypt_mod', HASH_BCRYPT_GEN_KEY, 'fn_gen_key', 'err_crypto')
    a.resolve_export('bcrypt_mod', HASH_BCRYPT_DECRYPT, 'fn_decrypt', 'err_crypto')
    a.resolve_export('bcrypt_mod', HASH_BCRYPT_DESTROY_KEY, 'fn_destroy_key', 'err_crypto')

    a.syscall(7, 'comp_size')
    a.store('tmp')
    a.load('tmp')
    a.jz('err_crypto')

    a.mem_store_imm(OP_ST64, S_ALG_HANDLE, 0)
    a.mem_store_imm(OP_ST64, S_KEY_HANDLE, 0)
    a.push(0)
    a.store('h_alg')
    a.push(0)
    a.store('h_key')

    a.set_arg_ptr(0, S_ALG_HANDLE)
    a.set_arg_ptr(1, STR_AES)
    a.set_arg_imm(2, 0)
    a.set_arg_imm(3, 0)
    a.call_native('fn_open_alg', 4)
    a.store('status')
    a.load('status')
    a.push(0x80000000)
    a.op(OP_AND)
    a.jnz('err_crypto')
    a.mem_load(OP_LD64, S_ALG_HANDLE)
    a.store('h_alg')

    a.set_arg_local(0, 'h_alg')
    a.set_arg_ptr(1, STR_CHAIN)
    a.set_arg_ptr(2, STR_GCM)
    a.set_arg_imm(3, 32)
    a.set_arg_imm(4, 0)
    a.call_native('fn_set_prop', 5)
    a.store('status')
    a.check_ntstatus('aes_cleanup_error')

    a.set_arg_local(0, 'h_alg')
    a.set_arg_ptr(1, S_KEY_HANDLE)
    a.set_arg_imm(2, 0)
    a.set_arg_imm(3, 0)
    a.set_arg_ptr(4, KEY)
    a.set_arg_imm(5, 32)
    a.set_arg_imm(6, 0)
    a.call_native('fn_gen_key', 7)
    a.store('status')
    a.check_ntstatus('aes_cleanup_error')
    a.mem_load(OP_LD64, S_KEY_HANDLE)
    a.store('h_key')

    for offset in range(0, 88, 8):
        a.mem_store_imm(OP_ST64, AUTH + offset, 0)
    a.mem_store_imm(OP_ST32, AUTH + 0, 88)
    a.mem_store_imm(OP_ST32, AUTH + 4, 1)
    a.mem_store_scratch_ptr(AUTH + 8, RAW_BASE + 16)
    a.mem_store_imm(OP_ST32, AUTH + 16, 12)
    a.mem_store_scratch_ptr(AUTH + 24, RAW_BASE)
    a.mem_store_imm(OP_ST32, AUTH + 32, HEADER_SIZE)
    a.mem_store_scratch_ptr(AUTH + 40, RAW_BASE + HEADER_SIZE)
    a.mem_store_imm(OP_ST32, AUTH + 48, TAG_SIZE)
    a.mem_store_imm(OP_ST32, S_GOT, 0)

    a.set_arg_local(0, 'h_key')
    a.set_arg_cond_ptr(1, 'comp_size', RAW_BASE + HEADER_SIZE + TAG_SIZE)
    a.set_arg_local(2, 'comp_size')
    a.set_arg_ptr(3, AUTH)
    a.set_arg_imm(4, 0)
    a.set_arg_imm(5, 0)
    a.set_arg_ptr(6, PLAIN_BASE)
    a.set_arg_local(7, 'comp_size')
    a.set_arg_ptr(8, S_GOT)
    a.set_arg_imm(9, 0)
    a.call_native('fn_decrypt', 10)
    a.store('status')

    a.set_arg_local(0, 'h_key')
    a.call_native('fn_destroy_key', 1)
    a.set_arg_local(0, 'h_alg')
    a.set_arg_imm(1, 0)
    a.call_native('fn_close_alg', 2)

    a.check_ntstatus('err_crypto')

    a.mem_load(OP_LD32, S_GOT)
    a.store('got')
    a.load('got')
    a.load('comp_size')
    a.op(OP_EQ)
    a.jz('err_crypto')
    a.jmp('aes_done')

    a.mark('aes_cleanup_error')
    a.load('h_key')
    a.jz('aes_close_alg')
    a.set_arg_local(0, 'h_key')
    a.call_native('fn_destroy_key', 1)
    a.mark('aes_close_alg')
    a.load('h_alg')
    a.jz('err_crypto')
    a.set_arg_local(0, 'h_alg')
    a.set_arg_imm(1, 0)
    a.call_native('fn_close_alg', 2)
    a.jmp('err_crypto')

    a.mark('aes_done')


def emit_decompress(a):
    a.load('algorithm')
    a.push(4)
    a.op(OP_EQ)
    a.jz('raw_branch')

    a.syscall(12, STR_CABINET)
    a.store('cab_mod')
    a.load('cab_mod')
    a.jz('err_decompress')
    a.resolve_export('cab_mod', HASH_CAB_CREATE, 'fn_create_decomp', 'err_decompress')
    a.resolve_export('cab_mod', HASH_CAB_DECOMPRESS, 'fn_decompress', 'err_decompress')
    a.resolve_export('cab_mod', HASH_CAB_CLOSE, 'fn_close_decomp', 'err_decompress')

    a.mem_store_imm(OP_ST64, S_DECOMP_HANDLE, 0)
    a.push(0)
    a.store('h_decomp')
    a.set_arg_imm(0, 4)
    a.set_arg_imm(1, 0)
    a.set_arg_ptr(2, S_DECOMP_HANDLE)
    a.call_native('fn_create_decomp', 3)
    a.store('status')
    a.load('status')
    a.jz('err_decompress')
    a.mem_load(OP_LD64, S_DECOMP_HANDLE)
    a.store('h_decomp')

    a.syscall(10, 'plain_size')
    a.store('tmp')
    a.load('tmp')
    a.jz('cab_cleanup_error')
    a.load('plain_size')
    a.jz('cab_close_success')

    a.mem_store_imm(OP_ST64, S_WRITTEN, 0)
    a.set_arg_local(0, 'h_decomp')
    a.set_arg_ptr(1, PLAIN_BASE)
    a.set_arg_local(2, 'comp_size')
    a.set_arg_ptr(3, INNER_BASE)
    a.set_arg_local(4, 'plain_size')
    a.set_arg_ptr(5, S_WRITTEN)
    a.call_native('fn_decompress', 6)
    a.store('status')

    a.set_arg_local(0, 'h_decomp')
    a.call_native('fn_close_decomp', 1)
    a.load('status')
    a.jz('err_decompress')

    a.mem_load(OP_LD64, S_WRITTEN)
    a.store('written')
    a.load('written')
    a.load('plain_size')
    a.op(OP_EQ)
    a.jz('err_decompress_size')
    a.jmp('done_success')

    a.mark('cab_cleanup_error')
    a.set_arg_local(0, 'h_decomp')
    a.call_native('fn_close_decomp', 1)
    a.jmp('err_decompress')

    a.mark('cab_close_success')
    a.set_arg_local(0, 'h_decomp')
    a.call_native('fn_close_decomp', 1)
    a.jmp('done_success')

    a.mark('raw_branch')
    a.load('comp_size')
    a.load('plain_size')
    a.op(OP_EQ)
    a.jz('err_payload_size')
    a.syscall(10, 'plain_size')
    a.store('tmp')
    a.load('tmp')
    a.jz('err_raw_copy')
    a.load('plain_size')
    a.jz('done_success')
    a.syscall(9, INNER_BASE, PLAIN_BASE, 'plain_size')
    a.store('tmp')
    a.load('tmp')
    a.jz('err_raw_copy')
    a.jmp('done_success')


def emit_errors(a):
    errors = (
        ('err_truncated', ERR_TRUNCATED),
        ('err_header', ERR_HEADER),
        ('err_size', ERR_SIZE),
        ('err_algorithm', ERR_ALGORITHM),
        ('err_too_large', ERR_TOO_LARGE),
        ('err_key', ERR_KEY),
        ('err_payload_size', ERR_PAYLOAD_SIZE),
        ('err_crypto', ERR_CRYPTO),
        ('err_decompress', ERR_DECOMPRESS),
        ('err_decompress_size', ERR_DECOMPRESS_SIZE),
        ('err_raw_copy', ERR_RAW_COPY),
    )
    for label, code in errors:
        a.mark(label)
        a.push(code)
        a.ret()
    a.mark('done_success')
    a.push(ERR_OK)
    a.ret()


def build_program():
    a = Assembler()
    emit_header_checks(a)
    emit_strings(a)
    emit_sha256(a)
    emit_aes_decrypt(a)
    emit_decompress(a)
    emit_errors(a)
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
