// packgo_icon.cpp - 替换 exe 图标资源，支持 .ico 与 stb_image 解码的图片。

#include "packgo_icon.h"

#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

#define STB_IMAGE_IMPLEMENTATION
#define STBI_NO_STDIO
#include "stb_image.h"

namespace {

constexpr WORD kResourceTypeIcon = 3;
constexpr WORD kResourceTypeGroupIcon = 14;

struct IconImage {
    uint8_t width = 0;
    uint8_t height = 0;
    uint8_t color_count = 0;
    uint8_t reserved = 0;
    uint16_t planes = 1;
    uint16_t bit_count = 32;
    std::vector<uint8_t> data;
};

void set_error(wchar_t *error, size_t capacity, const std::wstring &text)
{
    if (error == nullptr || capacity == 0) {
        return;
    }
    size_t count = std::min(capacity - 1, text.size());
    std::memcpy(error, text.c_str(), count * sizeof(wchar_t));
    error[count] = L'\0';
}

std::wstring win_error(const wchar_t *what, DWORD code)
{
    wchar_t buffer[512];
    DWORD length = FormatMessageW(
        FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS,
        nullptr, code, 0, buffer, static_cast<DWORD>(sizeof(buffer) / sizeof(buffer[0])),
        nullptr);
    std::wstring message(what);
    message += L" (error ";
    message += std::to_wstring(code);
    message += L")";
    if (length > 0) {
        message += L": ";
        message.append(buffer, length);
        while (!message.empty() &&
               (message.back() == L'\r' || message.back() == L'\n' ||
                message.back() == L' ')) {
            message.pop_back();
        }
    }
    return message;
}

bool read_file(const std::wstring &path, std::vector<uint8_t> &data,
               std::wstring &error)
{
    HANDLE handle = CreateFileW(path.c_str(), GENERIC_READ,
                                FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                                OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (handle == INVALID_HANDLE_VALUE) {
        error = win_error(L"cannot open icon file", GetLastError());
        return false;
    }

    LARGE_INTEGER size{};
    if (!GetFileSizeEx(handle, &size) || size.QuadPart <= 0) {
        error = L"icon file is empty or cannot be read";
        CloseHandle(handle);
        return false;
    }
    if (size.QuadPart > 64LL * 1024 * 1024) {
        error = L"icon file is too large (limit 64 MB)";
        CloseHandle(handle);
        return false;
    }

    data.resize(static_cast<size_t>(size.QuadPart));
    size_t total = 0;
    while (total < data.size()) {
        DWORD chunk = static_cast<DWORD>(
            std::min<size_t>(data.size() - total, 1u << 20));
        DWORD got = 0;
        if (!ReadFile(handle, data.data() + total, chunk, &got, nullptr)) {
            error = win_error(L"cannot read icon file", GetLastError());
            CloseHandle(handle);
            return false;
        }
        if (got == 0) {
            break;
        }
        total += got;
    }
    CloseHandle(handle);
    if (total != data.size()) {
        error = L"short read while reading icon file";
        return false;
    }
    return true;
}

uint16_t get16(const uint8_t *data)
{
    return static_cast<uint16_t>(data[0] | (static_cast<uint16_t>(data[1]) << 8));
}

uint32_t get32(const uint8_t *data)
{
    return static_cast<uint32_t>(data[0]) |
           (static_cast<uint32_t>(data[1]) << 8) |
           (static_cast<uint32_t>(data[2]) << 16) |
           (static_cast<uint32_t>(data[3]) << 24);
}

void append16(std::vector<uint8_t> &data, uint16_t value)
{
    data.push_back(static_cast<uint8_t>(value & 0xff));
    data.push_back(static_cast<uint8_t>((value >> 8) & 0xff));
}

void append32(std::vector<uint8_t> &data, uint32_t value)
{
    data.push_back(static_cast<uint8_t>(value & 0xff));
    data.push_back(static_cast<uint8_t>((value >> 8) & 0xff));
    data.push_back(static_cast<uint8_t>((value >> 16) & 0xff));
    data.push_back(static_cast<uint8_t>((value >> 24) & 0xff));
}

void store16(std::vector<uint8_t> &data, size_t offset, uint16_t value)
{
    data[offset] = static_cast<uint8_t>(value & 0xff);
    data[offset + 1] = static_cast<uint8_t>((value >> 8) & 0xff);
}

void store32(std::vector<uint8_t> &data, size_t offset, uint32_t value)
{
    data[offset] = static_cast<uint8_t>(value & 0xff);
    data[offset + 1] = static_cast<uint8_t>((value >> 8) & 0xff);
    data[offset + 2] = static_cast<uint8_t>((value >> 16) & 0xff);
    data[offset + 3] = static_cast<uint8_t>((value >> 24) & 0xff);
}

bool is_ico(const std::vector<uint8_t> &data)
{
    return data.size() >= 6 && data[0] == 0 && data[1] == 0 &&
           data[2] == 1 && data[3] == 0;
}

bool parse_ico(const std::vector<uint8_t> &raw, std::vector<IconImage> &images,
               std::wstring &error)
{
    if (!is_ico(raw)) {
        error = L"invalid .ico header";
        return false;
    }
    uint16_t count = get16(raw.data() + 4);
    if (count == 0 || count > 256) {
        error = L"invalid .ico image count";
        return false;
    }
    images.clear();
    images.reserve(count);
    for (uint16_t i = 0; i < count; ++i) {
        size_t offset = 6 + static_cast<size_t>(i) * 16;
        if (offset + 16 > raw.size()) {
            error = L"truncated .ico directory";
            return false;
        }
        uint32_t bytes = get32(raw.data() + offset + 8);
        uint32_t image_offset = get32(raw.data() + offset + 12);
        if (bytes == 0 || image_offset > raw.size() ||
            bytes > raw.size() - image_offset) {
            error = L"invalid .ico image offset or size";
            return false;
        }
        IconImage image;
        image.width = raw[offset];
        image.height = raw[offset + 1];
        image.color_count = raw[offset + 2];
        image.reserved = raw[offset + 3];
        image.planes = get16(raw.data() + offset + 4);
        image.bit_count = get16(raw.data() + offset + 6);
        image.data.assign(raw.begin() + image_offset,
                          raw.begin() + image_offset + bytes);
        images.push_back(std::move(image));
    }
    return true;
}

std::vector<uint8_t> resize_rgba(const uint8_t *source, int source_width,
                                 int source_height, int size)
{
    std::vector<uint8_t> output(static_cast<size_t>(size) * size * 4);
    for (int y = 0; y < size; ++y) {
        float source_y = (static_cast<float>(y) + 0.5f) * source_height / size - 0.5f;
        int y0 = static_cast<int>(std::floor(source_y));
        float fy = source_y - y0;
        int y1 = y0 + 1;
        if (y0 < 0) {
            y0 = 0;
            y1 = 0;
            fy = 0.0f;
        } else if (y0 >= source_height - 1) {
            y0 = source_height - 1;
            y1 = y0;
            fy = 0.0f;
        }
        for (int x = 0; x < size; ++x) {
            float source_x = (static_cast<float>(x) + 0.5f) * source_width / size - 0.5f;
            int x0 = static_cast<int>(std::floor(source_x));
            float fx = source_x - x0;
            int x1 = x0 + 1;
            if (x0 < 0) {
                x0 = 0;
                x1 = 0;
                fx = 0.0f;
            } else if (x0 >= source_width - 1) {
                x0 = source_width - 1;
                x1 = x0;
                fx = 0.0f;
            }

            const uint8_t *p00 = source + (static_cast<size_t>(y0) * source_width + x0) * 4;
            const uint8_t *p10 = source + (static_cast<size_t>(y0) * source_width + x1) * 4;
            const uint8_t *p01 = source + (static_cast<size_t>(y1) * source_width + x0) * 4;
            const uint8_t *p11 = source + (static_cast<size_t>(y1) * source_width + x1) * 4;
            uint8_t *out = output.data() + (static_cast<size_t>(y) * size + x) * 4;
            for (int channel = 0; channel < 4; ++channel) {
                float top = p00[channel] * (1.0f - fx) + p10[channel] * fx;
                float bottom = p01[channel] * (1.0f - fx) + p11[channel] * fx;
                float value = top * (1.0f - fy) + bottom * fy;
                out[channel] = static_cast<uint8_t>(
                    std::clamp(value + 0.5f, 0.0f, 255.0f));
            }
        }
    }
    return output;
}

std::vector<uint8_t> make_dib(const std::vector<uint8_t> &rgba, int size)
{
    const int xor_bytes = size * size * 4;
    const int mask_stride = ((size + 31) / 32) * 4;
    const int mask_bytes = mask_stride * size;
    std::vector<uint8_t> dib(40 + xor_bytes + mask_bytes, 0);

    store32(dib, 0, 40);
    store32(dib, 4, static_cast<uint32_t>(size));
    store32(dib, 8, static_cast<uint32_t>(size * 2));
    store16(dib, 12, 1);
    store16(dib, 14, 32);
    store32(dib, 16, 0);
    store32(dib, 20, static_cast<uint32_t>(xor_bytes + mask_bytes));
    store32(dib, 24, 0);
    store32(dib, 28, 0);
    store32(dib, 32, 0);
    store32(dib, 36, 0);

    size_t pos = 40;
    for (int y = size - 1; y >= 0; --y) {
        const uint8_t *row = rgba.data() + static_cast<size_t>(y) * size * 4;
        for (int x = 0; x < size; ++x) {
            const uint8_t *pixel = row + static_cast<size_t>(x) * 4;
            dib[pos++] = pixel[2];
            dib[pos++] = pixel[1];
            dib[pos++] = pixel[0];
            dib[pos++] = pixel[3];
        }
    }

    const size_t mask_start = 40 + xor_bytes;
    for (int y = 0; y < size; ++y) {
        uint8_t *mask_row = dib.data() + mask_start +
                            static_cast<size_t>(size - 1 - y) * mask_stride;
        const uint8_t *row = rgba.data() + static_cast<size_t>(y) * size * 4;
        for (int x = 0; x < size; ++x) {
            if (row[static_cast<size_t>(x) * 4 + 3] < 128) {
                mask_row[x / 8] |= static_cast<uint8_t>(0x80u >> (x % 8));
            }
        }
    }
    return dib;
}

bool make_icons_from_image(const std::vector<uint8_t> &raw,
                           std::vector<IconImage> &images,
                           std::wstring &error)
{
    int width = 0;
    int height = 0;
    int channels = 0;
    stbi_uc *pixels = stbi_load_from_memory(
        raw.data(), static_cast<int>(raw.size()), &width, &height, &channels, 4);
    if (pixels == nullptr || width <= 0 || height <= 0) {
        const char *reason = stbi_failure_reason();
        std::wstring detail;
        if (reason != nullptr) {
            int length = MultiByteToWideChar(CP_UTF8, 0, reason, -1, nullptr, 0);
            if (length > 1) {
                std::vector<wchar_t> buffer(static_cast<size_t>(length), L'\0');
                MultiByteToWideChar(CP_UTF8, 0, reason, -1, buffer.data(), length);
                detail.assign(buffer.data());
            }
        }
        error = L"cannot decode icon image";
        if (!detail.empty()) {
            error += L": ";
            error += detail;
        }
        if (pixels != nullptr) {
            stbi_image_free(pixels);
        }
        return false;
    }

    static const int sizes[] = {16, 24, 32, 48, 64, 128, 256};
    images.clear();
    images.reserve(sizeof(sizes) / sizeof(sizes[0]));
    for (int size : sizes) {
        std::vector<uint8_t> rgba = resize_rgba(pixels, width, height, size);
        IconImage image;
        image.width = static_cast<uint8_t>(size >= 256 ? 0 : size);
        image.height = static_cast<uint8_t>(size >= 256 ? 0 : size);
        image.color_count = 0;
        image.reserved = 0;
        image.planes = 1;
        image.bit_count = 32;
        image.data = make_dib(rgba, size);
        images.push_back(std::move(image));
    }
    stbi_image_free(pixels);
    return true;
}

struct ResourceRef {
    bool named = false;
    WORD id = 0;
    std::wstring name;
    WORD language = 0;
};

struct EnumState {
    LPCWSTR type = nullptr;
    std::vector<ResourceRef> *refs = nullptr;
};

BOOL CALLBACK collect_language(HMODULE, LPCWSTR, LPCWSTR, WORD language,
                               LONG_PTR param)
{
    auto *languages = reinterpret_cast<std::vector<WORD> *>(param);
    languages->push_back(language);
    return TRUE;
}

BOOL CALLBACK collect_resource_names(HMODULE module, LPCWSTR type, LPWSTR name,
                                     LONG_PTR param)
{
    auto *state = reinterpret_cast<EnumState *>(param);
    ResourceRef base;
    if (IS_INTRESOURCE(name)) {
        base.named = false;
        base.id = static_cast<WORD>(reinterpret_cast<uintptr_t>(name));
    } else if (name != nullptr && *name != L'\0') {
        base.named = true;
        base.name = name;
    } else {
        return TRUE;
    }

    std::vector<WORD> languages;
    EnumResourceLanguagesW(module, type, name, collect_language,
                           reinterpret_cast<LONG_PTR>(&languages));
    if (languages.empty()) {
        languages.push_back(0);
    }
    for (WORD language : languages) {
        ResourceRef ref = base;
        ref.language = language;
        state->refs->push_back(ref);
    }
    return TRUE;
}

bool update_icon_resources(const std::wstring &exe_path,
                           const std::vector<IconImage> &images,
                           std::wstring &error)
{
    HMODULE module = LoadLibraryExW(exe_path.c_str(), nullptr,
                                    LOAD_LIBRARY_AS_DATAFILE);
    if (module == nullptr) {
        error = win_error(L"cannot inspect launcher resources", GetLastError());
        return false;
    }
    std::vector<ResourceRef> groups;
    std::vector<ResourceRef> icons;
    EnumState group_state{MAKEINTRESOURCEW(kResourceTypeGroupIcon), &groups};
    EnumState icon_state{MAKEINTRESOURCEW(kResourceTypeIcon), &icons};
    EnumResourceNamesW(module, group_state.type, collect_resource_names,
                       reinterpret_cast<LONG_PTR>(&group_state));
    EnumResourceNamesW(module, icon_state.type, collect_resource_names,
                       reinterpret_cast<LONG_PTR>(&icon_state));
    FreeLibrary(module);

    if (images.empty() && groups.empty() && icons.empty()) {
        return true;
    }

    HANDLE update = BeginUpdateResourceW(exe_path.c_str(), FALSE);
    if (update == nullptr) {
        error = win_error(L"cannot open launcher for icon update", GetLastError());
        return false;
    }

    bool ok = true;
    for (const ResourceRef &ref : groups) {
        LPCWSTR name = ref.named ? ref.name.c_str() : MAKEINTRESOURCEW(ref.id);
        if (!UpdateResourceW(update, MAKEINTRESOURCEW(kResourceTypeGroupIcon),
                             name, ref.language, nullptr, 0)) {
            ok = false;
            break;
        }
    }
    if (ok) {
        for (const ResourceRef &ref : icons) {
            LPCWSTR name = ref.named ? ref.name.c_str() : MAKEINTRESOURCEW(ref.id);
            if (!UpdateResourceW(update, MAKEINTRESOURCEW(kResourceTypeIcon),
                                 name, ref.language, nullptr, 0)) {
                ok = false;
                break;
            }
        }
    }

    if (ok) {
        for (size_t i = 0; i < images.size(); ++i) {
            WORD id = static_cast<WORD>(i + 1);
            if (!UpdateResourceW(update, MAKEINTRESOURCEW(kResourceTypeIcon),
                                 MAKEINTRESOURCEW(id), 0,
                                 const_cast<uint8_t *>(images[i].data.data()),
                                 static_cast<DWORD>(images[i].data.size()))) {
                ok = false;
                break;
            }
        }
    }

    if (ok && !images.empty()) {
        std::vector<uint8_t> group;
        append16(group, 0);
        append16(group, 1);
        append16(group, static_cast<uint16_t>(images.size()));
        for (size_t i = 0; i < images.size(); ++i) {
            group.push_back(images[i].width);
            group.push_back(images[i].height);
            group.push_back(images[i].color_count);
            group.push_back(images[i].reserved);
            append16(group, images[i].planes);
            append16(group, images[i].bit_count);
            append32(group, static_cast<uint32_t>(images[i].data.size()));
            append16(group, static_cast<uint16_t>(i + 1));
        }
        if (!UpdateResourceW(update, MAKEINTRESOURCEW(kResourceTypeGroupIcon),
                             MAKEINTRESOURCEW(1), 0, group.data(),
                             static_cast<DWORD>(group.size()))) {
            ok = false;
        }
    }

    if (!ok) {
        DWORD code = GetLastError();
        EndUpdateResourceW(update, TRUE);
        error = win_error(L"cannot update icon resources", code);
        return false;
    }

    if (!EndUpdateResourceW(update, FALSE)) {
        error = win_error(L"cannot commit icon resources", GetLastError());
        return false;
    }
    return true;
}

}

int packgo_set_icon(const wchar_t *exe_path,
                    const wchar_t *icon_path,
                    wchar_t *error,
                    size_t error_capacity)
{
    set_error(error, error_capacity, L"");
    if (exe_path == nullptr || *exe_path == L'\0') {
        set_error(error, error_capacity, L"missing executable path");
        return 1;
    }

    std::wstring detail;
    std::vector<IconImage> images;
    if (icon_path != nullptr && *icon_path != L'\0') {
        std::vector<uint8_t> raw;
        if (!read_file(icon_path, raw, detail)) {
            set_error(error, error_capacity, detail);
            return 2;
        }

        bool ok = false;
        if (is_ico(raw)) {
            ok = parse_ico(raw, images, detail);
        } else {
            ok = make_icons_from_image(raw, images, detail);
        }
        if (!ok) {
            set_error(error, error_capacity, detail);
            return 3;
        }
        if (images.empty()) {
            set_error(error, error_capacity, L"icon contains no images");
            return 3;
        }
    }

    if (!update_icon_resources(exe_path, images, detail)) {
        set_error(error, error_capacity, detail);
        return 4;
    }
    return 0;
}
