// packgo_pack.cpp - 打包器命令行外壳：内嵌 packgo_pack.py 并交给 python 执行，
// 同时负责写入 exe 图标、版本信息与启动器标记资源。

#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif

#include <windows.h>
#include <shellapi.h>

#include <string>
#include <vector>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <cwctype>

#include "pack_code.h"
#include "packgo_icon.h"
#include "pyd_deps_native.h"

#ifndef PACKGO_PACK_VERSION
#define PACKGO_PACK_VERSION "1.6.0"
#endif

namespace {

const wchar_t kLauncherName[] = L"PackGo.exe";

std::wstring join_path(const std::wstring &dir, const std::wstring &name) {
    if (dir.empty()) return name;
    wchar_t tail = dir[dir.size() - 1];
    if (tail == L'\\' || tail == L'/') return dir + name;
    return dir + L"\\" + name;
}

bool file_exists(const std::wstring &path) {
    DWORD attr = GetFileAttributesW(path.c_str());
    return attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_DIRECTORY);
}

bool dir_exists(const std::wstring &path) {
    DWORD attr = GetFileAttributesW(path.c_str());
    return attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY);
}

std::wstring exe_path() {
    wchar_t buffer[MAX_PATH * 4];
    DWORD got = GetModuleFileNameW(nullptr, buffer, static_cast<DWORD>(sizeof(buffer) / sizeof(buffer[0])));
    if (got == 0) return std::wstring();
    return std::wstring(buffer, got);
}

std::wstring exe_dir() {
    std::wstring path = exe_path();
    size_t pos = path.find_last_of(L"\\/");
    return pos == std::wstring::npos ? std::wstring() : path.substr(0, pos);
}

std::wstring quote(const std::wstring &arg) {
    if (arg.empty()) return L"\"\"";
    bool need = false;
    for (wchar_t c : arg) {
        if (c == L' ' || c == L'\t' || c == L'"') {
            need = true;
            break;
        }
    }
    if (!need) return arg;
    std::wstring out;
    out.push_back(L'"');
    int backslashes = 0;
    for (wchar_t c : arg) {
        if (c == L'\\') {
            ++backslashes;
            continue;
        }
        if (c == L'"') {
            out.append(static_cast<size_t>(backslashes) * 2 + 1, L'\\');
            out.push_back(L'"');
            backslashes = 0;
        } else {
            out.append(static_cast<size_t>(backslashes), L'\\');
            backslashes = 0;
            out.push_back(c);
        }
    }
    out.append(static_cast<size_t>(backslashes) * 2, L'\\');
    out.push_back(L'"');
    return out;
}

std::string wide_to_utf8(const std::wstring &text) {
    if (text.empty()) return std::string();
    int size = WideCharToMultiByte(CP_UTF8, 0, text.c_str(), static_cast<int>(text.size()),
                                   nullptr, 0, nullptr, nullptr);
    std::string out(static_cast<size_t>(size), '\0');
    WideCharToMultiByte(CP_UTF8, 0, text.c_str(), static_cast<int>(text.size()),
                        out.data(), size, nullptr, nullptr);
    return out;
}

void report_error(const std::wstring &message) {
    fprintf(stderr, "%s\n", wide_to_utf8(message).c_str());
    fflush(stderr);
    if (GetStdHandle(STD_ERROR_HANDLE) == nullptr || GetStdHandle(STD_ERROR_HANDLE) == INVALID_HANDLE_VALUE) {
        MessageBoxW(nullptr, message.c_str(), L"packgo_pack", MB_ICONERROR | MB_OK);
    }
}

std::vector<std::wstring> arguments() {
    int argc = 0;
    LPWSTR *argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    std::vector<std::wstring> out;
    if (!argv) return out;
    for (int i = 1; i < argc; ++i) out.push_back(argv[i]);
    LocalFree(argv);
    return out;
}


