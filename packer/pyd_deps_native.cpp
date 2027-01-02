#ifndef ZYDIS_STATIC_BUILD
#define ZYDIS_STATIC_BUILD
#endif
#include "Zydis.h"
#include "pyd_deps_native.h"

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <map>
#include <optional>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <tuple>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace pydnat {

struct AnalysisError : std::runtime_error {
    explicit AnalysisError(const std::string& message) : std::runtime_error(message) {}
};

static std::wstring utf8_to_wide(const std::string& text) {
    if (text.empty()) {
        return std::wstring();
    }
    int count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text.data(), static_cast<int>(text.size()), nullptr, 0);
    if (count <= 0) {
        throw AnalysisError("invalid UTF-8 path");
    }
    std::wstring result(count, L'\0');
    MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text.data(), static_cast<int>(text.size()), &result[0], count);
    return result;
}

static std::string wide_to_utf8(const std::wstring& text) {
    if (text.empty()) {
        return std::string();
    }
    int count = WideCharToMultiByte(CP_UTF8, 0, text.data(), static_cast<int>(text.size()), nullptr, 0, nullptr, nullptr);
    if (count <= 0) {
        return std::string();
    }
    std::string result(count, '\0');
    WideCharToMultiByte(CP_UTF8, 0, text.data(), static_cast<int>(text.size()), &result[0], count, nullptr, nullptr);
    return result;
}

static uint16_t rd16(const std::vector<uint8_t>& data, size_t offset) {
    if (offset + 2 > data.size()) {
        throw AnalysisError("truncated file");
    }
    return static_cast<uint16_t>(data[offset]) | (static_cast<uint16_t>(data[offset + 1]) << 8);
}

static uint32_t rd32(const std::vector<uint8_t>& data, size_t offset) {
    if (offset + 4 > data.size()) {
        throw AnalysisError("truncated file");
    }
    return static_cast<uint32_t>(data[offset]) |
           (static_cast<uint32_t>(data[offset + 1]) << 8) |
           (static_cast<uint32_t>(data[offset + 2]) << 16) |
           (static_cast<uint32_t>(data[offset + 3]) << 24);
}

static uint64_t rd64(const std::vector<uint8_t>& data, size_t offset) {
    if (offset + 8 > data.size()) {
        throw AnalysisError("truncated file");
    }
    return static_cast<uint64_t>(rd32(data, offset)) |
           (static_cast<uint64_t>(rd32(data, offset + 4)) << 32);
}

static bool ends_with(const std::string& text, const std::string& suffix) {
    return text.size() >= suffix.size() &&
           text.compare(text.size() - suffix.size(), suffix.size(), suffix) == 0;
}

static bool is_identifier(const std::string& name) {
    if (name.empty()) {
        return false;
    }
    auto valid_first = [](unsigned char c) {
        return std::isalpha(c) || c == '_' || c >= 0x80;
    };
    auto valid_rest = [](unsigned char c) {
        return std::isalnum(c) || c == '_' || c >= 0x80;
    };
    if (!valid_first(static_cast<unsigned char>(name[0]))) {
        return false;
    }
    for (size_t i = 1; i < name.size(); ++i) {
        if (!valid_rest(static_cast<unsigned char>(name[i]))) {
            return false;
        }
    }
    return true;
}

static bool is_module_name(const std::string& name) {
    if (name.empty()) {
        return false;
    }
    size_t start = 0;
    while (true) {
        size_t dot = name.find('.', start);
        std::string part = dot == std::string::npos ? name.substr(start) : name.substr(start, dot - start);
        if (!is_identifier(part)) {
            return false;
        }
        if (dot == std::string::npos) {
            return true;
        }
        start = dot + 1;
    }
}

static std::vector<std::string> split_dot(const std::string& text) {
    std::vector<std::string> parts;
    size_t start = 0;
    while (true) {
        size_t dot = text.find('.', start);
        if (dot == std::string::npos) {
            parts.push_back(text.substr(start));
            break;
        }
        parts.push_back(text.substr(start, dot - start));
        start = dot + 1;
    }
    return parts;
}

static std::string join_dot(const std::vector<std::string>& parts, size_t begin = 0, size_t end = std::string::npos) {
    if (end == std::string::npos || end > parts.size()) {
        end = parts.size();
    }
    std::string result;
    for (size_t i = begin; i < end; ++i) {
        if (!result.empty()) {
            result.push_back('.');
        }
        result += parts[i];
    }
    return result;
}

// ---------------------------------------------------------------------------
// Nuitka constants blob decoder
// ---------------------------------------------------------------------------

struct Value {
    enum Type { NONE, BOOL, INT, FLOAT, STRING, BYTES, TUPLE, LIST, DICT, OTHER };
    Type type = NONE;
    bool bool_value = false;
    int64_t int_value = 0;
    std::string str_value;
    std::vector<Value> items;
};

class BlobReader {
public:
    explicit BlobReader(const std::vector<uint8_t>& data, size_t start = 0)
        : data_(data), pos_(start), last() {}

    uint8_t u8() {
        if (pos_ >= data_.size()) {
            throw AnalysisError("constants blob truncated");
        }
        return data_[pos_++];
    }

    uint64_t varint() {
        uint64_t result = 0;
        uint64_t factor = 1;
        while (true) {
            uint8_t byte = u8();
            result += static_cast<uint64_t>(byte & 127) * factor;
            if (byte < 128) {
                return result;
            }
            factor <<= 7;
        }
    }

    std::string cstr() {
        size_t end = pos_;
        while (end < data_.size() && data_[end] != 0) {
            ++end;
        }
        if (end >= data_.size()) {
            throw AnalysisError("constants blob truncated");
        }
        std::string result(reinterpret_cast<const char*>(data_.data() + pos_), end - pos_);
        pos_ = end + 1;
        return result;
    }

    std::vector<uint8_t> take(size_t size) {
        if (size > data_.size() - std::min(pos_, data_.size())) {
            throw AnalysisError("constants blob truncated");
        }
        std::vector<uint8_t> result(data_.begin() + pos_, data_.begin() + pos_ + size);
        pos_ += size;
        return result;
    }

    bool new_format = false;
    Value last;
    size_t pos() const { return pos_; }

private:
    const std::vector<uint8_t>& data_;
    size_t pos_ = 0;
};

static Value read_blob_value(BlobReader& reader, int py_version, int depth = 0) {
    if (depth > 512) {
        throw AnalysisError("constants blob nesting too deep");
    }
    uint8_t raw_tag = reader.u8();
    char tag = static_cast<char>(raw_tag);
    Value value;

    if (tag == 'p') {
        return reader.last;
    } else if (tag == 'n') {
        value.type = Value::NONE;
    } else if (tag == 't') {
        value.type = Value::BOOL;
        value.bool_value = true;
    } else if (tag == 'F') {
        value.type = Value::BOOL;
        value.bool_value = false;
    } else if (tag == 'T' || tag == 'L' || tag == 'S' || tag == 'P') {
        uint64_t count = reader.varint();
        if (count > 10000000ULL) {
            throw AnalysisError("constants blob count too large");
        }
        value.type = (tag == 'T') ? Value::TUPLE : Value::LIST;
        value.items.reserve(static_cast<size_t>(count));
        for (uint64_t i = 0; i < count; ++i) {
            value.items.push_back(read_blob_value(reader, py_version, depth + 1));
        }
    } else if (tag == 'U') {
        value.type = Value::DICT;
    } else if (tag == 'D' || tag == 'N') {
        uint64_t count = reader.varint();
        if (reader.new_format) {
            ++count;
        }
        if (count > 10000000ULL) {
            throw AnalysisError("constants blob count too large");
        }
        for (uint64_t i = 0; i < count; ++i) {
            read_blob_value(reader, py_version, depth + 1);
        }
        for (uint64_t i = 0; i < count; ++i) {
            read_blob_value(reader, py_version, depth + 1);
        }
        value.type = Value::DICT;
    } else if (tag == 'R' || tag == 'e') {
        uint64_t count = reader.varint();
        if (count > 10000000ULL) {
            throw AnalysisError("constants blob count too large");
        }
        for (uint64_t i = 0; i < count; ++i) {
            read_blob_value(reader, py_version, depth + 1);
        }
        for (uint64_t i = 0; i < count; ++i) {
            read_blob_value(reader, py_version, depth + 1);
        }
        value.type = Value::DICT;
    } else if (tag == 'V') {
        uint64_t packed = reader.varint();
        uint64_t prefix_count = packed >> 5;
        uint64_t suffix_count = packed & 31;
        value.type = Value::TUPLE;
        for (uint64_t i = 0; i < prefix_count; ++i) {
            value.items.push_back(read_blob_value(reader, py_version, depth + 1));
        }
        for (uint64_t i = 0; i < suffix_count; ++i) {
            Value item;
            item.type = Value::STRING;
            item.str_value.push_back(static_cast<char>('a' + i));
            value.items.push_back(std::move(item));
        }
    } else if (tag == 'l' || tag == 'i') {
        value.type = Value::INT;
        value.int_value = static_cast<int64_t>(reader.varint());
    } else if (tag == 'q' || tag == 'I') {
        value.type = Value::INT;
        value.int_value = -static_cast<int64_t>(reader.varint());
    } else if (tag == 'g' || tag == 'G') {
        uint64_t count = reader.varint();
        uint64_t total = 0;
        for (uint64_t i = 0; i < count; ++i) {
            total = (total << 31) + reader.varint();
        }
        value.type = Value::INT;
        value.int_value = static_cast<int64_t>(tag == 'G' ? (0ULL - total) : total);
    } else if (tag == 'f') {
        reader.take(8);
        value.type = Value::FLOAT;
    } else if (tag == 'j') {
        reader.take(16);
        value.type = Value::FLOAT;
    } else if (tag == 'J') {
        read_blob_value(reader, py_version, depth + 1);
        read_blob_value(reader, py_version, depth + 1);
        value.type = Value::FLOAT;
    } else if (tag == 'c' || tag == 'd' || tag == 'b' || tag == 'B' || tag == 'X') {
        if (tag == 'c') {
            value.str_value = reader.cstr();
        } else if (tag == 'd') {
            auto bytes = reader.take(1);
            value.str_value.assign(reinterpret_cast<const char*>(bytes.data()), bytes.size());
        } else {
            uint64_t count = (tag == 'X') ? reader.varint() : reader.varint();
            auto bytes = reader.take(static_cast<size_t>(count));
            value.str_value.assign(reinterpret_cast<const char*>(bytes.data()), bytes.size());
        }
        value.type = Value::BYTES;
    } else if (tag == 'a' || tag == 'u') {
        value.type = Value::STRING;
        value.str_value = reader.cstr();
    } else if (tag == 'w') {
        auto bytes = reader.take(1);
        value.type = Value::STRING;
        value.str_value.assign(reinterpret_cast<const char*>(bytes.data()), bytes.size());
    } else if (tag == 'v') {
        uint64_t count = reader.varint();
        auto bytes = reader.take(static_cast<size_t>(count));
        value.type = Value::STRING;
        value.str_value.assign(reinterpret_cast<const char*>(bytes.data()), bytes.size());
    } else if (tag == 's') {
        value.type = Value::STRING;
    } else if (tag == ':' || tag == ';') {
        read_blob_value(reader, py_version, depth + 1);
        read_blob_value(reader, py_version, depth + 1);
        read_blob_value(reader, py_version, depth + 1);
        value.type = Value::OTHER;
    } else if (tag == 'M' || tag == 'Q' || tag == 'Z') {
        reader.u8();
        value.type = Value::OTHER;
    } else if (tag == 'O' || tag == 'E') {
        reader.cstr();
        value.type = Value::OTHER;
    } else if (tag == 'A') {
        read_blob_value(reader, py_version, depth + 1);
        read_blob_value(reader, py_version, depth + 1);
        value.type = Value::OTHER;
    } else if (tag == 'H') {
        read_blob_value(reader, py_version, depth + 1);
        value.type = Value::OTHER;
    } else if (tag == 'C') {
        uint64_t flags = reader.varint();
        read_blob_value(reader, py_version, depth + 1);
        reader.varint();
        read_blob_value(reader, py_version, depth + 1);
        reader.varint();
        uint64_t flag_base = 1;
        if (py_version >= 0x3B0) {
            if (flags & flag_base) {
                read_blob_value(reader, py_version, depth + 1);
            }
            flag_base <<= 1;
        }
        if (flags & flag_base) {
            read_blob_value(reader, py_version, depth + 1);
        }
        flag_base <<= 1;
        if (flags & flag_base) {
            reader.varint();
        }
        flag_base <<= 1;
        if (py_version >= 0x380 && (flags & flag_base)) {
            reader.varint();
        }
        value.type = Value::OTHER;
    } else if (tag == 'K') {
        reader.varint();
        value.type = Value::OTHER;
    } else if (tag == 'W') {
        uint64_t flags = reader.varint();
        read_blob_value(reader, py_version, depth + 1);
        reader.varint();
        read_blob_value(reader, py_version, depth + 1);
        if (flags & 1) {
            read_blob_value(reader, py_version, depth + 1);
        }
        value.type = Value::OTHER;
    } else if (tag == 'Y') {
        uint64_t flags = reader.varint();
        reader.varint();
        read_blob_value(reader, py_version, depth + 1);
        if (flags & 1) {
            read_blob_value(reader, py_version, depth + 1);
        }
        if (flags & 2) {
            read_blob_value(reader, py_version, depth + 1);
        }
        value.type = Value::OTHER;
    } else {
        throw AnalysisError("unknown constants blob tag at offset " + std::to_string(reader.pos() - 1));
    }

    reader.last = value;
    return value;
}

static std::vector<Value> decode_chunk(const std::vector<uint8_t>& chunk, int py_version, bool new_format) {
    if (chunk.size() < 2) {
        throw AnalysisError("constants chunk truncated");
    }
    uint16_t count = static_cast<uint16_t>(chunk[0]) | (static_cast<uint16_t>(chunk[1]) << 8);
    BlobReader reader(chunk, 2);
    reader.new_format = new_format;
    std::vector<Value> values;
    values.reserve(count);
    for (uint16_t i = 0; i < count; ++i) {
        values.push_back(read_blob_value(reader, py_version));
    }
    return values;
}

static std::optional<std::vector<uint8_t>> parse_raw_chunk_stream(const std::vector<uint8_t>& data, size_t start) {
    size_t pos = start;
    struct ChunkSpan {
        std::string name;
        size_t begin;
        size_t end;
    };
    std::vector<ChunkSpan> chunks;
    while (pos < data.size() && chunks.size() < 10000) {
        size_t limit = std::min(data.size(), pos + 256);
        size_t end = pos;
        while (end < limit && data[end] != 0) {
            ++end;
        }
        if (end >= limit) {
            break;
        }
        std::string raw_name(reinterpret_cast<const char*>(data.data() + pos), end - pos);
        bool printable = true;
        for (unsigned char c : raw_name) {
            if (c < 32 || c > 126) {
                printable = false;
                break;
            }
        }
        if (!printable) {
            break;
        }
        if (end + 5 > data.size()) {
            break;
        }
        uint32_t size = rd32(data, end + 1);
        if (size == 0 && raw_name.empty()) {
            break;
        }
        if (size > 0x7FFFFFFFU || end + 5 + static_cast<size_t>(size) > data.size()) {
            break;
        }
        chunks.push_back({raw_name, end + 5, end + 5 + static_cast<size_t>(size)});
        pos = end + 5 + static_cast<size_t>(size);
    }
    if (chunks.size() < 3 || chunks[0].name != ".bytecode" || chunks[1].name != "") {
        return std::nullopt;
    }
    bool has_module = false;
    for (const auto& chunk : chunks) {
        if (!chunk.name.empty() && chunk.name != ".bytecode") {
            has_module = true;
            break;
        }
    }
    if (!has_module) {
        return std::nullopt;
    }
    size_t last_end = chunks.back().end;
    return std::vector<uint8_t>(data.begin() + start, data.begin() + last_end);
}

static uint32_t crc32_bytes(const uint8_t* data, size_t size) {
    static uint32_t table[256];
    static bool table_ready = false;
    if (!table_ready) {
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t c = i;
            for (int k = 0; k < 8; ++k) {
                c = (c & 1) ? (0xEDB88320U ^ (c >> 1)) : (c >> 1);
            }
            table[i] = c;
        }
        table_ready = true;
    }
    uint32_t crc = 0xFFFFFFFFU;
    for (size_t i = 0; i < size; ++i) {
        crc = table[(crc ^ data[i]) & 0xFF] ^ (crc >> 8);
    }
    return crc ^ 0xFFFFFFFFU;
}

static size_t find_bytes(const std::vector<uint8_t>& data, const char* needle, size_t needle_len, size_t start, size_t end) {
    if (needle_len == 0 || data.size() < needle_len) {
        return std::string::npos;
    }
    if (end > data.size()) {
        end = data.size();
    }
    if (start > end || end - start < needle_len) {
        return std::string::npos;
    }
    const uint8_t* base = data.data();
    for (size_t i = start; i + needle_len <= end; ++i) {
        if (base[i] == static_cast<uint8_t>(needle[0]) && memcmp(base + i, needle, needle_len) == 0) {
            return i;
        }
    }
    return std::string::npos;
}

static std::optional<std::vector<uint8_t>> find_nuitka_constants_blob(const std::vector<uint8_t>& data) {
    static const char needle[] = ".bytecode";
    const size_t needle_len = 10;
    size_t pos = 0;
    while (true) {
        size_t index = find_bytes(data, needle, needle_len, pos, data.size());
        if (index == std::string::npos) {
            break;
        }
        pos = index + 1;
        if (index < 8) {
            continue;
        }
        size_t start = index - 8;
        uint32_t expected_crc = rd32(data, start);
        uint32_t size = rd32(data, start + 4);
        if (size == 0 || static_cast<uint64_t>(start) + 8 + size > data.size()) {
            continue;
        }
        uint32_t actual = crc32_bytes(data.data() + start + 8, size);
        if (actual != expected_crc) {
            continue;
        }
        return std::vector<uint8_t>(data.begin() + start, data.begin() + start + 8 + size);
    }

    pos = 0;
    while (true) {
        size_t index = find_bytes(data, needle, needle_len, pos, data.size());
        if (index == std::string::npos) {
            return std::nullopt;
        }
        pos = index + 1;
        auto raw = parse_raw_chunk_stream(data, index);
        if (raw.has_value()) {
            return raw;
        }
    }
}

struct Chunk {
    std::string name;
    std::vector<uint8_t> data;
};

static std::vector<Chunk> parse_nuitka_constants_blob(const std::vector<uint8_t>& blob) {
    std::vector<Chunk> chunks;
    size_t pos = 0;
    if (!(blob.size() >= 10 && memcmp(blob.data(), ".bytecode\0", 10) == 0)) {
        pos = 8;
    }
    while (pos < blob.size()) {
        size_t end = pos;
        while (end < blob.size() && blob[end] != 0) {
            ++end;
        }
        if (end >= blob.size()) {
            throw AnalysisError("constants blob truncated");
        }
        std::string name(reinterpret_cast<const char*>(blob.data() + pos), end - pos);
        pos = end + 1;
        if (pos + 4 > blob.size()) {
            throw AnalysisError("constants blob truncated");
        }
        uint32_t size = rd32(blob, pos);
        pos += 4;
        if (pos + size > blob.size()) {
            throw AnalysisError("constants blob truncated");
        }
        Chunk chunk;
        chunk.name = name;
        chunk.data.assign(blob.begin() + pos, blob.begin() + pos + size);
        bool replaced = false;
        for (auto& existing : chunks) {
            if (existing.name == name) {
                existing.data = std::move(chunk.data);
                replaced = true;
                break;
            }
        }
        if (!replaced) {
            chunks.push_back(std::move(chunk));
        }
        pos += size;
    }
    return chunks;
}

static int python_version_from_filename(const std::string& path) {
    std::string base = wide_to_utf8(std::filesystem::path(utf8_to_wide(path)).filename().wstring());
    for (char& c : base) {
        c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    }
    size_t pos = 0;
    while ((pos = base.find("cp", pos)) != std::string::npos) {
        size_t digit = pos + 2;
        if (digit + 1 < base.size() && std::isdigit(static_cast<unsigned char>(base[digit])) &&
            std::isdigit(static_cast<unsigned char>(base[digit + 1]))) {
            int major = base[digit] - '0';
            size_t end = digit + 1;
            while (end < base.size() && std::isdigit(static_cast<unsigned char>(base[end]))) {
                ++end;
            }
            int minor = std::atoi(base.substr(digit + 1, end - digit - 1).c_str());
            return (major << 8) | minor;
        }
        pos += 2;
    }
    return 0x380;
}

// ---------------------------------------------------------------------------
// PE parsing / Zydis disassembly
// ---------------------------------------------------------------------------

struct Operand {
    enum Type { NONE = 0, REG = 1, MEM = 2, IMM = 3 };
    Type type = NONE;
    uint8_t actions = 0;
    ZydisRegister reg = ZYDIS_REGISTER_NONE;
    uint64_t imm = 0;
    int64_t imm_signed = 0;
    ZydisRegister mem_base = ZYDIS_REGISTER_NONE;
    ZydisRegister mem_index = ZYDIS_REGISTER_NONE;
    int64_t mem_disp = 0;
    uint8_t mem_scale = 0;
};

struct Instruction {
    uint64_t address = 0;
    uint8_t size = 0;
    ZydisMnemonic mnemonic = ZYDIS_MNEMONIC_INVALID;
    const char* mnemonic_str = "";
    uint8_t op_count = 0;
    Operand ops[10];
};

struct Function {
    uint64_t begin = 0;
    uint64_t end = 0;
    std::vector<Instruction> insns;
    std::unordered_map<uint64_t, size_t> addr_to_index;
};

struct Section {
    std::string name;
    uint32_t va = 0;
    uint32_t vsize = 0;
    uint32_t rptr = 0;
    uint32_t rsize = 0;
    uint64_t abs = 0;
};

static ZydisRegister canonical_reg(ZydisRegister reg) {
    if (reg == ZYDIS_REGISTER_NONE) {
        return reg;
    }
    ZydisRegister enclosing = ZydisRegisterGetLargestEnclosing(ZYDIS_MACHINE_MODE_LONG_64, reg);
    return enclosing == ZYDIS_REGISTER_NONE ? reg : enclosing;
}

static bool is_call_instruction(const Instruction& ins) {
    return ins.mnemonic == ZYDIS_MNEMONIC_CALL;
}

static bool is_call_direct(const Instruction& ins) {
    return ins.mnemonic == ZYDIS_MNEMONIC_CALL && ins.op_count >= 1 && ins.ops[0].type == Operand::IMM;
}

static bool writes_reg(const Instruction& ins, ZydisRegister target_canonical) {
    for (uint8_t i = 0; i < ins.op_count; ++i) {
        const Operand& op = ins.ops[i];
        if (op.type == Operand::REG && (op.actions & ZYDIS_OPERAND_ACTION_MASK_WRITE) != 0 &&
            canonical_reg(op.reg) == target_canonical) {
            return true;
        }
    }
    if (target_canonical == ZYDIS_REGISTER_RSP) {
        switch (ins.mnemonic) {
            case ZYDIS_MNEMONIC_CALL:
            case ZYDIS_MNEMONIC_RET:
            case ZYDIS_MNEMONIC_PUSH:
            case ZYDIS_MNEMONIC_POP:
            case ZYDIS_MNEMONIC_LEAVE:
            case ZYDIS_MNEMONIC_ENTER:
            case ZYDIS_MNEMONIC_IRET:
            case ZYDIS_MNEMONIC_IRETD:
            case ZYDIS_MNEMONIC_IRETQ:
                return true;
            default:
                break;
        }
    }
    return false;
}

static bool mnemonic_in(const Instruction& ins, std::initializer_list<ZydisMnemonic> values) {
    for (ZydisMnemonic value : values) {
        if (ins.mnemonic == value) {
            return true;
        }
    }
    return false;
}

class PEImage {
public:
    std::vector<uint8_t> data;
    std::string path;
    uint64_t image_base = 0;
    std::vector<Section> sections;
    uint32_t dirs[16][2]{};
    std::unordered_map<uint64_t, std::string> iat;
    std::vector<std::pair<std::string, uint64_t>> export_list;
    std::vector<Function> functions;

    explicit PEImage(const std::string& utf8_path) : path(utf8_path) {
        std::wstring wpath = utf8_to_wide(utf8_path);
        std::ifstream stream(wpath, std::ios::binary);
        if (!stream) {
            throw AnalysisError("failed to open .pyd file");
        }
        stream.seekg(0, std::ios::end);
        std::streamoff size = stream.tellg();
        stream.seekg(0, std::ios::beg);
        if (size < 0) {
            throw AnalysisError("failed to read .pyd file");
        }
        data.resize(static_cast<size_t>(size));
        if (size > 0) {
            stream.read(reinterpret_cast<char*>(data.data()), size);
            if (!stream) {
                throw AnalysisError("failed to read .pyd file");
            }
        }
        if (data.size() < 0x40) {
            throw AnalysisError("not a PE file");
        }
        uint32_t e_lfanew = rd32(data, 0x3C);
        if (e_lfanew + 4 > data.size() || memcmp(data.data() + e_lfanew, "PE\0\0", 4) != 0) {
            throw AnalysisError("not a PE file");
        }
        size_t coff = static_cast<size_t>(e_lfanew) + 4;
        if (coff + 20 > data.size()) {
            throw AnalysisError("truncated PE file");
        }
        uint16_t nsec = rd16(data, coff + 2);
        uint16_t opt_size = rd16(data, coff + 16);
        size_t opt = coff + 20;
        if (opt + 2 > data.size()) {
            throw AnalysisError("truncated PE file");
        }
        uint16_t magic = rd16(data, opt);
        if (magic != 0x20B) {
            throw AnalysisError("only PE32+ (x64) .pyd files are supported");
        }
        if (opt + 120 > data.size()) {
            throw AnalysisError("truncated PE file");
        }
        image_base = rd64(data, opt + 24);
        size_t sec_off = opt + opt_size;
        for (uint16_t i = 0; i < nsec; ++i) {
            size_t off = sec_off + static_cast<size_t>(i) * 40;
            if (off + 40 > data.size()) {
                throw AnalysisError("truncated PE file");
            }
            Section section;
            size_t name_len = 0;
            while (name_len < 8 && data[off + name_len] != 0) {
                ++name_len;
            }
            section.name.assign(reinterpret_cast<const char*>(data.data() + off), name_len);
            section.vsize = rd32(data, off + 8);
            section.va = rd32(data, off + 12);
            section.rsize = rd32(data, off + 16);
            section.rptr = rd32(data, off + 20);
            section.abs = image_base + section.va;
            sections.push_back(section);
        }
        size_t dd = opt + 112;
        for (int i = 0; i < 16; ++i) {
            dirs[i][0] = rd32(data, dd + i * 8);
            dirs[i][1] = rd32(data, dd + i * 8 + 4);
        }
        parse_iat();
        parse_exports();
        disassemble_functions();
    }

    std::optional<size_t> rva_to_off(uint64_t rva, bool for_read = true) const {
        for (const auto& section : sections) {
            uint64_t limit = std::max(section.vsize, section.rsize);
            if (rva >= section.va && rva < static_cast<uint64_t>(section.va) + limit) {
                uint64_t delta = rva - section.va;
                if (for_read && delta >= section.rsize) {
                    return std::nullopt;
                }
                return static_cast<size_t>(section.rptr + delta);
            }
        }
        return std::nullopt;
    }

    std::optional<size_t> va_to_off(uint64_t va, bool for_read = true) const {
        if (va < image_base) {
            return std::nullopt;
        }
        return rva_to_off(va - image_base, for_read);
    }

    const Section* section_for_va(uint64_t va) const {
        for (const auto& section : sections) {
            uint64_t limit = std::max(section.vsize, section.rsize);
            if (va >= section.abs && va < section.abs + limit) {
                return &section;
            }
        }
        return nullptr;
    }