std::string run_capture(const std::wstring &command) {
    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    HANDLE read_end = nullptr;
    HANDLE write_end = nullptr;
    if (!CreatePipe(&read_end, &write_end, &sa, 0)) return std::string();
    SetHandleInformation(read_end, HANDLE_FLAG_INHERIT, 0);

    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    si.hStdOutput = write_end;
    si.hStdError = write_end;

    PROCESS_INFORMATION pi{};
    std::vector<wchar_t> buffer(command.begin(), command.end());
    buffer.push_back(L'\0');
    BOOL ok = CreateProcessW(nullptr, buffer.data(), nullptr, nullptr, TRUE,
                             CREATE_NO_WINDOW, nullptr, nullptr, &si, &pi);
    CloseHandle(write_end);
    std::string output;
    if (ok) {
        char chunk[4096];
        DWORD got = 0;
        while (ReadFile(read_end, chunk, sizeof(chunk), &got, nullptr) && got > 0) {
            output.append(chunk, got);
        }
        WaitForSingleObject(pi.hProcess, INFINITE);
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
    }
    CloseHandle(read_end);
    return output;
}


std::wstring trim_spaces(const std::wstring &text) {
    size_t first = text.find_first_not_of(L" \t\r\n");
    if (first == std::wstring::npos) return std::wstring();
    size_t last = text.find_last_not_of(L" \t\r\n");
    return text.substr(first, last - first + 1);
}

std::wstring read_reg_string(HKEY root, const std::wstring &subkey, const std::wstring &value_name) {
    HKEY key = nullptr;
    if (RegOpenKeyExW(root, subkey.c_str(), 0, KEY_READ, &key) != ERROR_SUCCESS) return std::wstring();
    wchar_t buffer[MAX_PATH * 4];
    DWORD size = sizeof(buffer);
    DWORD type = 0;
    std::wstring out;
    if (RegQueryValueExW(key, value_name.c_str(), nullptr, &type,
                         reinterpret_cast<LPBYTE>(buffer), &size) == ERROR_SUCCESS &&
        (type == REG_SZ || type == REG_EXPAND_SZ)) {
        out.assign(buffer);
    }
    RegCloseKey(key);
    if (type == REG_EXPAND_SZ) {
        wchar_t expanded[MAX_PATH * 4];
        if (ExpandEnvironmentStringsW(out.c_str(), expanded,
                                      static_cast<DWORD>(sizeof(expanded) / sizeof(expanded[0])))) {
            out.assign(expanded);
        }
    }
    return out;
}

std::wstring lower_basename(const std::wstring &path) {
    size_t pos = path.find_last_of(L"\\/");
    std::wstring name = pos == std::wstring::npos ? path : path.substr(pos + 1);
    for (wchar_t &c : name) c = static_cast<wchar_t>(towlower(c));
    return name;
}

std::wstring python_on_path() {
    wchar_t path_env[32768];
    DWORD size = GetEnvironmentVariableW(L"PATH", path_env, 32768);
    if (size == 0 || size >= 32768) return std::wstring();
    std::wstring text(path_env, size);
    size_t start = 0;
    while (start <= text.size()) {
        size_t end = text.find(L';', start);
        std::wstring dir = text.substr(start, end == std::wstring::npos ? std::wstring::npos : end - start);
        dir = trim_spaces(dir);
        if (!dir.empty()) {
            if (dir.size() >= 2 && dir.front() == L'"' && dir.back() == L'"') {
                dir = dir.substr(1, dir.size() - 2);
            }
            std::wstring exe = join_path(dir, L"python.exe");
            if (file_exists(exe)) return exe;
        }
        if (end == std::wstring::npos) break;
        start = end + 1;
    }
    return std::wstring();
}

std::wstring python_from_association() {
    std::wstring progid = read_reg_string(HKEY_CLASSES_ROOT, L".py", L"");
    progid = trim_spaces(progid);
    if (progid.empty()) return std::wstring();
    std::wstring command = read_reg_string(HKEY_CLASSES_ROOT, progid + L"\\shell\\open\\command", L"");
    command = trim_spaces(command);
    if (command.empty()) return std::wstring();

    std::wstring exe;
    if (command[0] == L'"') {
        size_t close = command.find(L'"', 1);
        if (close == std::wstring::npos) return std::wstring();
        exe = command.substr(1, close - 1);
    } else {
        size_t space = command.find_first_of(L" \t");
        exe = command.substr(0, space == std::wstring::npos ? std::wstring::npos : space);
    }
    if (exe.empty() || !file_exists(exe)) return std::wstring();

    std::wstring name = lower_basename(exe);
    if (name == L"py.exe" || name == L"pyw.exe") {
        std::string out = run_capture(quote(exe) + L" -c " +
                                      quote(L"import sys;print(sys.executable)"));
        std::wstring text(out.begin(), out.end());
        size_t end = text.find_first_of(L"\r\n");
        if (end != std::wstring::npos) text = text.substr(0, end);
        text = trim_spaces(text);
        if (!text.empty() && file_exists(text)) return text;
        return std::wstring();
    }
    return exe;
}