    std::string basename_utf8() const {
        return wide_to_utf8(std::filesystem::path(utf8_to_wide(path)).filename().wstring());
    }

private:
    void parse_iat() {
        uint32_t imp_rva = dirs[1][0];
        if (!imp_rva) {
            return;
        }
        auto off_opt = rva_to_off(imp_rva);
        if (!off_opt.has_value()) {
            return;
        }
        size_t off = *off_opt;
        while (off + 20 <= data.size()) {
            uint32_t ilt = rd32(data, off);
            uint32_t name_rva = rd32(data, off + 12);
            uint32_t iat_rva = rd32(data, off + 16);
            if (!name_rva) {
                break;
            }
            auto name_off_opt = rva_to_off(name_rva);
            if (!name_off_opt.has_value()) {
                break;
            }
            size_t name_off = *name_off_opt;
            size_t name_end = name_off;
            while (name_end < data.size() && data[name_end] != 0) {
                ++name_end;
            }
            if (name_end >= data.size()) {
                break;
            }
            std::string dll(reinterpret_cast<const char*>(data.data() + name_off), name_end - name_off);
            uint32_t thunk_rva = ilt ? ilt : iat_rva;
            auto thunk_off_opt = rva_to_off(thunk_rva);
            if (!thunk_off_opt.has_value()) {
                break;
            }
            size_t thunk_off = *thunk_off_opt;
            uint32_t current_rva = iat_rva;
            while (thunk_off + 8 <= data.size()) {
                uint64_t value = rd64(data, thunk_off);
                if (!value) {
                    break;
                }
                std::string func;
                if (value >> 63) {
                    char buf[32];
                    snprintf(buf, sizeof(buf), "ord%llu", static_cast<unsigned long long>(value & 0xFFFF));
                    func = buf;
                } else {
                    auto hint_off_opt = rva_to_off(value & 0x7FFFFFFFULL);
                    if (!hint_off_opt.has_value()) {
                        break;
                    }
                    size_t hint_off = *hint_off_opt;
                    if (hint_off + 2 > data.size()) {
                        break;
                    }
                    size_t end = hint_off + 2;
                    while (end < data.size() && data[end] != 0) {
                        ++end;
                    }
                    if (end >= data.size()) {
                        break;
                    }
                    func.assign(reinterpret_cast<const char*>(data.data() + hint_off + 2), end - (hint_off + 2));
                }
                iat[image_base + current_rva] = dll + "!" + func;
                thunk_off += 8;
                current_rva += 8;
            }
            off += 20;
        }
    }

    void parse_exports() {
        uint32_t exp_rva = dirs[0][0];
        if (!exp_rva) {
            return;
        }
        auto off_opt = rva_to_off(exp_rva);
        if (!off_opt.has_value()) {
            return;
        }
        size_t off = *off_opt;
        if (off + 40 > data.size()) {
            return;
        }
        uint32_t num_names = rd32(data, off + 24);
        uint32_t funcs_rva = rd32(data, off + 28);
        uint32_t names_rva = rd32(data, off + 32);
        uint32_t ords_rva = rd32(data, off + 36);
        auto funcs_off = rva_to_off(funcs_rva);
        auto names_off = rva_to_off(names_rva);
        auto ords_off = rva_to_off(ords_rva);
        if (!funcs_off.has_value() || !names_off.has_value() || !ords_off.has_value()) {
            return;
        }
        for (uint32_t i = 0; i < num_names; ++i) {
            if (*names_off + static_cast<size_t>(i) * 4 + 4 > data.size() ||
                *ords_off + static_cast<size_t>(i) * 2 + 2 > data.size()) {
                break;
            }
            uint32_t name_rva = rd32(data, *names_off + static_cast<size_t>(i) * 4);
            auto name_off_opt = rva_to_off(name_rva);
            if (!name_off_opt.has_value()) {
                continue;
            }
            size_t name_off = *name_off_opt;
            size_t name_end = name_off;
            while (name_end < data.size() && data[name_end] != 0) {
                ++name_end;
            }
            if (name_end >= data.size()) {
                continue;
            }
            std::string name(reinterpret_cast<const char*>(data.data() + name_off), name_end - name_off);
            uint16_t ordinal = rd16(data, *ords_off + static_cast<size_t>(i) * 2);
            if (*funcs_off + static_cast<size_t>(ordinal) * 4 + 4 > data.size()) {
                continue;
            }
            uint32_t func_rva = rd32(data, *funcs_off + static_cast<size_t>(ordinal) * 4);
            export_list.emplace_back(name, image_base + func_rva);
        }
    }

    void disassemble_functions() {
        ZydisDecoder decoder;
        if (!ZYAN_SUCCESS(ZydisDecoderInit(&decoder, ZYDIS_MACHINE_MODE_LONG_64, ZYDIS_STACK_WIDTH_64))) {
            throw AnalysisError("failed to initialize Zydis decoder");
        }
        std::vector<std::pair<uint64_t, uint64_t>> func_ranges;
        uint32_t pdata_rva = dirs[3][0];
        uint32_t pdata_size = dirs[3][1];
        if (pdata_rva && pdata_size) {
            auto pdata_off = rva_to_off(pdata_rva);
            if (pdata_off.has_value()) {
                size_t count = pdata_size / 12;
                for (size_t i = 0; i < count; ++i) {
                    size_t pos = *pdata_off + i * 12;
                    if (pos + 12 > data.size()) {
                        break;
                    }
                    uint32_t begin = rd32(data, pos);
                    uint32_t end = rd32(data, pos + 4);
                    if (begin && end > begin) {
                        func_ranges.emplace_back(image_base + begin, image_base + end);
                    }
                }
            }
        }
        if (func_ranges.empty()) {
            for (const auto& section : sections) {
                if (section.name == ".text") {
                    func_ranges.emplace_back(section.abs, section.abs + section.rsize);
                    break;
                }
            }
        }
        std::sort(func_ranges.begin(), func_ranges.end());
        func_ranges.erase(std::unique(func_ranges.begin(), func_ranges.end()), func_ranges.end());

        struct RawFunction {
            uint64_t begin;
            uint64_t end;
            std::vector<Instruction> insns;
        };
        std::vector<RawFunction> raw_functions;
        for (const auto& range : func_ranges) {
            auto off_opt = va_to_off(range.first);
            if (!off_opt.has_value() || *off_opt > data.size()) {
                continue;
            }
            size_t off = *off_opt;
            uint64_t requested = range.second > range.first ? range.second - range.first : 0;
            uint64_t available = data.size() - off;
            size_t size = static_cast<size_t>(std::min(requested, available));
            if (size == 0) {
                continue;
            }
            RawFunction raw;
            raw.begin = range.first;
            raw.end = range.second;
            size_t pos = 0;
            while (pos < size) {
                ZydisDecodedInstruction decoded;
                ZydisDecodedOperand decoded_ops[ZYDIS_MAX_OPERAND_COUNT];
                ZyanStatus status = ZydisDecoderDecodeFull(
                    &decoder, data.data() + off + pos, static_cast<ZyanUSize>(size - pos), &decoded, decoded_ops);
                if (!ZYAN_SUCCESS(status) || decoded.length == 0) {
                    break;
                }
                Instruction ins;
                ins.address = range.first + pos;
                ins.size = decoded.length;
                ins.mnemonic = decoded.mnemonic;
                ins.mnemonic_str = ZydisMnemonicGetString(decoded.mnemonic);
                if (!ins.mnemonic_str) {
                    ins.mnemonic_str = "";
                }
                uint8_t count = decoded.operand_count_visible;
                if (count > 10) {
                    count = 10;
                }
                ins.op_count = count;
                for (uint8_t i = 0; i < count; ++i) {
                    const ZydisDecodedOperand& src = decoded_ops[i];
                    Operand& dst = ins.ops[i];
                    if (src.type == ZYDIS_OPERAND_TYPE_REGISTER) {
                        dst.type = Operand::REG;
                        dst.actions = src.actions;
                        dst.reg = src.reg.value;
                    } else if (src.type == ZYDIS_OPERAND_TYPE_MEMORY) {
                        dst.type = Operand::MEM;
                        dst.actions = src.actions;
                        dst.mem_base = src.mem.base;
                        dst.mem_index = src.mem.index;
                        dst.mem_disp = src.mem.disp.value;
                        dst.mem_scale = src.mem.scale;
                    } else if (src.type == ZYDIS_OPERAND_TYPE_IMMEDIATE) {
                        dst.type = Operand::IMM;
                        dst.actions = src.actions;
                        if (src.imm.is_relative) {
                            int64_t target = static_cast<int64_t>(ins.address + ins.size) + src.imm.value.s;
                            dst.imm = static_cast<uint64_t>(target);
                            dst.imm_signed = target;
                        } else {
                            dst.imm = src.imm.value.u;
                            dst.imm_signed = src.imm.value.s;
                        }
                    } else {
                        dst.type = Operand::NONE;
                    }
                }
                raw.insns.push_back(std::move(ins));
                pos += decoded.length;
            }
            if (!raw.insns.empty()) {
                raw_functions.push_back(std::move(raw));
            }
        }

        auto is_terminator = [](const Instruction& ins) {
            return mnemonic_in(ins, {ZYDIS_MNEMONIC_RET, ZYDIS_MNEMONIC_JMP, ZYDIS_MNEMONIC_INT3,
                                     ZYDIS_MNEMONIC_UD2, ZYDIS_MNEMONIC_HLT, ZYDIS_MNEMONIC_IRET,
                                     ZYDIS_MNEMONIC_IRETD, ZYDIS_MNEMONIC_IRETQ});
        };
        for (auto& raw : raw_functions) {
            if (!functions.empty() && functions.back().end == raw.begin &&
                !is_terminator(functions.back().insns.back())) {
                functions.back().end = raw.end;
                functions.back().insns.insert(functions.back().insns.end(),
                                              std::make_move_iterator(raw.insns.begin()),
                                              std::make_move_iterator(raw.insns.end()));
            } else {
                Function func;
                func.begin = raw.begin;
                func.end = raw.end;
                func.insns = std::move(raw.insns);
                functions.push_back(std::move(func));
            }
        }
        for (auto& func : functions) {
            func.addr_to_index.reserve(func.insns.size());
            for (size_t i = 0; i < func.insns.size(); ++i) {
                func.addr_to_index[func.insns[i].address] = i;
            }
        }
    }
};

// ---------------------------------------------------------------------------
// Symbolic helpers
// ---------------------------------------------------------------------------

struct Symbol {
    enum Kind { K_CONST, K_ADDR, K_IAT, K_IMM, K_GLOBAL, K_STACKADDR };
    Kind kind = K_IMM;
    int64_t index = 0;
    uint64_t addr = 0;
    int64_t imm = 0;
    std::string iat_name;

    static Symbol make_const(int64_t idx) {
        Symbol s;
        s.kind = K_CONST;
        s.index = idx;
        return s;
    }
    static Symbol make_addr(uint64_t value) {
        Symbol s;
        s.kind = K_ADDR;
        s.addr = value;
        return s;
    }
    static Symbol make_iat(const std::string& name) {
        Symbol s;
        s.kind = K_IAT;
        s.iat_name = name;
        return s;
    }
    static Symbol make_imm(int64_t value) {
        Symbol s;
        s.kind = K_IMM;
        s.imm = value;
        return s;
    }
    static Symbol make_global(int64_t idx) {
        Symbol s;
        s.kind = K_GLOBAL;
        s.index = idx;
        return s;
    }
    static Symbol make_stackaddr(int64_t value) {
        Symbol s;
        s.kind = K_STACKADDR;
        s.imm = value;
        return s;
    }
};

using OptSymbol = std::optional<Symbol>;

static bool is_py_none(const OptSymbol& value) {
    if (!value.has_value() || value->kind != Symbol::K_IAT) {
        return false;
    }
    return ends_with(value->iat_name, "_Py_NoneStruct");
}

static bool is_tuple_of_str(const Value& value) {
    if (value.type != Value::TUPLE && value.type != Value::LIST) {
        return false;
    }
    for (const auto& item : value.items) {
        if (item.type != Value::STRING) {
            return false;
        }
    }
    return true;
}

static std::vector<std::string> value_to_str_list(const Value& value) {
    std::vector<std::string> result;
    for (const auto& item : value.items) {
        result.push_back(item.str_value);
    }
    return result;
}

static bool is_const_range_va(uint64_t addr, uint64_t mod_consts, size_t num_consts, uint64_t* out_index = nullptr) {
    uint64_t hi = mod_consts + static_cast<uint64_t>(num_consts) * 8;
    if (addr >= mod_consts && addr < hi) {
        uint64_t delta = addr - mod_consts;
        if (delta % 8 == 0) {
            if (out_index) {
                *out_index = delta / 8;
            }
            return true;
        }
    }
    return false;
}

static bool symbol_text_value(const OptSymbol& sym, const std::vector<Value>& consts,
                              const std::vector<Value>& global_consts, Value& out) {
    if (!sym.has_value()) {
        return false;
    }
    if (sym->kind == Symbol::K_CONST) {
        if (sym->index < 0 || static_cast<size_t>(sym->index) >= consts.size()) {
            return false;
        }
        out = consts[static_cast<size_t>(sym->index)];
        return true;
    }
    if (sym->kind == Symbol::K_GLOBAL) {
        if (sym->index < 0 || static_cast<size_t>(sym->index) >= global_consts.size()) {
            return false;
        }
        out = global_consts[static_cast<size_t>(sym->index)];
        return true;
    }
    return false;
}

struct ImportSite {
    size_t func_index = 0;
    size_t call_index = 0;
    uint64_t call_addr = 0;
    std::string name;
    std::vector<std::string> fromlist;
    int64_t level = 0;
    bool level_is_addr = false;
    bool hard = false;
};

static OptSymbol classify_rip_value(const PEImage& pe, uint64_t addr, const std::vector<Value>& consts,
                                    uint64_t mod_consts, const std::optional<uint64_t>& global_base,
                                    const std::vector<Value>& global_consts) {
    uint64_t idx = 0;
    if (is_const_range_va(addr, mod_consts, consts.size(), &idx)) {
        return Symbol::make_const(static_cast<int64_t>(idx));
    }
    auto iat_it = pe.iat.find(addr);
    if (iat_it != pe.iat.end()) {
        return Symbol::make_iat(iat_it->second);
    }
    if (global_base.has_value() && !global_consts.empty()) {
        if (addr >= *global_base) {
            uint64_t delta = addr - *global_base;
            if (delta % 8 == 0) {
                uint64_t gidx = delta / 8;
                if (gidx < global_consts.size()) {
                    return Symbol::make_global(static_cast<int64_t>(gidx));
                }
            }
        }
    }
    return Symbol::make_addr(addr);
}

static OptSymbol resolve_reg_symbol(const PEImage& pe, const std::vector<Instruction>& insns, size_t index,
                                    ZydisRegister reg_id, const std::vector<Value>& consts, uint64_t mod_consts,
                                    const std::optional<uint64_t>& global_base,
                                    const std::vector<Value>& global_consts, int depth = 0) {
    if (depth > 6 || index == 0) {
        return std::nullopt;
    }
    ZydisRegister target = canonical_reg(reg_id);
    size_t start = index - 1;
    size_t lower = index >= 500 ? index - 499 : 0;
    for (size_t p = start + 1; p > lower; ) {
        --p;
        const Instruction& ins = insns[p];
        if (!writes_reg(ins, target)) {
            continue;
        }
        if (ins.op_count != 2 || ins.ops[0].type != Operand::REG) {
            return std::nullopt;
        }
        if (ins.mnemonic == ZYDIS_MNEMONIC_MOV) {
            const Operand& src = ins.ops[1];
            if (src.type == Operand::MEM && src.mem_base == ZYDIS_REGISTER_RIP &&
                src.mem_index == ZYDIS_REGISTER_NONE) {
                uint64_t addr = ins.address + ins.size + static_cast<uint64_t>(src.mem_disp);
                return classify_rip_value(pe, addr, consts, mod_consts, global_base, global_consts);
            }
            if (src.type == Operand::REG) {
                return resolve_reg_symbol(pe, insns, p, src.reg, consts, mod_consts, global_base, global_consts, depth + 1);
            }
            if (src.type == Operand::IMM) {
                return Symbol::make_imm(src.imm_signed);
            }
            return std::nullopt;
        }
        if (ins.mnemonic == ZYDIS_MNEMONIC_LEA) {
            const Operand& mem = ins.ops[1];
            if (mem.type == Operand::MEM && mem.mem_base == ZYDIS_REGISTER_RIP) {
                uint64_t addr = ins.address + ins.size + static_cast<uint64_t>(mem.mem_disp);
                return Symbol::make_addr(addr);
            }
            if (mem.type == Operand::MEM && mem.mem_base == ZYDIS_REGISTER_RSP &&
                mem.mem_index == ZYDIS_REGISTER_NONE) {
                return Symbol::make_stackaddr(mem.mem_disp);
            }
            return std::nullopt;
        }
        if (ins.mnemonic == ZYDIS_MNEMONIC_XOR && ins.op_count == 2 &&
            ins.ops[0].type == Operand::REG && ins.ops[1].type == Operand::REG &&
            ins.ops[0].reg == ins.ops[1].reg) {
            return Symbol::make_imm(0);
        }
        return std::nullopt;
    }
    return std::nullopt;
}

static OptSymbol stack_slot_symbol(const PEImage& pe, const std::vector<Instruction>& insns, size_t call_index,
                                   int64_t disp, const std::vector<Value>& consts, uint64_t mod_consts,
                                   const std::optional<uint64_t>& global_base,
                                   const std::vector<Value>& global_consts) {
    if (call_index == 0) {
        return std::nullopt;
    }
    size_t lower = call_index >= 500 ? call_index - 499 : 0;
    for (size_t pos = call_index; pos > lower; ) {
        --pos;
        const Instruction& ins = insns[pos];
        if (ins.mnemonic != ZYDIS_MNEMONIC_MOV || ins.op_count != 2) {
            continue;
        }
        const Operand& dst = ins.ops[0];
        if (dst.type != Operand::MEM || dst.mem_base != ZYDIS_REGISTER_RSP ||
            dst.mem_index != ZYDIS_REGISTER_NONE || dst.mem_disp != disp) {
            continue;
        }
        const Operand& src = ins.ops[1];
        if (src.type == Operand::REG) {
            return resolve_reg_symbol(pe, insns, pos, src.reg, consts, mod_consts, global_base, global_consts);
        }
        if (src.type == Operand::IMM) {
            return Symbol::make_imm(src.imm_signed);
        }
        if (src.type == Operand::MEM && src.mem_base == ZYDIS_REGISTER_RIP) {
            uint64_t addr = ins.address + ins.size + static_cast<uint64_t>(src.mem_disp);
            return classify_rip_value(pe, addr, consts, mod_consts, global_base, global_consts);
        }
        return std::nullopt;
    }
    return std::nullopt;
}

static OptSymbol reg_const_value(const std::vector<Instruction>& insns, size_t index, ZydisRegister reg_id,
                                 const std::vector<Value>& consts, uint64_t mod_consts, int depth = 0) {
    if (depth > 6 || index == 0 || index > insns.size()) {
        return std::nullopt;
    }
    ZydisRegister target = canonical_reg(reg_id);
    size_t lower = index >= 160 ? index - 159 : 0;
    for (size_t pos = index; pos > lower; ) {
        --pos;
        const Instruction& ins = insns[pos];
        if (!writes_reg(ins, target)) {
            continue;
        }
        if (ins.mnemonic == ZYDIS_MNEMONIC_MOV && ins.op_count == 2 && ins.ops[0].type == Operand::REG) {
            const Operand& src = ins.ops[1];
            if (src.type == Operand::MEM && src.mem_base == ZYDIS_REGISTER_RIP) {
                uint64_t addr = ins.address + ins.size + static_cast<uint64_t>(src.mem_disp);
                uint64_t const_index = 0;
                if (is_const_range_va(addr, mod_consts, consts.size(), &const_index)) {
                    if (const_index < consts.size() && consts[static_cast<size_t>(const_index)].type == Value::STRING) {
                        return Symbol::make_const(static_cast<int64_t>(const_index));
                    }
                }
                return std::nullopt;
            }
            if (src.type == Operand::REG) {
                return reg_const_value(insns, pos, src.reg, consts, mod_consts, depth + 1);
            }
            if (src.type == Operand::IMM) {
                return Symbol::make_imm(src.imm_signed);
            }
            return std::nullopt;
        }
        if (ins.mnemonic == ZYDIS_MNEMONIC_LEA && ins.op_count == 2 && ins.ops[0].type == Operand::REG) {
            const Operand& mem = ins.ops[1];
            if (mem.type == Operand::MEM && mem.mem_base == ZYDIS_REGISTER_RIP) {
                uint64_t addr = ins.address + ins.size + static_cast<uint64_t>(mem.mem_disp);
                return Symbol::make_addr(addr);
            }
            return std::nullopt;
        }
        if (ins.mnemonic == ZYDIS_MNEMONIC_XOR && ins.op_count == 2 &&
            ins.ops[0].type == Operand::REG && ins.ops[1].type == Operand::REG &&
            ins.ops[0].reg == ins.ops[1].reg) {
            return Symbol::make_imm(0);
        }
        return std::nullopt;
    }
    return std::nullopt;
}

static bool function_refs_import_dunder(const PEImage& pe, const Function& func) {
    static const char needle[] = "__import__";
    for (const auto& ins : func.insns) {
        if (ins.mnemonic != ZYDIS_MNEMONIC_LEA || ins.op_count != 2) {
            continue;
        }
        const Operand& dst = ins.ops[0];
        const Operand& src = ins.ops[1];
        if (dst.type != Operand::REG || src.type != Operand::MEM || src.mem_base != ZYDIS_REGISTER_RIP) {
            continue;
        }
        uint64_t target = ins.address + ins.size + static_cast<uint64_t>(src.mem_disp);
        auto off = pe.va_to_off(target);
        if (off.has_value() && *off + 11 <= pe.data.size() &&
            memcmp(pe.data.data() + *off, "__import__\0", 11) == 0) {
            return true;
        }
    }
    return false;
}

static bool function_refs_const_range(const Function& func, uint64_t lo, uint64_t hi) {
    for (const auto& ins : func.insns) {
        for (uint8_t i = 0; i < ins.op_count; ++i) {
            const Operand& op = ins.ops[i];
            if (op.type == Operand::MEM && op.mem_base == ZYDIS_REGISTER_RIP) {
                uint64_t target = ins.address + ins.size + static_cast<uint64_t>(op.mem_disp);
                if (target >= lo && target < hi) {
                    return true;
                }
            }
        }
    }
    return false;
}

static bool function_refs_cstring(const PEImage& pe, const Function& func, const std::string& literal) {
    std::string needle = literal;
    if (needle.empty() || needle.back() != '\0') {
        needle.push_back('\0');
    }
    for (const auto& ins : func.insns) {
        if (ins.mnemonic != ZYDIS_MNEMONIC_LEA || ins.op_count != 2) {
            continue;
        }
        const Operand& dst = ins.ops[0];
        const Operand& src = ins.ops[1];
        if (dst.type != Operand::REG || src.type != Operand::MEM || src.mem_base != ZYDIS_REGISTER_RIP) {
            continue;
        }
        uint64_t target = ins.address + ins.size + static_cast<uint64_t>(src.mem_disp);
        auto off = pe.va_to_off(target);
        if (off.has_value() && *off + needle.size() <= pe.data.size() &&
            memcmp(pe.data.data() + *off, needle.data(), needle.size()) == 0) {
            return true;
        }
    }
    return false;
}

static std::optional<std::string> read_module_cstring(const PEImage& pe, uint64_t va) {
    auto off = pe.va_to_off(va);
    if (!off.has_value()) {
        return std::nullopt;
    }
    size_t end = *off;
    size_t limit = std::min(pe.data.size(), *off + 256);
    while (end < limit && pe.data[end] != 0) {
        ++end;
    }
    if (end >= limit) {
        return std::nullopt;
    }
    std::string text;
    text.reserve(end - *off);
    for (size_t i = *off; i < end; ++i) {
        uint8_t c = pe.data[i];
        if (c >= 128) {
            return std::nullopt;
        }
        text.push_back(static_cast<char>(c));
    }
    if (!is_module_name(text)) {
        return std::nullopt;
    }
    return text;
}

// ---------------------------------------------------------------------------
// Import site extraction
// ---------------------------------------------------------------------------

static std::pair<std::optional<uint64_t>, std::optional<uint64_t>> locate_module_constants(
    const PEImage& pe, const std::string& module_name) {
    std::string needle = module_name;
    needle.push_back('\0');
    std::unordered_set<uint64_t> name_vas;
    for (const auto& section : pe.sections) {
        if (section.name != ".rdata") {
            continue;
        }
        size_t start = section.rptr;
        size_t end = std::min(pe.data.size(), static_cast<size_t>(section.rptr) + section.rsize);
        size_t pos = start;
        while (pos <= end) {
            size_t hit = find_bytes(pe.data, needle.data(), needle.size(), pos, end);
            if (hit == std::string::npos) {
                break;
            }
            name_vas.insert(pe.image_base + section.va + (hit - start));
            pos = hit + 1;
        }
    }
    if (name_vas.empty()) {
        return {std::nullopt, std::nullopt};
    }

    for (const auto& func : pe.functions) {
        const auto& insns = func.insns;
        for (size_t index = 0; index < insns.size(); ++index) {
            const Instruction& ins = insns[index];
            if (ins.mnemonic != ZYDIS_MNEMONIC_LEA || ins.op_count < 2) {
                continue;
            }
            const Operand& op0 = ins.ops[0];
            const Operand& op1 = ins.ops[1];
            if (op0.type != Operand::REG || canonical_reg(op0.reg) != ZYDIS_REGISTER_R8) {
                continue;
            }
            if (op1.type != Operand::MEM || op1.mem_base != ZYDIS_REGISTER_RIP) {
                continue;
            }
            uint64_t target = ins.address + ins.size + static_cast<uint64_t>(op1.mem_disp);
            if (name_vas.find(target) == name_vas.end()) {
                continue;
            }
            std::optional<uint64_t> loader_fn;
            size_t limit = std::min(insns.size(), index + 12);
            for (size_t j = index + 1; j < limit; ++j) {
                const Instruction& x = insns[j];
                if (x.mnemonic == ZYDIS_MNEMONIC_LEA && x.op_count >= 2) {
                    const Operand& xo0 = x.ops[0];
                    const Operand& xo1 = x.ops[1];
                    if (xo0.type == Operand::REG && canonical_reg(xo0.reg) == ZYDIS_REGISTER_RDX &&
                        xo1.type == Operand::MEM && xo1.mem_base == ZYDIS_REGISTER_RIP) {
                        uint64_t candidate = x.address + x.size + static_cast<uint64_t>(xo1.mem_disp);
                        const Section* section = pe.section_for_va(candidate);
                        if (section != nullptr && section->name != ".text" && section->name != ".rdata") {
                            size_t call_limit = std::min(insns.size(), j + 5);
                            for (size_t k = j + 1; k < call_limit; ++k) {
                                if (is_call_direct(insns[k])) {
                                    loader_fn = insns[k].ops[0].imm;
                                    break;
                                }
                            }
                            return {candidate, loader_fn};
                        }
                    }
                }
            }
        }
    }

    for (const auto& func : pe.functions) {
        const auto& insns = func.insns;
        for (size_t index = 0; index < insns.size(); ++index) {
            const Instruction& ins = insns[index];
            if (ins.mnemonic != ZYDIS_MNEMONIC_LEA || ins.op_count < 2) {
                continue;
            }
            const Operand& op0 = ins.ops[0];
            const Operand& op1 = ins.ops[1];
            if (op0.type != Operand::REG || op1.type != Operand::MEM || op1.mem_base != ZYDIS_REGISTER_RIP) {
                continue;
            }
            uint64_t target = ins.address + ins.size + static_cast<uint64_t>(op1.mem_disp);
            if (name_vas.find(target) == name_vas.end()) {
                continue;
            }
            size_t limit = std::min(insns.size(), index + 80);
            for (size_t j = index + 1; j < limit; ++j) {
                const Instruction& x = insns[j];
                if (x.mnemonic != ZYDIS_MNEMONIC_LEA || x.op_count < 2) {
                    continue;
                }
                const Operand& xo0 = x.ops[0];
                const Operand& xo1 = x.ops[1];
                if (xo0.type != Operand::REG || xo1.type != Operand::MEM || xo1.mem_base != ZYDIS_REGISTER_RIP) {
                    continue;
                }
                uint64_t candidate = x.address + x.size + static_cast<uint64_t>(xo1.mem_disp);
                const Section* section = pe.section_for_va(candidate);
                if (section != nullptr && (section->name == ".data" || section->name == ".bss")) {
                    return {candidate, std::nullopt};
                }
            }
        }
    }
    return {std::nullopt, std::nullopt};
}