std::wstring resolve_python_path(const std::wstring &candidate) {
    if (candidate.empty()) return std::wstring();
    if (file_exists(candidate)) return candidate;
    if (!dir_exists(candidate)) return std::wstring();
    std::wstring exe = join_path(candidate, L"python.exe");
    if (file_exists(exe)) return exe;
    exe = join_path(join_path(candidate, L"Scripts"), L"python.exe");
    if (file_exists(exe)) return exe;
    return std::wstring();
}

std::wstring choose_python(const std::wstring &forced, bool verbose) {
    if (!forced.empty()) {
        std::wstring full = resolve_python_path(forced);
        if (full.empty()) {
            report_error(L"--python not found: " + forced);
            return std::wstring();
        }
        return full;
    }
    wchar_t env_value[32768];
    if (GetEnvironmentVariableW(L"PACKGO_PYTHON", env_value,
                                static_cast<DWORD>(sizeof(env_value) / sizeof(env_value[0]))) > 0) {
        std::wstring full = resolve_python_path(env_value);
        if (!full.empty()) return full;
    }

    std::wstring python = python_on_path();
    std::wstring source = L"PATH";
    if (python.empty()) {
        python = python_from_association();
        source = L".py association";
    }
    if (python.empty()) {
        report_error(L"python.exe not found on PATH and no usable .py association; "
                     L"pass --python <python.exe>");
        return std::wstring();
    }
    if (verbose) fprintf(stderr, "using %ls (%ls)\n", python.c_str(), source.c_str());
    return python;
}


int run_core(const std::wstring &python, const std::vector<std::wstring> &forward) {
    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    HANDLE read_end = nullptr;
    HANDLE write_end = nullptr;
    if (!CreatePipe(&read_end, &write_end, &sa, 0)) {
        report_error(L"CreatePipe failed");
        return 1;
    }
    SetHandleInformation(write_end, HANDLE_FLAG_INHERIT, 0);

    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = read_end;
    si.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    si.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    if (si.hStdOutput == nullptr || si.hStdOutput == INVALID_HANDLE_VALUE) {
        si.hStdOutput = GetStdHandle(STD_ERROR_HANDLE);
    }

    std::wstring command = quote(python) + L" -I -";
    for (const auto &arg : forward) command += L" " + quote(arg);


    PROCESS_INFORMATION pi{};
    std::vector<wchar_t> buffer(command.begin(), command.end());
    buffer.push_back(L'\0');
    BOOL ok = CreateProcessW(nullptr, buffer.data(), nullptr, nullptr, TRUE, 0,
                             nullptr, nullptr, &si, &pi);
    CloseHandle(read_end);
    if (!ok) {
        CloseHandle(write_end);
        report_error(L"cannot start " + python + L" (error " +
                     std::to_wstring(GetLastError()) + L")");
        return 1;
    }

    const char *parts[] = { pack_core_source() };
    bool broken = false;
    for (size_t part = 0; part < sizeof(parts) / sizeof(parts[0]) && !broken; ++part) {
        const char *cursor = parts[part];
        size_t remaining = strlen(cursor);
        while (remaining > 0) {
            DWORD chunk = static_cast<DWORD>(remaining > 65536 ? 65536 : remaining);
            DWORD written = 0;
            if (!WriteFile(write_end, cursor, chunk, &written, nullptr) || written == 0) {
                broken = true;
                break;
            }
            cursor += written;
            remaining -= written;
        }
    }
    CloseHandle(write_end);

    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code_out = 1;
    GetExitCodeProcess(pi.hProcess, &code_out);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    if (broken) {
        report_error(L"failed to feed the packer source to Python");
        return 1;
    }
    return static_cast<int>(code_out);
}