static std::optional<uint64_t> locate_global_constants(const PEImage& pe, const std::optional<uint64_t>& loader_fn,
                                                       uint64_t mod_consts) {
    if (!loader_fn.has_value()) {
        return std::nullopt;
    }
    std::vector<uint64_t> candidates;
    for (const auto& func : pe.functions) {
        const auto& insns = func.insns;
        for (size_t index = 0; index < insns.size(); ++index) {
            const Instruction& ins = insns[index];
            if (!is_call_direct(ins) || ins.ops[0].imm != *loader_fn) {
                continue;
            }
            size_t lower = index >= 10 ? index - 9 : 0;
            for (size_t j = index; j > lower; ) {
                --j;
                const Instruction& x = insns[j];
                if (x.mnemonic != ZYDIS_MNEMONIC_LEA || x.op_count < 2) {
                    continue;
                }
                const Operand& xo0 = x.ops[0];
                const Operand& xo1 = x.ops[1];
                if (xo0.type == Operand::REG && canonical_reg(xo0.reg) == ZYDIS_REGISTER_RDX &&
                    xo1.type == Operand::MEM && xo1.mem_base == ZYDIS_REGISTER_RIP) {
                    uint64_t target = x.address + x.size + static_cast<uint64_t>(xo1.mem_disp);
                    if (target != mod_consts) {
                        candidates.push_back(target);
                    }
                    break;
                }
            }
        }
    }
    if (candidates.empty()) {
        return std::nullopt;
    }
    return candidates[0];
}

static std::pair<std::unordered_map<ZydisRegister, OptSymbol>, std::unordered_map<int64_t, OptSymbol>> eval_block(
    const PEImage& pe, const std::vector<Instruction>& block, const std::vector<Value>& consts,
    uint64_t mod_consts, size_t num_consts) {
    uint64_t lo = mod_consts;
    uint64_t hi = mod_consts + static_cast<uint64_t>(num_consts) * 8;
    std::unordered_map<ZydisRegister, OptSymbol> regs;
    std::unordered_map<int64_t, OptSymbol> stack;

    auto reg_get = [&](ZydisRegister reg) -> OptSymbol {
        auto it = regs.find(reg);
        return it == regs.end() ? OptSymbol() : it->second;
    };
    auto stack_get = [&](int64_t disp) -> OptSymbol {
        auto it = stack.find(disp);
        return it == stack.end() ? OptSymbol() : it->second;
    };

    for (const auto& ins : block) {
        const Operand* ops = ins.ops;
        uint8_t n = ins.op_count;
        if (ins.mnemonic == ZYDIS_MNEMONIC_MOV && n == 2) {
            const Operand& dst = ops[0];
            const Operand& src = ops[1];
            if (dst.type == Operand::REG) {
                if (src.type == Operand::REG) {
                    regs[dst.reg] = reg_get(src.reg);
                } else if (src.type == Operand::MEM && src.mem_base == ZYDIS_REGISTER_RIP) {
                    uint64_t target = ins.address + ins.size + static_cast<uint64_t>(src.mem_disp);
                    if (target >= lo && target < hi) {
                        regs[dst.reg] = Symbol::make_const(static_cast<int64_t>((target - lo) / 8));
                    } else {
                        auto it = pe.iat.find(target);
                        if (it != pe.iat.end()) {
                            regs[dst.reg] = Symbol::make_iat(it->second);
                        } else {
                            regs[dst.reg] = Symbol::make_addr(target);
                        }
                    }
                } else if (src.type == Operand::MEM && src.mem_base == ZYDIS_REGISTER_RSP) {
                    regs[dst.reg] = stack_get(src.mem_disp);
                } else if (src.type == Operand::IMM) {
                    regs[dst.reg] = Symbol::make_imm(src.imm_signed);
                } else {
                    regs[dst.reg] = std::nullopt;
                }
            } else if (dst.type == Operand::MEM && dst.mem_base == ZYDIS_REGISTER_RSP && src.type == Operand::REG) {
                stack[dst.mem_disp] = reg_get(src.reg);
            }
        } else if (ins.mnemonic == ZYDIS_MNEMONIC_LEA && n == 2 && ops[0].type == Operand::REG) {
            if (ops[1].type == Operand::MEM && ops[1].mem_base == ZYDIS_REGISTER_RIP) {
                uint64_t target = ins.address + ins.size + static_cast<uint64_t>(ops[1].mem_disp);
                regs[ops[0].reg] = Symbol::make_addr(target);
            } else {
                regs[ops[0].reg] = std::nullopt;
            }
        } else if (ins.mnemonic == ZYDIS_MNEMONIC_XOR && n == 2 &&
                   ops[0].type == Operand::REG && ops[1].type == Operand::REG &&
                   ops[0].reg == ops[1].reg) {
            regs[ops[0].reg] = Symbol::make_imm(0);
        } else if (mnemonic_in(ins, {ZYDIS_MNEMONIC_CMP, ZYDIS_MNEMONIC_TEST, ZYDIS_MNEMONIC_NOP,
                                     ZYDIS_MNEMONIC_PUSH, ZYDIS_MNEMONIC_POP})) {
            continue;
        } else {
            if (n > 0 && ops[0].type == Operand::REG) {
                regs[ops[0].reg] = std::nullopt;
            }
        }
    }
    return {regs, stack};
}

static std::vector<ImportSite> find_import_sites(const PEImage& pe, const std::vector<Value>& consts,
                                                 uint64_t mod_consts,
                                                 const std::optional<uint64_t>& global_base,
                                                 const std::vector<Value>& global_consts) {
    std::vector<ImportSite> sites;
    size_t num_consts = consts.size();
    for (size_t fi = 0; fi < pe.functions.size(); ++fi) {
        const Function& func = pe.functions[fi];
        const auto& insns = func.insns;
        for (size_t index = 0; index < insns.size(); ++index) {
            const Instruction& ins = insns[index];
            if (!is_call_direct(ins)) {
                continue;
            }
            long long start = static_cast<long long>(index) - 1;
            while (start >= 0) {
                const Instruction& prev = insns[static_cast<size_t>(start)];
                const char* m = prev.mnemonic_str;
                if (m[0] == 'j' || prev.mnemonic == ZYDIS_MNEMONIC_CALL ||
                    prev.mnemonic == ZYDIS_MNEMONIC_RET || prev.mnemonic == ZYDIS_MNEMONIC_INT3 ||
                    prev.mnemonic == ZYDIS_MNEMONIC_JMP) {
                    break;
                }
                --start;
            }
            size_t block_begin = static_cast<size_t>(start + 1);
            if (index - block_begin < 4) {
                continue;
            }
            std::vector<Instruction> block(insns.begin() + block_begin, insns.begin() + index);
            auto eval = eval_block(pe, block, consts, mod_consts, num_consts);
            auto& regs = eval.first;
            auto& stack = eval.second;

            auto reg_it = regs.find(ZYDIS_REGISTER_RDX);
            OptSymbol name_sym = reg_it == regs.end() ? OptSymbol() : reg_it->second;
            std::optional<std::string> name_value;
            if (name_sym.has_value()) {
                if (name_sym->kind == Symbol::K_CONST) {
                    size_t const_index = static_cast<size_t>(name_sym->index);
                    if (name_sym->index >= 0 && const_index < consts.size() &&
                        consts[const_index].type == Value::STRING) {
                        name_value = consts[const_index].str_value;
                    }
                } else if (name_sym->kind == Symbol::K_ADDR && global_base.has_value() && !global_consts.empty()) {
                    if (name_sym->addr >= *global_base) {
                        uint64_t delta = name_sym->addr - *global_base;
                        if (delta % 8 == 0) {
                            size_t gidx = static_cast<size_t>(delta / 8);
                            if (gidx < global_consts.size() && global_consts[gidx].type == Value::STRING) {
                                name_value = global_consts[gidx].str_value;
                            }
                        }
                    }
                }
            }
            if (!name_value.has_value()) {
                continue;
            }

            auto r9_it = regs.find(ZYDIS_REGISTER_R9);
            OptSymbol r9_sym = r9_it == regs.end() ? OptSymbol() : r9_it->second;
            if (!is_py_none(r9_sym)) {
                continue;
            }

            auto from_it = stack.find(0x20);
            if (from_it == stack.end() || !from_it->second.has_value()) {
                continue;
            }
            OptSymbol from_sym = from_it->second;
            std::optional<std::vector<std::string>> fromlist;
            if (is_py_none(from_sym)) {
                fromlist = std::vector<std::string>();
            } else if (from_sym->kind == Symbol::K_CONST) {
                if (from_sym->index >= 0 && static_cast<size_t>(from_sym->index) < consts.size()) {
                    const Value& val = consts[static_cast<size_t>(from_sym->index)];
                    if (is_tuple_of_str(val)) {
                        fromlist = value_to_str_list(val);
                    }
                }
            }
            if (!fromlist.has_value()) {
                continue;
            }

            auto level_it = stack.find(0x28);
            if (level_it == stack.end() || !level_it->second.has_value()) {
                continue;
            }
            OptSymbol level_sym = level_it->second;
            int64_t level = 0;
            bool level_ok = false;
            bool level_is_addr = false;
            if (level_sym->kind == Symbol::K_IMM) {
                level = level_sym->imm;
                level_ok = true;
            } else if (level_sym->kind == Symbol::K_CONST) {
                if (level_sym->index >= 0 && static_cast<size_t>(level_sym->index) < consts.size() &&
                    consts[static_cast<size_t>(level_sym->index)].type == Value::INT) {
                    level = consts[static_cast<size_t>(level_sym->index)].int_value;
                    level_ok = true;
                }
            } else if (level_sym->kind == Symbol::K_ADDR) {
                level = static_cast<int64_t>(level_sym->addr);
                level_is_addr = true;
                level_ok = true;
            }
            if (!level_ok) {
                continue;
            }
            ImportSite site;
            site.func_index = fi;
            site.call_index = index;
            site.call_addr = ins.address;
            site.name = *name_value;
            site.fromlist = *fromlist;
            site.level = level;
            site.level_is_addr = level_is_addr;
            site.hard = false;
            sites.push_back(std::move(site));
        }
    }
    return sites;
}

static std::vector<ImportSite> find_fixed_import_sites(const PEImage& pe, const std::vector<Value>& consts,
                                                       uint64_t mod_consts,
                                                       const std::optional<uint64_t>& global_base,
                                                       const std::vector<Value>& global_consts) {
    std::vector<ImportSite> sites;
    std::unordered_set<uint64_t> helper_funcs;
    for (const auto& func : pe.functions) {
        if (function_refs_import_dunder(pe, func)) {
            helper_funcs.insert(func.begin);
        }
    }
    if (helper_funcs.empty()) {
        return sites;
    }
    uint64_t const_hi = mod_consts + static_cast<uint64_t>(consts.size()) * 8;
    for (size_t fi = 0; fi < pe.functions.size(); ++fi) {
        const Function& func = pe.functions[fi];
        if (!function_refs_const_range(func, mod_consts, const_hi)) {
            continue;
        }
        const auto& insns = func.insns;
        std::unordered_map<ZydisRegister, std::vector<size_t>> builtin_regs;
        if (helper_funcs.find(func.begin) != helper_funcs.end()) {
            for (size_t pos = 0; pos < insns.size(); ++pos) {
                const Instruction& ins = insns[pos];
                if (ins.mnemonic != ZYDIS_MNEMONIC_LEA || ins.op_count != 2) {
                    continue;
                }
                const Operand& dst = ins.ops[0];
                const Operand& src = ins.ops[1];
                if (dst.type != Operand::REG || src.type != Operand::MEM || src.mem_base != ZYDIS_REGISTER_RIP) {
                    continue;
                }
                uint64_t target = ins.address + ins.size + static_cast<uint64_t>(src.mem_disp);
                auto off = pe.va_to_off(target);
                if (!off.has_value() || *off + 11 > pe.data.size() ||
                    memcmp(pe.data.data() + *off, "__import__\0", 11) != 0) {
                    continue;
                }
                size_t lower = pos >= 25 ? pos - 24 : 0;
                for (size_t back = pos; back > lower; ) {
                    --back;
                    const Instruction& prev = insns[back];
                    if (prev.mnemonic == ZYDIS_MNEMONIC_TEST && prev.op_count == 2 &&
                        prev.ops[0].type == Operand::REG && prev.ops[1].type == Operand::REG &&
                        prev.ops[0].reg == prev.ops[1].reg) {
                        ZydisRegister reg_name = canonical_reg(prev.ops[0].reg);
                        builtin_regs[reg_name].push_back(pos);
                        break;
                    }
                }
            }
        }
        for (size_t index = 0; index < insns.size(); ++index) {
            const Instruction& ins = insns[index];
            if (!is_call_direct(ins)) {
                continue;
            }
            uint64_t target = ins.ops[0].imm;
            ZydisRegister rdx_name = canonical_reg(ZYDIS_REGISTER_RDX);
            ZydisRegister r8_name = canonical_reg(ZYDIS_REGISTER_R8);
            bool in_helper = helper_funcs.find(target) != helper_funcs.end();
            if (in_helper && target != func.begin) {
                OptSymbol name_sym = reg_const_value(insns, index, ZYDIS_REGISTER_RDX, consts, mod_consts);
                if (!name_sym.has_value() || name_sym->kind != Symbol::K_CONST) {
                    continue;
                }
                OptSymbol value_sym = reg_const_value(insns, index, ZYDIS_REGISTER_R8, consts, mod_consts);
                if (!value_sym.has_value() ||
                    (value_sym->kind != Symbol::K_CONST && value_sym->kind != Symbol::K_ADDR)) {
                    continue;
                }
                if (value_sym->kind == Symbol::K_ADDR) {
                    auto off = pe.va_to_off(value_sym->addr);
                    if (!off.has_value() || !read_module_cstring(pe, value_sym->addr).has_value()) {
                        continue;
                    }
                }
                if (name_sym->index < 0 || static_cast<size_t>(name_sym->index) >= consts.size() ||
                    consts[static_cast<size_t>(name_sym->index)].type != Value::STRING) {
                    continue;
                }
                const std::string& name_value = consts[static_cast<size_t>(name_sym->index)].str_value;
                if (!is_module_name(name_value)) {
                    continue;
                }
                ImportSite site;
                site.func_index = fi;
                site.call_index = index;
                site.call_addr = ins.address;
                site.name = name_value;
                site.level = 0;
                site.level_is_addr = false;
                site.hard = false;
                sites.push_back(std::move(site));
            } else if (helper_funcs.find(func.begin) != helper_funcs.end() && !builtin_regs.empty()) {
                OptSymbol src_reg;
                size_t lower = index >= 8 ? index - 7 : 0;
                for (size_t back = index; back > lower; ) {
                    --back;
                    const Instruction& prev = insns[back];
                    if (!writes_reg(prev, rdx_name)) {
                        continue;
                    }
                    if (prev.mnemonic == ZYDIS_MNEMONIC_MOV && prev.op_count == 2 &&
                        prev.ops[0].type == Operand::REG && prev.ops[1].type == Operand::REG) {
                        src_reg = Symbol::make_const(static_cast<int64_t>(canonical_reg(prev.ops[1].reg)));
                    }
                    break;
                }
                if (!src_reg.has_value()) {
                    continue;
                }
                ZydisRegister src_reg_id = static_cast<ZydisRegister>(src_reg->index);
                auto bit = builtin_regs.find(src_reg_id);
                if (bit == builtin_regs.end()) {
                    continue;
                }
                bool found_pos = false;
                for (size_t pos : bit->second) {
                    if (pos < index) {
                        found_pos = true;
                        break;
                    }
                }
                if (!found_pos) {
                    continue;
                }
                OptSymbol name_sym = reg_const_value(insns, index, ZYDIS_REGISTER_R8, consts, mod_consts);
                if (name_sym.has_value() && name_sym->kind == Symbol::K_CONST) {
                    if (name_sym->index < 0 || static_cast<size_t>(name_sym->index) >= consts.size() ||
                        consts[static_cast<size_t>(name_sym->index)].type != Value::STRING) {
                        continue;
                    }
                    const std::string& name_value = consts[static_cast<size_t>(name_sym->index)].str_value;
                    if (!is_module_name(name_value)) {
                        continue;
                    }
                    ImportSite site;
                    site.func_index = fi;
                    site.call_index = index;
                    site.call_addr = ins.address;
                    site.name = name_value;
                    site.level = 0;
                    site.level_is_addr = false;
                    site.hard = false;
                    sites.push_back(std::move(site));
                    continue;
                }
                std::optional<int64_t> base_disp;
                for (size_t back = index; back > lower; ) {
                    --back;
                    const Instruction& prev = insns[back];
                    if (!writes_reg(prev, r8_name)) {
                        continue;
                    }
                    if (prev.mnemonic == ZYDIS_MNEMONIC_LEA && prev.op_count == 2 &&
                        prev.ops[0].type == Operand::REG && prev.ops[1].type == Operand::MEM &&
                        prev.ops[1].mem_base == ZYDIS_REGISTER_RSP &&
                        prev.ops[1].mem_index == ZYDIS_REGISTER_NONE) {
                        base_disp = prev.ops[1].mem_disp;
                    }
                    break;
                }
                if (!base_disp.has_value()) {
                    continue;
                }
                OptSymbol impl_globals = stack_slot_symbol(pe, insns, index, *base_disp + 8, consts, mod_consts,
                                                           global_base, global_consts);
                if (is_py_none(impl_globals)) {
                    continue;
                }
                OptSymbol name_slot = stack_slot_symbol(pe, insns, index, *base_disp, consts, mod_consts,
                                                        global_base, global_consts);
                Value name_val;
                if (!symbol_text_value(name_slot, consts, global_consts, name_val) ||
                    name_val.type != Value::STRING) {
                    continue;
                }
                const std::string& name_value = name_val.str_value;
                if (!name_value.empty() && !is_module_name(name_value)) {
                    continue;
                }
                OptSymbol from_sym = stack_slot_symbol(pe, insns, index, *base_disp + 24, consts, mod_consts,
                                                       global_base, global_consts);
                std::vector<std::string> fromlist;
                if (is_py_none(from_sym)) {
                    fromlist.clear();
                } else {
                    Value from_val;
                    if (!symbol_text_value(from_sym, consts, global_consts, from_val) ||
                        !is_tuple_of_str(from_val)) {
                        continue;
                    }
                    fromlist = value_to_str_list(from_val);
                }
                OptSymbol level_sym = stack_slot_symbol(pe, insns, index, *base_disp + 32, consts, mod_consts,
                                                        global_base, global_consts);
                if (!level_sym.has_value()) {
                    continue;
                }
                int64_t level = 0;
                bool level_ok = false;
                bool level_is_addr = false;
                if (level_sym->kind == Symbol::K_IMM) {
                    level = level_sym->imm;
                    level_ok = true;
                } else if (level_sym->kind == Symbol::K_CONST || level_sym->kind == Symbol::K_GLOBAL) {
                    Value level_val;
                    if (!symbol_text_value(level_sym, consts, global_consts, level_val) ||
                        level_val.type != Value::INT) {
                        continue;
                    }
                    level = level_val.int_value;
                    level_ok = true;
                } else if (level_sym->kind == Symbol::K_ADDR) {
                    level = static_cast<int64_t>(level_sym->addr);
                    level_is_addr = true;
                    level_ok = true;
                }
                if (!level_ok) {
                    continue;
                }
                ImportSite site;
                site.func_index = fi;
                site.call_index = index;
                site.call_addr = ins.address;
                site.name = name_value;
                site.fromlist = fromlist;
                site.level = level;
                site.level_is_addr = level_is_addr;
                site.hard = false;
                sites.push_back(std::move(site));
            }
        }
    }
    return sites;
}

static std::unordered_map<uint64_t, std::string> find_package_entry_map(const PEImage& pe,
                                                                       const std::vector<std::string>& module_names) {
    std::unordered_map<uint64_t, std::string> entries;
    for (const auto& name : module_names) {
        std::string needle = name;
        needle.push_back('\0');
        std::unordered_set<uint64_t> string_vas;
        for (const auto& section : pe.sections) {
            if (section.name != ".rdata") {
                continue;
            }
            size_t start = section.rptr;
            size_t end = std::min(pe.data.size(), static_cast<size_t>(section.rptr) + section.rsize);
            size_t pos = start;
            while (pos <= end) {
                size_t hit = find_bytes(pe.data, needle.data(), needle.size(), pos, end);
                if (hit == std::string::npos) {
                    break;
                }
                string_vas.insert(pe.image_base + section.va + (hit - start));
                pos = hit + 1;
            }
        }
        for (uint64_t string_va : string_vas) {
            uint8_t pattern[8];
            for (int i = 0; i < 8; ++i) {
                pattern[i] = static_cast<uint8_t>((string_va >> (i * 8)) & 0xFF);
            }
            for (const auto& section : pe.sections) {
                if (section.name != ".data") {
                    continue;
                }
                size_t start = section.rptr;
                size_t end = std::min(pe.data.size(), static_cast<size_t>(section.rptr) + section.rsize);
                size_t pos = start;
                while (pos <= end) {
                    size_t hit = find_bytes(pe.data, reinterpret_cast<const char*>(pattern), 8, pos, end);
                    if (hit == std::string::npos) {
                        break;
                    }
                    entries[pe.image_base + section.va + (hit - start)] = name;
                    pos = hit + 1;
                }
            }
        }
    }
    return entries;
}

static std::vector<ImportSite> find_package_entry_sites(
    const PEImage& pe, const std::unordered_map<uint64_t, std::string>& entries,
    const std::string& chunk_name, const std::optional<std::string>& package_context,
    const std::vector<Value>& consts, uint64_t mod_consts) {
    std::vector<ImportSite> sites;
    if (entries.empty() || !package_context.has_value() || package_context->empty()) {
        return sites;
    }
    std::unordered_set<std::string> seen;
    uint64_t const_lo = mod_consts;
    uint64_t const_hi = mod_consts + static_cast<uint64_t>(consts.size()) * 8;
    std::vector<std::string> package_parts = split_dot(*package_context);
    for (size_t fi = 0; fi < pe.functions.size(); ++fi) {
        const Function& func = pe.functions[fi];
        if (!function_refs_const_range(func, const_lo, const_hi)) {
            continue;
        }
        const auto& insns = func.insns;
        for (size_t index = 0; index < insns.size(); ++index) {
            const Instruction& ins = insns[index];
            if (!is_call_direct(ins)) {
                continue;
            }
            OptSymbol sym = reg_const_value(insns, index, ZYDIS_REGISTER_RDX, consts, mod_consts);
            if (!sym.has_value() || sym->kind != Symbol::K_ADDR) {
                continue;
            }
            auto entry_it = entries.find(sym->addr);
            if (entry_it == entries.end()) {
                continue;
            }
            const std::string& target_module = entry_it->second;
            if (target_module.empty() || target_module == chunk_name || target_module == *package_context) {
                continue;
            }
            if (seen.find(target_module) != seen.end()) {
                continue;
            }
            std::vector<std::string> target_parts = split_dot(target_module);
            size_t common = 0;
            while (common < package_parts.size() && common < target_parts.size() &&
                   package_parts[common] == target_parts[common]) {
                ++common;
            }
            if (common == 0) {
                continue;
            }
            int64_t level = (common == package_parts.size())
                                ? 1
                                : static_cast<int64_t>(package_parts.size() - common + 1);
            std::string rel_name = join_dot(target_parts, common);
            if (rel_name.empty()) {
                continue;
            }
            seen.insert(target_module);
            ImportSite site;
            site.func_index = fi;
            site.call_index = index;
            site.call_addr = ins.address;
            site.name = rel_name;
            site.level = level;
            site.level_is_addr = false;
            site.hard = false;
            sites.push_back(std::move(site));
        }
    }
    return sites;
}

// ---------------------------------------------------------------------------
// Optional import / hard import detection
// ---------------------------------------------------------------------------

static std::unordered_set<uint64_t> iat_import_error_addresses(const PEImage& pe) {
    std::unordered_set<uint64_t> result;
    for (const auto& entry : pe.iat) {
        if (ends_with(entry.second, "!PyExc_ImportError") ||
            ends_with(entry.second, "!PyExc_ModuleNotFoundError")) {
            result.insert(entry.first);
        }
    }
    return result;
}

static std::optional<uint64_t> find_import_failure_address(const Function& func, size_t call_index) {
    const auto& insns = func.insns;
    std::unordered_set<ZydisRegister> rax_aliases;
    rax_aliases.insert(ZYDIS_REGISTER_RAX);
    size_t limit = std::min(insns.size(), call_index + 14);
    for (size_t offset = call_index + 1; offset < limit; ++offset) {
        const Instruction& ins = insns[offset];
        if (ins.mnemonic == ZYDIS_MNEMONIC_MOV && ins.op_count == 2 &&
            ins.ops[0].type == Operand::REG && ins.ops[1].type == Operand::REG) {
            if (rax_aliases.find(ins.ops[1].reg) != rax_aliases.end()) {
                rax_aliases.insert(ins.ops[0].reg);
            }
            continue;
        }
        if ((ins.mnemonic == ZYDIS_MNEMONIC_TEST || ins.mnemonic == ZYDIS_MNEMONIC_CMP) && ins.op_count >= 2) {
            bool checked = false;
            for (int k = 0; k < 2; ++k) {
                const Operand& op = ins.ops[k];
                if (op.type == Operand::REG && rax_aliases.find(op.reg) != rax_aliases.end()) {
                    checked = true;
                }
            }
            if (!checked) {
                continue;
            }
            if (offset + 1 >= insns.size()) {
                return std::nullopt;
            }
            const Instruction& branch = insns[offset + 1];
            if (branch.mnemonic_str[0] != 'j' || branch.mnemonic == ZYDIS_MNEMONIC_JMP) {
                continue;
            }
            if (branch.op_count == 0 || branch.ops[0].type != Operand::IMM) {
                return std::nullopt;
            }
            if (branch.mnemonic == ZYDIS_MNEMONIC_JZ || branch.mnemonic == ZYDIS_MNEMONIC_JECXZ ||
                branch.mnemonic == ZYDIS_MNEMONIC_JRCXZ || branch.mnemonic_str == std::string("je") ||
                branch.mnemonic_str == std::string("jz")) {
                return branch.ops[0].imm;
            }
            return branch.address + branch.size;
        }
    }
    return std::nullopt;
}