std::wstring launcher_path() {
    std::wstring path = join_path(exe_dir(), kLauncherName);
    return file_exists(path) ? path : std::wstring();
}


bool set_marker_resource(const std::wstring &exe_path, const wchar_t *name,
                         const wchar_t *label, std::wstring &message) {
    HANDLE update = BeginUpdateResourceW(exe_path.c_str(), FALSE);
    if (update == nullptr) {
        message = L"cannot open launcher for resource update (error " +
                  std::to_wstring(GetLastError()) + L")";
        return false;
    }
    const unsigned char data[] = {1};
    if (!UpdateResourceW(update, L"PACKGO", name, 0,
                         const_cast<unsigned char *>(data), sizeof(data))) {
        DWORD code = GetLastError();
        EndUpdateResourceW(update, TRUE);
        message = L"cannot write " + std::wstring(label) + L" resource (error " +
                  std::to_wstring(code) + L")";
        return false;
    }
    if (!EndUpdateResourceW(update, FALSE)) {
        message = L"cannot commit " + std::wstring(label) + L" resource (error " +
                  std::to_wstring(GetLastError()) + L")";
        return false;
    }
    return true;
}

bool set_require_admin(const std::wstring &exe_path, std::wstring &message) {
    return set_marker_resource(exe_path, L"REQUIRE_ADMIN", L"require-admin", message);
}

bool set_single_instance(const std::wstring &exe_path, std::wstring &message) {
    return set_marker_resource(exe_path, L"SINGLE_INSTANCE", L"single-instance", message);
}

bool set_anti_vm(const std::wstring &exe_path, std::wstring &message) {
    return set_marker_resource(exe_path, L"ANTI_VM", L"anti-vm", message);
}

bool set_encrypted(const std::wstring &exe_path, std::wstring &message) {
    return set_marker_resource(exe_path, L"ENCRYPTED", L"encrypted", message);
}

constexpr WORD kResourceTypeVersion = 16;

struct VersionResourceRef {
    bool named = false;
    WORD id = 0;
    std::wstring name;
    WORD language = 0;
};

BOOL CALLBACK collect_version_language(HMODULE, LPCWSTR, LPCWSTR, WORD language,
                                       LONG_PTR param) {
    reinterpret_cast<std::vector<WORD> *>(param)->push_back(language);
    return TRUE;
}

BOOL CALLBACK collect_version_names(HMODULE module, LPCWSTR type, LPWSTR name,
                                    LONG_PTR param) {
    auto *refs = reinterpret_cast<std::vector<VersionResourceRef> *>(param);
    VersionResourceRef base;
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
    EnumResourceLanguagesW(module, type, name, collect_version_language,
                           reinterpret_cast<LONG_PTR>(&languages));
    if (languages.empty()) languages.push_back(0);
    for (WORD language : languages) {
        VersionResourceRef ref = base;
        ref.language = language;
        refs->push_back(ref);
    }
    return TRUE;
}

bool read_version_blob(std::vector<unsigned char> &data, std::wstring &message) {
    HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
    if (input == nullptr || input == INVALID_HANDLE_VALUE) {
        message = L"cannot read version info resource from stdin";
        return false;
    }
    data.clear();
    unsigned char chunk[4096];
    for (;;) {
        DWORD got = 0;
        if (!ReadFile(input, chunk, sizeof(chunk), &got, nullptr)) {
            DWORD code = GetLastError();
            if (code == ERROR_BROKEN_PIPE) break;
            message = L"cannot read version info resource from stdin (error " +
                      std::to_wstring(code) + L")";
            return false;
        }
        if (got == 0) break;
        if (data.size() + got > 0xFFFF) {
            message = L"version info resource is too large";
            return false;
        }
        data.insert(data.end(), chunk, chunk + got);
    }
    if (data.size() < 6) {
        message = L"version info resource is empty";
        return false;
    }
    return true;
}