static std::optional<uint64_t> find_import_error_check(const Function& func, uint64_t start_addr,
                                                       const std::unordered_set<uint64_t>& import_error_iat) {
    const auto& insns = func.insns;
    auto start_it = func.addr_to_index.find(start_addr);
    if (start_it == func.addr_to_index.end()) {
        return std::nullopt;
    }
    std::vector<size_t> stack;
    stack.push_back(start_it->second);
    std::unordered_set<size_t> visited;
    int budget = 1500;
    while (!stack.empty() && budget > 0) {
        size_t index = stack.back();
        stack.pop_back();
        while (index < insns.size() && budget > 0) {
            if (visited.find(index) != visited.end()) {
                break;
            }
            visited.insert(index);
            const Instruction& ins = insns[index];
            --budget;
            for (uint8_t oi = 0; oi < ins.op_count; ++oi) {
                const Operand& op = ins.ops[oi];
                if (op.type == Operand::MEM && op.mem_base == ZYDIS_REGISTER_RIP) {
                    uint64_t target = ins.address + ins.size + static_cast<uint64_t>(op.mem_disp);
                    if (import_error_iat.find(target) != import_error_iat.end()) {
                        return ins.address;
                    }
                }
            }
            if (ins.mnemonic == ZYDIS_MNEMONIC_RET || ins.mnemonic == ZYDIS_MNEMONIC_INT3) {
                break;
            }
            if (ins.mnemonic == ZYDIS_MNEMONIC_JMP) {
                if (ins.op_count > 0 && ins.ops[0].type == Operand::IMM) {
                    auto it = func.addr_to_index.find(ins.ops[0].imm);
                    if (it != func.addr_to_index.end()) {
                        index = it->second;
                        continue;
                    }
                }
                break;
            }
            if (ins.mnemonic_str[0] == 'j') {
                if (ins.op_count > 0 && ins.ops[0].type == Operand::IMM) {
                    auto it = func.addr_to_index.find(ins.ops[0].imm);
                    if (it != func.addr_to_index.end()) {
                        stack.push_back(it->second);
                    }
                }
                ++index;
                continue;
            }
            ++index;
        }
    }
    return std::nullopt;
}

static std::unordered_set<uint64_t> find_reraise_helpers(const PEImage& pe) {
    std::unordered_set<uint64_t> helpers;
    std::vector<const Function*> funcs;
    for (const auto& func : pe.functions) {
        funcs.push_back(&func);
    }
    std::sort(funcs.begin(), funcs.end(), [](const Function* a, const Function* b) { return a->begin < b->begin; });
    const std::string reraise_literal = "No active exception to reraise";
    for (size_t pos = 0; pos < funcs.size(); ++pos) {
        if (function_refs_cstring(pe, *funcs[pos], reraise_literal)) {
            helpers.insert(funcs[pos]->begin);
            if (pos > 0 && funcs[pos - 1]->end == funcs[pos]->begin) {
                helpers.insert(funcs[pos - 1]->begin);
            }
        }
    }
    for (const auto& func : pe.functions) {
        std::set<int64_t> rcx_reads;
        std::set<int64_t> rdx_writes;
        size_t limit = std::min<size_t>(func.insns.size(), 48);
        for (size_t i = 0; i < limit; ++i) {
            const Instruction& ins = func.insns[i];
            if (ins.mnemonic != ZYDIS_MNEMONIC_MOV || ins.op_count != 2) {
                continue;
            }
            const Operand& dst = ins.ops[0];
            const Operand& src = ins.ops[1];
            if (dst.type == Operand::MEM && dst.mem_base == ZYDIS_REGISTER_RDX &&
                dst.mem_index == ZYDIS_REGISTER_NONE) {
                rdx_writes.insert(dst.mem_disp);
            }
            if (src.type == Operand::MEM && src.mem_base == ZYDIS_REGISTER_RCX &&
                src.mem_index == ZYDIS_REGISTER_NONE) {
                rcx_reads.insert(src.mem_disp);
            }
        }
        bool has_8 = rdx_writes.find(0x8) != rdx_writes.end();
        bool has_10 = rdx_writes.find(0x10) != rdx_writes.end();
        bool has_rcx = false;
        for (int64_t disp : rcx_reads) {
            if (disp >= 0x40) {
                has_rcx = true;
                break;
            }
        }
        if (has_8 && has_10 && has_rcx) {
            helpers.insert(func.begin);
        }
    }
    return helpers;
}

static bool matched_handler_reraises(const Function& func, uint64_t check_addr,
                                     const std::unordered_set<uint64_t>& reraise_helpers) {
    const auto& insns = func.insns;
    auto check_it = func.addr_to_index.find(check_addr);
    if (check_it == func.addr_to_index.end()) {
        return false;
    }
    size_t check_index = check_it->second;
    std::optional<size_t> call_index;
    size_t call_limit = std::min(insns.size(), check_index + 25);
    for (size_t offset = check_index; offset < call_limit; ++offset) {
        const Instruction& ins = insns[offset];
        if (ins.mnemonic == ZYDIS_MNEMONIC_CALL && ins.op_count > 0 && ins.ops[0].type == Operand::IMM) {
            call_index = offset;
            break;
        }
    }
    if (!call_index.has_value()) {
        return false;
    }
    std::optional<const Instruction*> branch;
    size_t branch_limit = std::min(insns.size(), *call_index + 14);
    for (size_t offset = *call_index + 1; offset < branch_limit; ++offset) {
        const Instruction& ins = insns[offset];
        if (ins.mnemonic != ZYDIS_MNEMONIC_TEST && ins.mnemonic != ZYDIS_MNEMONIC_CMP) {
            continue;
        }
        size_t probe_limit = std::min(insns.size(), offset + 4);
        for (size_t probe = offset + 1; probe < probe_limit; ++probe) {
            const Instruction& candidate = insns[probe];
            if (candidate.mnemonic_str[0] == 'j' && candidate.mnemonic != ZYDIS_MNEMONIC_JMP) {
                branch = &candidate;
                break;
            }
        }
        if (branch.has_value()) {
            break;
        }
    }
    if (!branch.has_value() || (*branch)->op_count == 0 || (*branch)->ops[0].type != Operand::IMM) {
        return false;
    }
    const Instruction& br = **branch;
    uint64_t match_addr = 0;
    if (br.mnemonic == ZYDIS_MNEMONIC_JZ || br.mnemonic == ZYDIS_MNEMONIC_JNZ ||
        br.mnemonic_str == std::string("je") || br.mnemonic_str == std::string("jz") ||
        br.mnemonic_str == std::string("jne") || br.mnemonic_str == std::string("jnz")) {
        if (br.mnemonic == ZYDIS_MNEMONIC_JZ || br.mnemonic_str == std::string("je") ||
            br.mnemonic_str == std::string("jz")) {
            match_addr = br.address + br.size;
        } else {
            match_addr = br.ops[0].imm;
        }
    } else {
        return false;
    }
    auto start_it = func.addr_to_index.find(match_addr);
    if (start_it == func.addr_to_index.end()) {
        return false;
    }
    std::vector<size_t> stack;
    stack.push_back(start_it->second);
    std::unordered_set<size_t> visited;
    int budget = 160;
    while (!stack.empty() && budget > 0) {
        size_t index = stack.back();
        stack.pop_back();
        while (index < insns.size() && budget > 0) {
            if (visited.find(index) != visited.end()) {
                break;
            }
            visited.insert(index);
            const Instruction& ins = insns[index];
            --budget;
            if (ins.mnemonic == ZYDIS_MNEMONIC_CALL && ins.op_count > 0 && ins.ops[0].type == Operand::IMM) {
                if (reraise_helpers.find(ins.ops[0].imm) != reraise_helpers.end()) {
                    return true;
                }
            }
            if (ins.mnemonic == ZYDIS_MNEMONIC_RET || ins.mnemonic == ZYDIS_MNEMONIC_INT3) {
                break;
            }
            if (ins.mnemonic == ZYDIS_MNEMONIC_JMP) {
                if (ins.op_count > 0 && ins.ops[0].type == Operand::IMM) {
                    auto it = func.addr_to_index.find(ins.ops[0].imm);
                    if (it != func.addr_to_index.end()) {
                        index = it->second;
                        continue;
                    }
                }
                break;
            }
            if (ins.mnemonic_str[0] == 'j') {
                if (ins.op_count > 0 && ins.ops[0].type == Operand::IMM) {
                    auto it = func.addr_to_index.find(ins.ops[0].imm);
                    if (it != func.addr_to_index.end()) {
                        stack.push_back(it->second);
                    }
                }
                ++index;
                continue;
            }
            ++index;
        }
    }
    return false;
}

static bool is_optional_import(const PEImage& pe, const ImportSite& site,
                               const std::unordered_set<uint64_t>& import_error_iat,
                               const std::unordered_set<uint64_t>& reraise_helpers) {
    if (site.hard) {
        return false;
    }
    if (import_error_iat.empty()) {
        return false;
    }
    const Function& func = pe.functions[site.func_index];
    auto failure_addr = find_import_failure_address(func, site.call_index);
    if (!failure_addr.has_value()) {
        return false;
    }
    auto check_addr = find_import_error_check(func, *failure_addr, import_error_iat);
    if (!check_addr.has_value()) {
        return false;
    }
    if (matched_handler_reraises(func, *check_addr, reraise_helpers)) {
        return false;
    }
    return true;
}

static std::optional<std::string> resolve_rcx_module_string(const PEImage& pe,
                                                            const std::vector<Instruction>& insns,
                                                            size_t call_index) {
    size_t lower = call_index >= 8 ? call_index - 7 : 0;
    for (size_t pos = call_index; pos > lower; ) {
        --pos;
        const Instruction& ins = insns[pos];
        if (ins.mnemonic == ZYDIS_MNEMONIC_CALL) {
            break;
        }
        if (ins.mnemonic != ZYDIS_MNEMONIC_LEA || ins.op_count < 2) {
            continue;
        }
        const Operand& dst = ins.ops[0];
        const Operand& src = ins.ops[1];
        if (dst.type == Operand::REG && canonical_reg(dst.reg) == ZYDIS_REGISTER_RCX &&
            src.type == Operand::MEM && src.mem_base == ZYDIS_REGISTER_RIP) {
            uint64_t target = ins.address + ins.size + static_cast<uint64_t>(src.mem_disp);
            return read_module_cstring(pe, target);
        }
    }
    return std::nullopt;
}

static std::unordered_set<uint64_t> find_import_module_iat(const PEImage& pe) {
    std::unordered_set<uint64_t> result;
    for (const auto& entry : pe.iat) {
        if (ends_with(entry.second, "!PyImport_ImportModule")) {
            result.insert(entry.first);
        }
    }
    return result;
}

static bool is_iat_call(const Instruction& ins, const std::unordered_set<uint64_t>& iat_addresses) {
    if (ins.mnemonic != ZYDIS_MNEMONIC_CALL || ins.op_count == 0) {
        return false;
    }
    const Operand& op = ins.ops[0];
    if (op.type != Operand::MEM || op.mem_base != ZYDIS_REGISTER_RIP) {
        return false;
    }
    uint64_t target = ins.address + ins.size + static_cast<uint64_t>(op.mem_disp);
    return iat_addresses.find(target) != iat_addresses.end();
}

static std::unordered_map<uint64_t, std::set<std::string>> find_hard_import_helpers(
    const PEImage& pe, const std::unordered_set<uint64_t>& import_module_iat) {
    std::unordered_map<uint64_t, std::set<std::string>> helpers;
    for (const auto& func : pe.functions) {
        std::set<std::string> names;
        const auto& insns = func.insns;
        for (size_t index = 0; index < insns.size(); ++index) {
            if (!is_iat_call(insns[index], import_module_iat)) {
                continue;
            }
            auto name = resolve_rcx_module_string(pe, insns, index);
            if (name.has_value()) {
                names.insert(*name);
            }
        }
        if (!names.empty()) {
            helpers[func.begin] = names;
        }
    }
    return helpers;
}

static std::vector<ImportSite> find_hard_import_sites(
    const PEImage& pe, const std::vector<Value>& consts, uint64_t mod_consts,
    const std::unordered_map<uint64_t, std::set<std::string>>& helper_map,
    const std::unordered_set<uint64_t>& import_module_iat) {
    std::unordered_map<uint64_t, std::string> slot_values;
    for (size_t i = 0; i < consts.size(); ++i) {
        if (consts[i].type == Value::STRING) {
            slot_values[mod_consts + static_cast<uint64_t>(i) * 8] = consts[i].str_value;
        }
    }
    std::vector<ImportSite> sites;
    if (slot_values.empty()) {
        return sites;
    }
    for (size_t fi = 0; fi < pe.functions.size(); ++fi) {
        const Function& func = pe.functions[fi];
        const auto& insns = func.insns;
        for (size_t index = 0; index < insns.size(); ++index) {
            const Instruction& ins = insns[index];
            if (ins.mnemonic != ZYDIS_MNEMONIC_CALL) {
                continue;
            }
            const std::set<std::string>* candidate_names = nullptr;
            std::set<std::string> local_names;
            if (ins.op_count > 0 && ins.ops[0].type == Operand::IMM) {
                auto it = helper_map.find(ins.ops[0].imm);
                if (it != helper_map.end()) {
                    candidate_names = &it->second;
                }
            } else if (is_iat_call(ins, import_module_iat)) {
                auto literal = resolve_rcx_module_string(pe, insns, index);
                if (literal.has_value()) {
                    local_names.insert(*literal);
                    candidate_names = &local_names;
                }
            }
            if (candidate_names == nullptr || candidate_names->empty()) {
                continue;
            }
            std::optional<std::string> matched;
            size_t limit = std::min(insns.size(), index + 25);
            for (size_t offset = index + 1; offset < limit; ++offset) {
                const Instruction& x = insns[offset];
                for (uint8_t oi = 0; oi < x.op_count; ++oi) {
                    const Operand& op = x.ops[oi];
                    if (op.type == Operand::MEM && op.mem_base == ZYDIS_REGISTER_RIP) {
                        uint64_t target = x.address + x.size + static_cast<uint64_t>(op.mem_disp);
                        auto it = slot_values.find(target);
                        if (it != slot_values.end() && candidate_names->find(it->second) != candidate_names->end()) {
                            matched = it->second;
                            break;
                        }
                    }
                }
                if (matched.has_value()) {
                    break;
                }
                if (x.mnemonic == ZYDIS_MNEMONIC_RET) {
                    break;
                }
            }
            if (!matched.has_value()) {
                continue;
            }
            ImportSite site;
            site.func_index = fi;
            site.call_index = index;
            site.call_addr = ins.address;
            site.name = *matched;
            site.level = 0;
            site.level_is_addr = false;
            site.hard = true;
            sites.push_back(std::move(site));
        }
    }
    return sites;
}

// ---------------------------------------------------------------------------
// Final dependency resolution
// ---------------------------------------------------------------------------