bool read_stdin_text(std::string &text) {
    HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
    if (input == nullptr || input == INVALID_HANDLE_VALUE) return false;
    text.clear();
    char chunk[4096];
    for (;;) {
        DWORD got = 0;
        if (!ReadFile(input, chunk, sizeof(chunk), &got, nullptr)) {
            DWORD code = GetLastError();
            if (code == ERROR_BROKEN_PIPE) break;
            return false;
        }
        if (got == 0) break;
        if (text.size() + got > 16 * 1024 * 1024) return false;
        text.append(chunk, got);
    }
    return true;
}

bool set_version_info(const std::wstring &exe_path, WORD language,
                      const std::vector<unsigned char> &data,
                      std::wstring &message) {
    HMODULE module = LoadLibraryExW(exe_path.c_str(), nullptr,
                                    LOAD_LIBRARY_AS_DATAFILE);
    if (module == nullptr) {
        message = L"cannot open launcher for version info update (error " +
                  std::to_wstring(GetLastError()) + L")";
        return false;
    }
    std::vector<VersionResourceRef> existing;
    EnumResourceNamesW(module, MAKEINTRESOURCEW(kResourceTypeVersion),
                       collect_version_names,
                       reinterpret_cast<LONG_PTR>(&existing));
    FreeLibrary(module);

    HANDLE update = BeginUpdateResourceW(exe_path.c_str(), FALSE);
    if (update == nullptr) {
        message = L"cannot open launcher for version info update (error " +
                  std::to_wstring(GetLastError()) + L")";
        return false;
    }
    bool ok = true;
    DWORD code = 0;
    for (const VersionResourceRef &ref : existing) {
        LPCWSTR name = ref.named ? ref.name.c_str() : MAKEINTRESOURCEW(ref.id);
        if (!UpdateResourceW(update, MAKEINTRESOURCEW(kResourceTypeVersion),
                             name, ref.language, nullptr, 0)) {
            code = GetLastError();
            ok = false;
            break;
        }
    }
    if (ok) {
        if (!UpdateResourceW(update, MAKEINTRESOURCEW(kResourceTypeVersion),
                             MAKEINTRESOURCEW(1), language,
                             const_cast<unsigned char *>(data.data()),
                             static_cast<DWORD>(data.size()))) {
            code = GetLastError();
            ok = false;
        }
    }
    if (!ok) {
        EndUpdateResourceW(update, TRUE);
        message = L"cannot write version info resource (error " +
                  std::to_wstring(code) + L")";
        return false;
    }
    if (!EndUpdateResourceW(update, FALSE)) {
        message = L"cannot commit version info resource (error " +
                  std::to_wstring(GetLastError()) + L")";
        return false;
    }
    return true;
}

void print_usage() {
    printf("packgo %s\n", PACKGO_PACK_VERSION);
    printf("Build a self-contained PackGo project from a Python installation or venv.\n\n");
    printf("usage: packgo [options] <script.py> [packer options]\n\n");
    printf("options:\n");
    printf("  --python <path>        python.exe, Python install directory, or\n");
    printf("                         venv/uv directory to copy from (default:\n");
    printf("                         the one `python` resolves to on PATH)\n");
    printf("  -v, --verbose          show which interpreter was picked\n");
    printf("  --help                 show this help\n");
    printf("  --version              print version\n\n");
    printf("packer options (forwarded):\n");
    printf("  --out <dir>            output folder (default: <script_dir>/<name>)\n");
    printf("  --name <name>          project name (default: script stem)\n");
    printf("  --icon PATH            icon for the generated exe\n");
    printf("                         (.ico/.png/.jpg/.bmp/.tga/.gif); none if omitted\n");
    printf("  --version-info PATH    fill PE VERSIONINFO from a JSON file\n");
    printf("  --require-admin        request administrator rights on startup\n");
    printf("                         (relaunch elevated through UAC if needed)\n");
    printf("  --single-instance      allow only one running instance of the exe\n");
    printf("                         (later launches exit immediately)\n");
    printf("  --anti-vm              exit with a message when started in a VM\n");
    printf("  --force                overwrite an existing output folder\n");
    printf("  --onefile              pack core into a compressed archive appended\n");
    printf("                         to the exe; extracts to a temp folder on\n");
    printf("                         startup and deletes it on exit\n");
    printf("  --encrypt              compress and AES-256 encrypt packaged Python\n");
    printf("                         code into core/.packgo/code.pak\n");
    printf("  --strip                remove metadata, tests, dev folders, PDB\n");
    printf("                         symbols, import libraries and C headers\n");
    printf("  --pyqt5-minimal        copy only the PyQt5/Qt5 files imports need\n");
    printf("  --pyside2-minimal      copy only the PySide2/Qt5 files imports need\n");
    printf("  --pyside6-minimal      copy only the PySide6/Qt6 files imports need\n");
    printf("  --pyqt6-minimal        copy only the PyQt6/Qt6 files imports need\n");
    printf("  --nicegui-minimal      drop unused optional NiceGUI element bundles\n");
    printf("  --opencv-minimal       drop unused OpenCV FFmpeg/cv2.data payload\n");
    printf("  --onnxruntime-minimal  keep only selectable ONNX provider DLLs\n");
    printf("  --scipy-minimal        keep only imported SciPy subpackages\n");
    printf("  --pywin32-minimal      drop win32com/pythonwin unless imported\n");
    printf("  --flet-client          bundle the Flet desktop client from its\n");
    printf("                         default ~/.flet/client cache\n");
    printf("  --runtime-dlls [MODULES]\n");
    printf("                         trim .runtime to imported extension modules;\n");
    printf("                         optional extra module names (ssl,sqlite3)\n");
    printf("                         --runtime-dlls=-tkinter skips optional Tk for CLI apps\n");
    printf("  --assets PATH[,PATH...]\n");
    printf("                         copy files/dirs/globs relative to the script\n");
    printf("                         directory into core; repeatable\n");
    printf("  --include-module MODULE\n");
    printf("                         treat MODULE as an unconditional import;\n");
    printf("                         import name (pkg.sub), repeatable\n");
    printf("  --analyse-pyd          analyse direct .pyd dependencies when no\n");
    printf("                         sibling .py or .pyi is available\n");
    printf("  --scripts              copy pip console/gui entry points into\n");
    printf("                         core/Scripts (launcher self-heals shebang)\n\n");
    printf("environment:\n");
    printf("  PACKGO_PYTHON          same as --python\n");
}

}