static int64_t resolve_level(int64_t level, bool level_is_addr, const std::optional<uint64_t>& global_base,
                             const std::vector<Value>& global_consts) {
    if (!level_is_addr) {
        return level;
    }
    if (global_base.has_value() && !global_consts.empty()) {
        uint64_t addr = static_cast<uint64_t>(level);
        if (addr >= *global_base) {
            uint64_t delta = addr - *global_base;
            if (delta % 8 == 0) {
                size_t idx = static_cast<size_t>(delta / 8);
                if (idx < global_consts.size() && global_consts[idx].type == Value::INT) {
                    return global_consts[idx].int_value;
                }
            }
        }
    }
    return 0;
}

static std::optional<std::string> resolve_relative_name(const std::optional<std::string>& package,
                                                        int64_t level, const std::string& name) {
    if (!package.has_value() || package->empty()) {
        return std::nullopt;
    }
    std::vector<std::string> bits = split_dot(*package);
    if (level < 1 || static_cast<size_t>(level) > bits.size()) {
        return std::nullopt;
    }
    std::string base = join_dot(bits, 0, bits.size() - static_cast<size_t>(level) + 1);
    return name.empty() ? base : (base + "." + name);
}

static bool is_submodule(const std::string& module_name, const std::string& item_name,
                         const std::unordered_set<std::string>& known_modules,
                         const std::unordered_set<std::string>& static_modules) {
    std::string full_name = module_name + "." + item_name;
    if (known_modules.find(full_name) != known_modules.end()) {
        return true;
    }
    return static_modules.find(full_name) != static_modules.end();
}

struct Dependency {
    std::string name;
    std::string kind;
    bool relative = false;
    int64_t level = 0;
    bool optional = false;
    std::string module;
};

struct AnalysisResult {
    std::string file;
    std::string module;
    std::vector<std::string> modules;
    std::vector<Dependency> dependencies;
};

static std::pair<std::optional<std::string>, std::optional<std::string>> infer_path_package(const std::string& pyd_path) {
    std::filesystem::path path = std::filesystem::absolute(std::filesystem::path(utf8_to_wide(pyd_path)));
    std::filesystem::path directory = path.parent_path();
    std::vector<std::string> parts;
    while (!directory.empty()) {
        std::error_code ec;
        if (!std::filesystem::is_regular_file(directory / L"__init__.py", ec)) {
            break;
        }
        std::string base = wide_to_utf8(directory.filename().wstring());
        if (!is_identifier(base)) {
            break;
        }
        parts.insert(parts.begin(), base);
        std::filesystem::path parent = directory.parent_path();
        if (parent == directory) {
            break;
        }
        directory = parent;
    }
    if (parts.empty()) {
        return {std::nullopt, std::nullopt};
    }
    std::string stem = wide_to_utf8(path.filename().wstring());
    size_t dot = stem.find('.');
    if (dot != std::string::npos) {
        stem = stem.substr(0, dot);
    }
    std::vector<std::string> full_parts = parts;
    full_parts.push_back(stem);
    return {join_dot(full_parts), join_dot(parts)};
}

static std::unordered_set<std::string> parse_static_index(const std::string& text) {
    std::unordered_set<std::string> result;
    size_t start = 0;
    while (start <= text.size()) {
        size_t nl = text.find('\n', start);
        std::string line = nl == std::string::npos ? text.substr(start) : text.substr(start, nl - start);
        if (!line.empty() && line.back() == '\r') {
            line.pop_back();
        }
        if (!line.empty()) {
            result.insert(line);
        }
        if (nl == std::string::npos) {
            break;
        }
        start = nl + 1;
    }
    return result;
}

static AnalysisResult analyze_pyd(const std::string& pyd_path, const std::unordered_set<std::string>& static_modules) {
    PEImage pe(pyd_path);
    std::string init_name;
    bool found_init = false;
    for (const auto& entry : pe.export_list) {
        if (entry.first.rfind("PyInit_", 0) == 0) {
            init_name = entry.first;
            found_init = true;
            break;
        }
    }
    if (!found_init) {
        throw AnalysisError("no PyInit_* export found; not a Python extension module");
    }
    std::string module_name = init_name.substr(7);
    auto blob_opt = find_nuitka_constants_blob(pe.data);
    if (!blob_opt.has_value()) {
        throw AnalysisError("no Nuitka constants blob found in this .pyd");
    }
    std::vector<Chunk> chunks = parse_nuitka_constants_blob(*blob_opt);
    std::vector<std::string> chunk_names;
    std::unordered_map<std::string, size_t> chunk_index;
    for (size_t i = 0; i < chunks.size(); ++i) {
        chunk_names.push_back(chunks[i].name);
        chunk_index[chunks[i].name] = i;
    }
    std::vector<std::string> module_chunks;
    for (const auto& name : chunk_names) {
        if (!name.empty() && name != ".bytecode") {
            module_chunks.push_back(name);
        }
    }
    if (module_chunks.empty()) {
        throw AnalysisError("no Nuitka module constants chunk found");
    }
    auto module_chunk_it = chunk_index.find(module_name);
    if (module_chunk_it == chunk_index.end()) {
        std::vector<std::string> candidates;
        for (const auto& name : module_chunks) {
            size_t dot = name.rfind('.');
            std::string tail = dot == std::string::npos ? name : name.substr(dot + 1);
            if (tail == module_name) {
                candidates.push_back(name);
            }
        }
        if (candidates.size() == 1) {
            module_name = candidates[0];
        } else if (module_chunks.size() == 1) {
            module_name = module_chunks[0];
        } else {
            throw AnalysisError("module constants chunk '" + module_name + "' not found");
        }
    }

    int py_version = python_version_from_filename(pyd_path);
    bool new_format = blob_opt->size() >= 10 && memcmp(blob_opt->data(), ".bytecode\0", 10) == 0;
    std::vector<Value> global_consts;
    if (chunk_index.find("") != chunk_index.end()) {
        global_consts = decode_chunk(chunks[chunk_index[""]].data, py_version, new_format);
    }
    auto import_error_iat = iat_import_error_addresses(pe);
    auto reraise_helpers = find_reraise_helpers(pe);
    auto import_module_iat = find_import_module_iat(pe);
    auto hard_helper_map = find_hard_import_helpers(pe, import_module_iat);
    std::unordered_set<std::string> known_modules(module_chunks.begin(), module_chunks.end());
    auto path_info = infer_path_package(pyd_path);
    auto path_full = path_info.first;
    auto path_package = path_info.second;

    bool is_package_bundle = module_chunks.size() > 1;
    std::unordered_map<uint64_t, std::string> package_entries;
    if (is_package_bundle) {
        package_entries = find_package_entry_map(pe, module_chunks);
    }
    std::vector<Dependency> results;
    std::map<std::tuple<std::string, std::string, bool>, size_t> index_by_key;
    std::vector<std::string> module_names;

    for (const auto& chunk_name : module_chunks) {
        const Chunk& chunk = chunks[chunk_index[chunk_name]];
        std::vector<Value> consts = decode_chunk(chunk.data, py_version, new_format);
        auto locate = locate_module_constants(pe, chunk_name);
        auto mod_consts_opt = locate.first;
        auto loader_fn = locate.second;
        if (!mod_consts_opt.has_value()) {
            if (chunk_name == module_name) {
                throw AnalysisError("failed to locate Nuitka module constants table");
            }
            continue;
        }
        uint64_t mod_consts = *mod_consts_opt;
        auto global_base = locate_global_constants(pe, loader_fn, mod_consts);

        std::string chunk_full = chunk_name;
        std::optional<std::string> package_context;
        if (is_package_bundle) {
            chunk_full = chunk_name;
            size_t dot = chunk_name.rfind('.');
            if (dot != std::string::npos) {
                package_context = chunk_name.substr(0, dot);
            } else {
                package_context = chunk_name;
            }
        } else if (path_full.has_value() &&
                   (*path_full == chunk_name || ends_with(*path_full, "." + chunk_name))) {
            chunk_full = *path_full;
            package_context = path_package;
        }
        module_names.push_back(chunk_full);

        std::vector<ImportSite> sites = find_import_sites(pe, consts, mod_consts, global_base, global_consts);
        auto hard_sites = find_hard_import_sites(pe, consts, mod_consts, hard_helper_map, import_module_iat);
        sites.insert(sites.end(), hard_sites.begin(), hard_sites.end());
        auto fixed_sites = find_fixed_import_sites(pe, consts, mod_consts, global_base, global_consts);
        sites.insert(sites.end(), fixed_sites.begin(), fixed_sites.end());
        auto entry_sites = find_package_entry_sites(pe, package_entries, chunk_name, package_context, consts, mod_consts);
        sites.insert(sites.end(), entry_sites.begin(), entry_sites.end());
        std::stable_sort(sites.begin(), sites.end(),
                         [](const ImportSite& a, const ImportSite& b) { return a.call_addr < b.call_addr; });

        for (const auto& site : sites) {
            int64_t level = resolve_level(site.level, site.level_is_addr, global_base, global_consts);
            const std::string& module_value = site.name;
            const auto& fromlist = site.fromlist;
            bool optional = is_optional_import(pe, site, import_error_iat, reraise_helpers);
            bool relative = level > 0;
            std::vector<Dependency> candidates;

            auto add_dep = [&](const std::string& name, const std::string& kind) {
                Dependency dep;
                dep.name = name;
                dep.kind = kind;
                dep.relative = relative;
                dep.level = relative ? level : 0;
                dep.optional = optional;
                dep.module = chunk_full;
                candidates.push_back(std::move(dep));
            };

            if (relative) {
                std::string dots(static_cast<size_t>(level), '.');
                if (package_context.has_value() && !package_context->empty()) {
                    if (!module_value.empty()) {
                        auto resolved_base = resolve_relative_name(package_context, level, module_value);
                        if (resolved_base.has_value()) {
                            add_dep(*resolved_base, "relative");
                            for (const auto& item : fromlist) {
                                if (item == "*") {
                                    continue;
                                }
                                if (is_submodule(*resolved_base, item, known_modules, static_modules)) {
                                    add_dep(*resolved_base + "." + item, "relative");
                                }
                            }
                        }
                    } else {
                        for (const auto& item : fromlist) {
                            if (item == "*") {
                                continue;
                            }
                            auto resolved = resolve_relative_name(package_context, level, item);
                            add_dep(resolved.has_value() ? *resolved : dots + item, "relative");
                        }
                    }
                } else {
                    if (!module_value.empty()) {
                        add_dep(dots + module_value, "relative");
                    } else {
                        for (const auto& item : fromlist) {
                            if (item == "*") {
                                continue;
                            }
                            add_dep(dots + item, "relative");
                        }
                    }
                }
            } else {
                if (!module_value.empty()) {
                    add_dep(module_value, fromlist.empty() ? "import" : "from");
                    for (const auto& item : fromlist) {
                        if (item == "*") {
                            continue;
                        }
                        if (is_submodule(module_value, item, known_modules, static_modules)) {
                            add_dep(module_value + "." + item, "from");
                        }
                    }
                }
            }

            for (const auto& dep : candidates) {
                auto key = std::make_tuple(dep.module, dep.name, dep.relative);
                auto it = index_by_key.find(key);
                if (it != index_by_key.end()) {
                    results[it->second].optional = results[it->second].optional && dep.optional;
                    continue;
                }
                index_by_key[key] = results.size();
                results.push_back(dep);
            }
        }
    }

    AnalysisResult analysis;
    analysis.file = pe.basename_utf8();
    analysis.module = module_name;
    if (path_full.has_value() && module_chunks.size() == 1 &&
        (*path_full == module_name || ends_with(*path_full, "." + module_name))) {
        analysis.module = *path_full;
    }
    analysis.modules = module_names;
    analysis.dependencies = results;
    return analysis;
}

static std::string json_escape(const std::string& text) {
    std::string out;
    out.reserve(text.size() + 8);
    out.push_back('"');
    for (unsigned char c : text) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    snprintf(buf, sizeof(buf), "\\u%04x", c);
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    out.push_back('"');
    return out;
}

static std::string analysis_to_json(const AnalysisResult& analysis) {
    std::ostringstream out;
    out << "{\"file\":" << json_escape(analysis.file)
        << ",\"module\":" << json_escape(analysis.module)
        << ",\"modules\":[";
    for (size_t i = 0; i < analysis.modules.size(); ++i) {
        if (i) out << ",";
        out << json_escape(analysis.modules[i]);
    }
    out << "],\"dependencies\":[";
    for (size_t i = 0; i < analysis.dependencies.size(); ++i) {
        const Dependency& dep = analysis.dependencies[i];
        if (i) out << ",";
        out << "{\"name\":" << json_escape(dep.name)
            << ",\"kind\":" << json_escape(dep.kind)
            << ",\"relative\":" << (dep.relative ? "true" : "false")
            << ",\"level\":" << dep.level
            << ",\"optional\":" << (dep.optional ? "true" : "false")
            << ",\"module\":" << json_escape(dep.module)
            << "}";
    }
    out << "]}";
    return out.str();
}

static char* dup_string(const std::string& text) {
    char* buffer = static_cast<char*>(std::malloc(text.size() + 1));
    if (!buffer) {
        return nullptr;
    }
    memcpy(buffer, text.data(), text.size());
    buffer[text.size()] = '\0';
    return buffer;
}

}  // namespace pydnat

extern "C" char* pyd_deps_analyze(const char* utf8_path, const char* static_index) {
    try {
        if (!utf8_path) {
            throw pydnat::AnalysisError("missing .pyd path");
        }
        std::unordered_set<std::string> static_modules;
        if (static_index) {
            static_modules = pydnat::parse_static_index(static_index);
        }
        pydnat::AnalysisResult analysis = pydnat::analyze_pyd(utf8_path, static_modules);
        std::string json = "{\"ok\":true,\"analysis\":" + pydnat::analysis_to_json(analysis) + "}";
        return pydnat::dup_string(json);
    } catch (const std::exception& exc) {
        std::string json = "{\"ok\":false,\"error\":" + pydnat::json_escape(exc.what()) + "}";
        return pydnat::dup_string(json);
    } catch (...) {
        std::string json = "{\"ok\":false,\"error\":\"unknown native analysis error\"}";
        return pydnat::dup_string(json);
    }
}

extern "C" void pyd_deps_free(void* ptr) {
    std::free(ptr);
}