int main() {
    std::vector<std::wstring> raw = arguments();
    if (!raw.empty() && raw[0] == L"--pyd-deps") {
        if (raw.size() != 2) {
            report_error(L"usage: packgo_pack.exe --pyd-deps <module.pyd>");
            return 2;
        }
        std::string static_index;
        if (!read_stdin_text(static_index)) {
            report_error(L"cannot read pyd analysis input");
            return 1;
        }
        std::string path = wide_to_utf8(raw[1]);
        char *result = pyd_deps_analyze(path.c_str(), static_index.c_str());
        if (result == nullptr) {
            report_error(L"pyd analysis failed");
            return 1;
        }
        fwrite(result, 1, std::strlen(result), stdout);
        fputc('\n', stdout);
        fflush(stdout);
        pyd_deps_free(result);
        return 0;
    }
    if (!raw.empty() && raw[0] == L"--set-icon") {
        if (raw.size() < 2 || raw.size() > 3) {
            report_error(L"usage: packgo_pack.exe --set-icon <exe> [icon]");
            return 2;
        }
        const wchar_t *icon = raw.size() == 3 ? raw[2].c_str() : nullptr;
        wchar_t error[1024] = {};
        int result = packgo_set_icon(raw[1].c_str(), icon, error, 1024);
        if (result != 0) {
            report_error(error[0] ? std::wstring(error)
                                  : std::wstring(L"icon update failed"));
            return result;
        }
        return 0;
    }
    if (!raw.empty() && raw[0] == L"--set-require-admin") {
        if (raw.size() != 2) {
            report_error(L"usage: packgo_pack.exe --set-require-admin <exe>");
            return 2;
        }
        std::wstring message;
        if (!set_require_admin(raw[1], message)) {
            report_error(message);
            return 1;
        }
        return 0;
    }
    if (!raw.empty() && raw[0] == L"--set-single-instance") {
        if (raw.size() != 2) {
            report_error(L"usage: packgo_pack.exe --set-single-instance <exe>");
            return 2;
        }
        std::wstring message;
        if (!set_single_instance(raw[1], message)) {
            report_error(message);
            return 1;
        }
        return 0;
    }
    if (!raw.empty() && raw[0] == L"--set-anti-vm") {
        if (raw.size() != 2) {
            report_error(L"usage: packgo_pack.exe --set-anti-vm <exe>");
            return 2;
        }
        std::wstring message;
        if (!set_anti_vm(raw[1], message)) {
            report_error(message);
            return 1;
        }
        return 0;
    }
    if (!raw.empty() && raw[0] == L"--set-encrypted") {
        if (raw.size() != 2) {
            report_error(L"usage: packgo_pack.exe --set-encrypted <exe>");
            return 2;
        }
        std::wstring message;
        if (!set_encrypted(raw[1], message)) {
            report_error(message);
            return 1;
        }
        return 0;
    }
    if (!raw.empty() && raw[0] == L"--set-version-info") {
        if (raw.size() != 3) {
            report_error(L"usage: packgo_pack.exe --set-version-info <exe> <language>");
            return 2;
        }
        unsigned int language = 0;
        bool valid_language = !raw[2].empty();
        for (wchar_t c : raw[2]) {
            if (c < L'0' || c > L'9') {
                valid_language = false;
                break;
            }
            language = language * 10 + static_cast<unsigned int>(c - L'0');
            if (language > 0xFFFF) {
                valid_language = false;
                break;
            }
        }
        if (!valid_language) {
            report_error(L"invalid version info language");
            return 2;
        }
        std::vector<unsigned char> data;
        std::wstring message;
        if (!read_version_blob(data, message) ||
            !set_version_info(raw[1], static_cast<WORD>(language), data, message)) {
            report_error(message);
            return 1;
        }
        return 0;
    }

    std::wstring forced;
    std::wstring script;
    std::vector<std::wstring> forward;
    bool verbose = false;
    bool skip_as_script = false;

    for (size_t i = 0; i < raw.size(); ++i) {
        const std::wstring &arg = raw[i];
        if (skip_as_script) {
            forward.push_back(arg);
            skip_as_script = false;
            continue;
        }
        if (arg == L"--help" || arg == L"-h" || arg == L"/?") {
            print_usage();
            return 0;
        }
        if (arg == L"--version") {
            printf("packgo %s\n", PACKGO_PACK_VERSION);
            return 0;
        }
        if (arg == L"--packgo-launcher" ||
            arg.compare(0, 18, L"--packgo-launcher=") == 0 ||
            arg == L"--packgo-helper" ||
            arg.compare(0, 16, L"--packgo-helper=") == 0) {
            if ((arg == L"--packgo-launcher" || arg == L"--packgo-helper") &&
                i + 1 < raw.size()) {
                ++i;
            }
            continue;
        }
        if (arg == L"--python") {
            if (i + 1 < raw.size()) forced = raw[++i];
            continue;
        }
        if (arg.compare(0, 9, L"--python=") == 0) {
            forced = arg.substr(9);
            continue;
        }
        if (arg == L"-v" || arg == L"--verbose") {
            verbose = true;
            continue;
        }
        if (arg == L"--out" || arg == L"--name" ||
            arg == L"--assets" || arg == L"--icon" ||
            arg == L"--version-info" || arg == L"--include-module") {
            forward.push_back(arg);
            skip_as_script = true;
            continue;
        }
        forward.push_back(arg);
        if (script.empty() && !arg.empty() && arg[0] != L'-') script = arg;
    }

    if (script.empty()) {
        print_usage();
        return 2;
    }
    if (!file_exists(script)) {
        report_error(L"script not found: " + script);
        return 2;
    }

    std::wstring launcher = launcher_path();
    if (launcher.empty()) {
        report_error(L"PackGo.exe not found next to packgo_pack.exe");
        return 2;
    }

    std::wstring python = choose_python(forced, verbose);
    if (python.empty()) return 2;

    std::vector<std::wstring> core_args;
    core_args.reserve(forward.size() + 4);
    core_args.push_back(L"--packgo-launcher");
    core_args.push_back(launcher);
    core_args.push_back(L"--packgo-helper");
    core_args.push_back(exe_path());
    core_args.insert(core_args.end(), forward.begin(), forward.end());
    return run_core(python, core_args);
}
