// PackGo.cpp - Python 独立部署启动器。
// 检查部署目录、修正 Scripts 入口、按标记检查单实例、加载 python3.dll，以隔离模式运行内嵌 bootstrap 并拉起 core\main.py。

#ifdef _MSC_VER
#define _CRT_SECURE_NO_WARNINGS 1
#endif

#include <windows.h>
#include <bcrypt.h>
#include <shellapi.h>
#include <tlhelp32.h>
#include <cwchar>
#include <stdio.h>
#include <string>
#include <vector>
#include <cstring>
#include <cwctype>
#include <cstdint>

#include "PackGo.h"
#include "PackGoConfig.h"
#include "anti_debug.h"
#include "guard_code.h"


namespace packgo
{

std::wstring ModulePath()
{
    std::vector<wchar_t> buffer(MAX_PATH);
    for (;;)
    {
        DWORD size = ::GetModuleFileNameW(NULL, buffer.data(), (DWORD)buffer.size());
        if (size == 0)
        {
            return std::wstring();
        }
        if (size < (DWORD)buffer.size())
        {
            return std::wstring(buffer.data(), size);
        }
        buffer.resize(buffer.size() * 2);
    }
}

std::wstring DirName(const std::wstring &path)
{
    std::wstring::size_type pos = path.find_last_of(L"\\/");
    if (pos == std::wstring::npos)
    {
        return std::wstring();
    }
    if (pos == 0)
    {
        return path.substr(0, 1);
    }
    if (pos == 2 && path.size() > 2 && path[1] == L':')
    {
        return path.substr(0, 3);
    }
    return path.substr(0, pos);
}

std::wstring Join(const std::wstring &dir, const std::wstring &name)
{
    if (dir.empty())
    {
        return name;
    }
    if (name.empty())
    {
        return dir;
    }
    wchar_t tail = dir[dir.size() - 1];
    wchar_t head = name[0];
    if (tail == L'\\' || tail == L'/')
    {
        if (head == L'\\' || head == L'/')
        {
            return dir + name.substr(1);
        }
        return dir + name;
    }
    if (head == L'\\' || head == L'/')
    {
        return dir + name;
    }
    return dir + L"\\" + name;
}

std::wstring FullPath(const std::wstring &path)
{
    if (path.empty())
    {
        return path;
    }
    DWORD need = ::GetFullPathNameW(path.c_str(), 0, NULL, NULL);
    if (need == 0)
    {
        return path;
    }
    std::wstring buffer(need, L'\0');
    DWORD copied = ::GetFullPathNameW(path.c_str(), need, &buffer[0], NULL);
    if (copied == 0)
    {
        return path;
    }
    buffer.resize(copied);
    return buffer;
}

bool FileExists(const std::wstring &path)
{
    DWORD attr = ::GetFileAttributesW(path.c_str());
    return attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY) == 0;
}

bool DirExists(const std::wstring &path)
{
    DWORD attr = ::GetFileAttributesW(path.c_str());
    return attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY) != 0;
}

std::wstring Utf8ToWide(const char *text)
{
    if (text == NULL || *text == 0)
    {
        return std::wstring();
    }
    int length = (int)strlen(text);
    int require = ::MultiByteToWideChar(CP_UTF8, 0, text, length, NULL, 0);
    if (require <= 0)
    {
        return std::wstring();
    }
    std::wstring wide((size_t)require, L'\0');
    ::MultiByteToWideChar(CP_UTF8, 0, text, length, &wide[0], require);
    return wide;
}

void SetEnv(const wchar_t *name, const std::wstring &value)
{
    ::SetEnvironmentVariableW(name, value.c_str());
}


std::wstring ModuleDir()
{
    return DirName(ModulePath());
}

bool RequireAdmin()
{
    return ::FindResourceW(NULL, L"REQUIRE_ADMIN", L"PACKGO") != NULL;
}

bool SingleInstance()
{
    return ::FindResourceW(NULL, L"SINGLE_INSTANCE", L"PACKGO") != NULL;
}

bool AntiVm()
{
    return ::FindResourceW(NULL, L"ANTI_VM", L"PACKGO") != NULL;
}

bool Encrypted()
{
    return ::FindResourceW(NULL, L"ENCRYPTED", L"PACKGO") != NULL;
}

std::wstring InstanceMutexName()
{
    std::wstring path = ModulePath();
    for (size_t i = 0; i < path.size(); ++i)
    {
        path[i] = (wchar_t)::towlower(path[i]);
    }
    unsigned long long hash = 14695981039346656037ULL;
    for (size_t i = 0; i < path.size(); ++i)
    {
        hash ^= (unsigned long long)(unsigned short)path[i];
        hash *= 1099511628211ULL;
    }
    const wchar_t digits[] = L"0123456789ABCDEF";
    std::wstring name = L"Local\\PackGo.SingleInstance.";
    for (int shift = 60; shift >= 0; shift -= 4)
    {
        name.push_back(digits[(hash >> shift) & 0xF]);
    }
    return name;
}

// Match only the two Windows forms emitted by multiprocessing.spawn. The
// bootstrap executes the -c argument, so a marker or prefix alone is not enough.
bool SpawnArguments(int argc, LPWSTR *argv, DWORD &pid, ULONG_PTR &pipe)
{
    const wchar_t *marker = L"--multiprocessing-fork";
    std::wstring args;
    if (argc == 4 && wcscmp(argv[1], marker) == 0)
    {
        args = std::wstring(argv[2]) + L", " + argv[3];
    }
    else
    {
        if (argc < 4 || wcscmp(argv[argc - 1], marker) || wcscmp(argv[argc - 3], L"-c"))
            return false;
        for (int i = 1; i < argc - 3; ++i)
        {
            const std::wstring flag = argv[i];
            if (flag == L"-X")
            {
                if (++i >= argc - 3 || !*argv[i] || *argv[i] == L'-')
                    return false;
            }
            else if (flag.compare(0, 2, L"-W") != 0 &&
                     (flag.size() < 2 || flag[0] != L'-' ||
                      flag.find_first_not_of(L"OdBSvbqIEsP", 1) != std::wstring::npos))
                return false;
        }
        const std::wstring code = argv[argc - 2];
        const std::wstring prefix = L"from multiprocessing.spawn import spawn_main; spawn_main(";
        if (code.compare(0, prefix.size(), prefix) != 0 || code.back() != L')')
            return false;
        args = code.substr(prefix.size(), code.size() - prefix.size() - 1);
    }
    // Reconstruct the canonical decimal representation to reject overflow,
    // signs, duplicate fields, trailing statements and malformed frozen tokens.
    const std::wstring first = L"parent_pid=", second = L", pipe_handle=";
    const auto split = args.find(second);
    if (args.compare(0, first.size(), first) || split == std::wstring::npos)
        return false;
    pid = static_cast<DWORD>(std::wcstoull(args.c_str() + first.size(), nullptr, 10));
    pipe = static_cast<ULONG_PTR>(std::wcstoull(args.c_str() + split + second.size(), nullptr, 10));
    return pid && pipe && args == first + std::to_wstring(pid) + second + std::to_wstring(pipe);
}

bool IsSpawnChild()
{
    int argc = 0;
    LPWSTR *argv = ::CommandLineToArgvW(::GetCommandLineW(), &argc);
    if (!argv)
        return false;
    DWORD pid = 0;
    ULONG_PTR pipe = 0;
    const bool parsed = SpawnArguments(argc, argv, pid, pipe);
    ::LocalFree(argv);
    if (!parsed)
        return false;

    // Check the inherited value before Init overwrites PACKGO. A normal
    // subprocess inherits this too, so also verify the real parent and pipe.
    const std::wstring exe = ModulePath();
    std::vector<wchar_t> path(exe.size() + 1);
    if (exe.empty() || ::GetEnvironmentVariableW(L"PACKGO", path.data(), (DWORD)path.size()) != exe.size() ||
        _wcsicmp(path.data(), exe.c_str()) != 0)
        return false;
    HANDLE snapshot = ::CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snapshot == INVALID_HANDLE_VALUE)
        return false;
    PROCESSENTRY32W entry{};
    entry.dwSize = sizeof(entry);
    BOOL found = ::Process32FirstW(snapshot, &entry);
    while (found && entry.th32ProcessID != ::GetCurrentProcessId())
        found = ::Process32NextW(snapshot, &entry);
    ::CloseHandle(snapshot);
    if (!found || entry.th32ParentProcessID != pid)
        return false;

    HANDLE parent = ::OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_DUP_HANDLE, FALSE, pid);
    if (!parent)
        return false;
    DWORD size = (DWORD)path.size();
    HANDLE reader = nullptr;
    const bool ok = ::QueryFullProcessImageNameW(parent, 0, path.data(), &size) &&
                    _wcsicmp(path.data(), exe.c_str()) == 0 &&
                    ::DuplicateHandle(parent, reinterpret_cast<HANDLE>(pipe), ::GetCurrentProcess(),
                                      &reader, 0, FALSE, DUPLICATE_SAME_ACCESS);
    ::CloseHandle(parent);
    if (!ok)
        return false;
    // Do not consume preparation data or close multiprocessing's original handle.
    DWORD available = 0;
    const bool readable = ::GetFileType(reader) == FILE_TYPE_PIPE &&
                          ::PeekNamedPipe(reader, nullptr, 0, nullptr, &available, nullptr);
    ::CloseHandle(reader);
    return readable;
}

bool AcquireSingleInstance()
{
    if (!SingleInstance())
    {
        return true;
    }
    static HANDLE instance_mutex = NULL;
    if (instance_mutex != NULL)
    {
        return true;
    }
    const std::wstring name = InstanceMutexName();
    instance_mutex = ::CreateMutexW(NULL, FALSE, name.c_str());
    if (instance_mutex == NULL)
    {
        return false;
    }
    if (::GetLastError() == ERROR_ALREADY_EXISTS)
    {
        ::CloseHandle(instance_mutex);
        instance_mutex = NULL;
        return IsSpawnChild();
    }
    return true;
}

bool IsElevated()
{
    HANDLE token = nullptr;
    if (!::OpenProcessToken(::GetCurrentProcess(), TOKEN_QUERY, &token))
    {
        return false;
    }

    TOKEN_ELEVATION elevation{};
    DWORD size = static_cast<DWORD>(sizeof(elevation));
    const bool ok =
        ::GetTokenInformation(token, TokenElevation, &elevation, size, &size) != FALSE;
    ::CloseHandle(token);
    return ok && elevation.TokenIsElevated != 0;
}

std::wstring QuoteArg(const std::wstring &arg)
{
    if (!arg.empty() && arg.find_first_of(L" \t\n\v\"") == std::wstring::npos)
    {
        return arg;
    }
    std::wstring out(1, L'"');
    for (std::wstring::const_iterator it = arg.begin();; ++it)
    {
        size_t backslashes = 0;
        while (it != arg.end() && *it == L'\\')
        {
            ++it;
            ++backslashes;
        }
        if (it == arg.end())
        {
            out.append(backslashes * 2, L'\\');
            break;
        }
        if (*it == L'"')
        {
            out.append(backslashes * 2 + 1, L'\\');
            out.push_back(L'"');
        }
        else
        {
            out.append(backslashes, L'\\');
            out.push_back(*it);
        }
    }
    out.push_back(L'"');
    return out;
}

std::wstring CommandLineParams()
{
    int argc = 0;
    LPWSTR *argv = ::CommandLineToArgvW(::GetCommandLineW(), &argc);
    if (argv == NULL)
    {
        return std::wstring();
    }
    std::wstring params;
    for (int i = 1; i < argc; ++i)
    {
        if (!params.empty())
        {
            params += L' ';
        }
        params += QuoteArg(argv[i]);
    }
    ::LocalFree(argv);
    return params;
}

bool SpawnElevatedSelf(unsigned long *error)
{
    const HRESULT com =
        ::CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);

    const std::wstring exe = ModulePath();
    const std::wstring dir = ModuleDir();
    const std::wstring params = CommandLineParams();

    SHELLEXECUTEINFOW info{};
    info.cbSize = sizeof(info);
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_FLAG_NO_UI;
    info.lpVerb = L"runas";
    info.lpFile = exe.c_str();
    info.lpParameters = params.empty() ? nullptr : params.c_str();
    info.lpDirectory = dir.c_str();
    info.nShow = SW_SHOWNORMAL;

    const bool ok = ::ShellExecuteExW(&info) != FALSE;
    const DWORD code = ok ? ERROR_SUCCESS : ::GetLastError();
    if (ok && info.hProcess != nullptr)
    {
        ::CloseHandle(info.hProcess);
    }

    if (com == S_OK || com == S_FALSE)
    {
        ::CoUninitialize();
    }
    if (error != nullptr)
    {
        *error = code;
    }
    return ok;
}


int EnsureElevated()
{
    if (!RequireAdmin() || IsElevated())
    {
        return -1;
    }
    unsigned long error = 0;
    if (SpawnElevatedSelf(&error))
    {
        return 0;
    }
#if !defined(PACKGO_NO_MESSAGEBOX)
    std::wstring text = L"该程序需要管理员权限运行。\n\n"
                        L"无法以管理员身份重新启动自身（错误码 ";
    text += std::to_wstring(error);
    text += L"）。";
    ::MessageBoxW(NULL, text.c_str(), L"PackGo", MB_OK | MB_ICONERROR);
#endif
    return 1;
}


std::string WideToUtf8(const std::wstring &text)
{
    if (text.empty())
    {
        return std::string();
    }
    int require = ::WideCharToMultiByte(CP_UTF8, 0, text.c_str(),
                                        (int)text.size(), NULL, 0, NULL, NULL);
    if (require <= 0)
    {
        return std::string();
    }
    std::string out((size_t)require, '\0');
    ::WideCharToMultiByte(CP_UTF8, 0, text.c_str(), (int)text.size(),
                          &out[0], require, NULL, NULL);
    return out;
}

bool ReadFileBytes(const std::wstring &path, std::vector<unsigned char> &out)
{
    HANDLE handle = ::CreateFileW(path.c_str(), GENERIC_READ,
                                  FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                  NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (handle == INVALID_HANDLE_VALUE)
    {
        return false;
    }
    LARGE_INTEGER size;
    if (!::GetFileSizeEx(handle, &size) || size.QuadPart <= 0 ||
        size.QuadPart > (64LL << 20))
    {
        ::CloseHandle(handle);
        return false;
    }
    out.resize((size_t)size.QuadPart);
    size_t done = 0;
    bool ok = true;
    while (done < out.size())
    {
        DWORD got = 0;
        DWORD want = (DWORD)((out.size() - done > (1u << 20)) ? (1u << 20)
                                                             : (out.size() - done));
        if (!::ReadFile(handle, out.data() + done, want, &got, NULL) || got == 0)
        {
            ok = false;
            break;
        }
        done += got;
    }
    ::CloseHandle(handle);
    return ok;
}

bool WriteFileBytes(const std::wstring &path, const std::vector<unsigned char> &data)
{

    const std::wstring temp = path + L".packgo-tmp";
    HANDLE handle = ::CreateFileW(temp.c_str(), GENERIC_WRITE, 0, NULL,
                                  CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (handle == INVALID_HANDLE_VALUE)
    {
        return false;
    }
    size_t done = 0;
    bool ok = true;
    while (done < data.size())
    {
        DWORD put = 0;
        DWORD want = (DWORD)((data.size() - done > (1u << 20)) ? (1u << 20)
                                                              : (data.size() - done));
        if (!::WriteFile(handle, data.data() + done, want, &put, NULL) || put == 0)
        {
            ok = false;
            break;
        }
        done += put;
    }
    ::CloseHandle(handle);
    if (!ok)
    {
        ::DeleteFileW(temp.c_str());
        return false;
    }
    if (!::MoveFileExW(temp.c_str(), path.c_str(),
                       MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH))
    {
        ::DeleteFileW(temp.c_str());
        return false;
    }
    return true;
}


bool FindLauncherLayout(const std::vector<unsigned char> &data, std::string &shebang,
                        size_t &shebang_start, size_t &zip_start)
{
    const size_t window = 22 + 65535;
    size_t lower = (data.size() > window) ? data.size() - window : 0;
    size_t cursor = data.size();
    while (cursor > lower)
    {
        --cursor;
        size_t p = cursor;
        if (p + 22 > data.size())
        {
            continue;
        }
        if (!(data[p] == 0x50 && data[p + 1] == 0x4B &&
              data[p + 2] == 0x05 && data[p + 3] == 0x06))
        {
            continue;
        }
        unsigned int cd_size = 0;
        unsigned int cd_offset = 0;
        std::memcpy(&cd_size, &data[p + 12], 4);
        std::memcpy(&cd_offset, &data[p + 16], 4);
        size_t relative = (size_t)cd_size + (size_t)cd_offset;
        if (p < relative)
        {
            continue;
        }
        size_t z = p - relative;
        if (z + 4 > data.size())
        {
            continue;
        }
        if (!(data[z] == 0x50 && data[z + 1] == 0x4B &&
              data[z + 2] == 0x03 && data[z + 3] == 0x04))
        {
            continue;
        }
        if (z == 0 || data[z - 1] != '\n')
        {
            continue;
        }
        size_t line_end = z - 1;


        size_t lower_bound = (line_end > 2048) ? line_end - 2048 : 0;
        size_t line_start = 0;
        bool found = false;
        for (size_t k = line_end; k > lower_bound; --k)
        {
            size_t idx = k - 1;
            if (data[idx] == '#' && idx + 1 < line_end && data[idx + 1] == '!')
            {
                line_start = idx;
                found = true;
                break;
            }
        }
        if (!found)
        {
            continue;
        }
        bool clean = true;
        for (size_t k = line_start; k < line_end; ++k)
        {
            unsigned char c = data[k];
            if (c < 0x20 || c == 0x7F)
            {
                clean = false;
                break;
            }
        }
        if (!clean || (line_end - line_start) > 512)
        {
            continue;
        }
        shebang.assign(reinterpret_cast<const char *>(&data[line_start]),
                       line_end - line_start);
        shebang_start = line_start;
        zip_start = z;
        return true;
    }
    return false;
}


int PatchLauncherFile(const std::wstring &path, const std::string &desired)
{
    std::vector<unsigned char> data;
    if (!ReadFileBytes(path, data))
    {
        return 0;
    }
    std::string shebang;
    size_t start = 0;
    size_t zip_start = 0;
    if (!FindLauncherLayout(data, shebang, start, zip_start))
    {
        return 0;
    }
    if (shebang == desired)
    {
        return 0;
    }
    std::vector<unsigned char> out;
    out.reserve(start + desired.size() + 1 + (data.size() - zip_start));
    out.insert(out.end(), data.begin(), data.begin() + start);
    out.insert(out.end(), desired.begin(), desired.end());
    out.push_back('\n');
    out.insert(out.end(), data.begin() + zip_start, data.end());
    return WriteFileBytes(path, out) ? 1 : -1;
}


int PatchPyFile(const std::wstring &path, const std::string &desired)
{
    std::vector<unsigned char> data;
    if (!ReadFileBytes(path, data) || data.size() < 3)
    {
        return 0;
    }
    size_t start = 0;
    if (data[0] == 0xEF && data[1] == 0xBB && data[2] == 0xBF)
    {
        start = 3;
    }
    if (start + 2 > data.size() || data[start] != '#' || data[start + 1] != '!')
    {
        return 0;
    }
    size_t nl = start;
    while (nl < data.size() && data[nl] != '\n')
    {
        ++nl;
    }
    std::string first(reinterpret_cast<const char *>(&data[start]), nl - start);
    bool had_cr = !first.empty() && first[first.size() - 1] == '\r';
    if (had_cr)
    {
        first.resize(first.size() - 1);
    }
    if (first == desired)
    {
        return 0;
    }
    std::vector<unsigned char> out;
    out.insert(out.end(), data.begin(), data.begin() + start);
    out.insert(out.end(), desired.begin(), desired.end());
    if (had_cr)
    {
        out.push_back('\r');
    }
    out.push_back('\n');
    size_t rest = (nl < data.size()) ? nl + 1 : nl;
    out.insert(out.end(), data.begin() + rest, data.end());
    return WriteFileBytes(path, out) ? 1 : -1;
}


int EnsureRuntimePth(const std::wstring &runtime)
{
    WIN32_FIND_DATAW info;
    std::wstring pattern = Join(runtime, L"python*._pth");
    HANDLE find = ::FindFirstFileW(pattern.c_str(), &info);
    if (find == INVALID_HANDLE_VALUE)
    {
        return 2;
    }
    std::wstring file = Join(runtime, info.cFileName);
    ::FindClose(find);

    std::vector<std::string> lines;
    WIN32_FIND_DATAW archive;
    std::wstring zip_pattern = Join(runtime, L"python*.zip");
    HANDLE zip_find = ::FindFirstFileW(zip_pattern.c_str(), &archive);
    std::string first_line = "Lib";
    if (zip_find != INVALID_HANDLE_VALUE)
    {
        first_line = packgo::WideToUtf8(archive.cFileName);
        ::FindClose(zip_find);
    }
    lines.push_back(first_line);
    lines.push_back("DLLs");
    lines.push_back("..");
    lines.push_back("..\\site-packages");
    lines.push_back("..\\Scripts");

    std::string text;
    for (size_t i = 0; i < lines.size(); ++i)
    {
        text += lines[i];
        text += "\r\n";
    }
    std::vector<unsigned char> raw;
    bool same = ReadFileBytes(file, raw);
    if (same)
    {
        same = raw.size() == text.size();
        for (size_t i = 0; same && i < raw.size(); ++i)
        {
            same = raw[i] == (unsigned char)text[i];
        }
    }
    if (same)
    {
        return 0;
    }
    std::vector<unsigned char> out(text.begin(), text.end());
    if (!WriteFileBytes(file, out))
    {
        return -1;
    }
    return 1;
}


void ReportRuntimePthError(const std::wstring &runtime, int result)
{
    std::wstring path = Join(runtime, L"python*._pth");
    WIN32_FIND_DATAW info;
    HANDLE find = ::FindFirstFileW(path.c_str(), &info);
    if (find != INVALID_HANDLE_VALUE)
    {
        path = Join(runtime, info.cFileName);
        ::FindClose(find);
    }
    std::wstring message;
    if (result == 2)
    {
        message = L"PackGo 启动失败：运行环境缺少运行时配置文件：\n" + path +
                  L"\n\n请重新打包程序，或确认 core\\.runtime 目录完整。";
    }
    else
    {
        message = L"PackGo 启动失败：无法更新运行时配置文件：\n" + path +
                  L"\n\n请检查 core\\.runtime 目录的写入权限；"
                  L"若程序位于只读目录，请复制到可写目录后重试。";
    }
    HANDLE err = ::GetStdHandle(STD_ERROR_HANDLE);
    bool printed = false;
    if (err != NULL && err != INVALID_HANDLE_VALUE)
    {
        std::string text = WideToUtf8(message);
        text += "\n";
        DWORD written = 0;
        printed = ::WriteFile(err, text.data(), (DWORD)text.size(), &written, NULL) != FALSE &&
                  written > 0;
    }
#if !defined(PACKGO_NO_MESSAGEBOX)
    if (!printed)
    {
        ::MessageBoxW(NULL, message.c_str(), L"PackGo - startup failed",
                      MB_OK | MB_ICONERROR);
    }
#endif
}


void PrepareScripts(const std::wstring &data, const std::wstring &runtime,
                    const std::wstring &scripts)
{
#if PACKGO_PATCH_SCRIPTS
    if (!DirExists(scripts))
    {
        return;
    }
    std::wstring python_exe = Join(runtime, PACKGO_RUNTIME_EXE_NAME);
    if (!FileExists(python_exe))
    {
        return;
    }
    std::string desired = std::string("#!\"") + WideToUtf8(python_exe) + "\"";

    WIN32_FIND_DATAW info;
    HANDLE find = ::FindFirstFileW(Join(scripts, L"*").c_str(), &info);
    if (find != INVALID_HANDLE_VALUE)
    {
        do
        {
            if (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)
            {
                continue;
            }
            std::wstring name = info.cFileName;
            std::wstring::size_type dot = name.find_last_of(L'.');
            if (dot == std::wstring::npos)
            {
                continue;
            }
            std::wstring ext = name.substr(dot);
            for (size_t i = 0; i < ext.size(); ++i)
            {
                ext[i] = (wchar_t)::towlower(ext[i]);
            }
            if (ext == L".exe")
            {
                PatchLauncherFile(Join(scripts, name), desired);
            }
            else if (ext == L".py")
            {
                PatchPyFile(Join(scripts, name), desired);
            }
        } while (::FindNextFileW(find, &info));
        ::FindClose(find);
    }
#endif
}


const unsigned char kOnefileFooterMagic[8] = { 'P', 'G', 'O', 'N', 'E', '0', '0', '1' };
const unsigned int kOnefileVersion = 1;
const unsigned int kOnefileAlgorithmRaw = 0;
const unsigned int kOnefileAlgorithmXpressHuff = 4;
const size_t kOnefileFooterSize = 48;
const size_t kOnefileEntryHeaderSize = 24;
const wchar_t kOnefileDirEnv[] = L"PACKGO_ONEFILE_DIR";
const wchar_t kOnefileParentEnv[] = L"PACKGO_ONEFILE_PARENT_PID";
const wchar_t kOnefileCleanupEnv[] = L"PACKGO_ONEFILE_CLEANUP";

struct OnefileInfo
{
    unsigned int algorithm;
    unsigned long long archive_offset;
    unsigned long long archive_size;
    unsigned long long total_size;
    unsigned int entry_count;
};

unsigned int ReadU32(const unsigned char *data)
{
    return (unsigned int)data[0] | ((unsigned int)data[1] << 8) |
           ((unsigned int)data[2] << 16) | ((unsigned int)data[3] << 24);
}

unsigned long long ReadU64(const unsigned char *data)
{
    unsigned long long value = 0;
    for (int i = 7; i >= 0; --i)
    {
        value = (value << 8) | (unsigned long long)data[i];
    }
    return value;
}

std::wstring GetEnvValue(const wchar_t *name)
{
    DWORD need = ::GetEnvironmentVariableW(name, NULL, 0);
    if (need == 0)
    {
        return std::wstring();
    }
    std::wstring value(need, L'\0');
    DWORD got = ::GetEnvironmentVariableW(name, &value[0], need);
    if (got == 0 || got >= need)
    {
        return std::wstring();
    }
    value.resize(got);
    return value;
}

bool ParseDecimalPid(const std::wstring &text, DWORD &pid)
{
    if (text.empty() || text.size() > 10)
    {
        return false;
    }
    unsigned long long value = 0;
    for (size_t i = 0; i < text.size(); ++i)
    {
        wchar_t ch = text[i];
        if (ch < L'0' || ch > L'9')
        {
            return false;
        }
        value = value * 10 + (unsigned long long)(ch - L'0');
        if (value == 0 || value > 0xFFFFFFFFULL)
        {
            return false;
        }
    }
    pid = (DWORD)value;
    return true;
}

DWORD CurrentParentProcessId()
{
    HANDLE snapshot = ::CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snapshot == INVALID_HANDLE_VALUE)
    {
        return 0;
    }
    PROCESSENTRY32W entry{};
    entry.dwSize = sizeof(entry);
    const DWORD self = ::GetCurrentProcessId();
    DWORD parent = 0;
    BOOL ok = ::Process32FirstW(snapshot, &entry);
    while (ok)
    {
        if (entry.th32ProcessID == self)
        {
            parent = entry.th32ParentProcessID;
            break;
        }
        ok = ::Process32NextW(snapshot, &entry);
    }
    ::CloseHandle(snapshot);
    return parent;
}

bool ReadExact(HANDLE handle, void *data, size_t size)
{
    unsigned char *cursor = (unsigned char *)data;
    size_t done = 0;
    while (done < size)
    {
        DWORD got = 0;
        DWORD want = (DWORD)((size - done > (1u << 20)) ? (1u << 20) : (size - done));
        if (!::ReadFile(handle, cursor + done, want, &got, NULL) || got == 0)
        {
            return false;
        }
        done += got;
    }
    return true;
}

bool WriteExact(HANDLE handle, const unsigned char *data, size_t size)
{
    size_t done = 0;
    while (done < size)
    {
        DWORD put = 0;
        DWORD want = (DWORD)((size - done > (1u << 20)) ? (1u << 20) : (size - done));
        if (!::WriteFile(handle, data + done, want, &put, NULL) || put == 0)
        {
            return false;
        }
        done += put;
    }
    return true;
}

bool ReadOnefileInfo(const std::wstring &exe, OnefileInfo &info)
{
    if (exe.empty())
    {
        return false;
    }
    HANDLE handle = ::CreateFileW(exe.c_str(), GENERIC_READ,
                                  FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                  NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (handle == INVALID_HANDLE_VALUE)
    {
        return false;
    }
    LARGE_INTEGER size{};
    bool ok = ::GetFileSizeEx(handle, &size) != FALSE &&
              size.QuadPart >= (LONGLONG)kOnefileFooterSize;
    unsigned char raw[kOnefileFooterSize];
    if (ok)
    {
        LARGE_INTEGER offset{};
        offset.QuadPart = size.QuadPart - (LONGLONG)kOnefileFooterSize;
        ok = ::SetFilePointerEx(handle, offset, NULL, FILE_BEGIN) != FALSE &&
             ReadExact(handle, raw, sizeof(raw));
    }
    ::CloseHandle(handle);
    if (!ok || std::memcmp(raw, kOnefileFooterMagic, sizeof(kOnefileFooterMagic)) != 0)
    {
        return false;
    }
    const unsigned int version = ReadU32(raw + 8);
    const unsigned int algorithm = ReadU32(raw + 12);
    const unsigned long long archive_offset = ReadU64(raw + 16);
    const unsigned long long archive_size = ReadU64(raw + 24);
    const unsigned long long total_size = ReadU64(raw + 32);
    const unsigned int entry_count = ReadU32(raw + 40);
    const unsigned int reserved = ReadU32(raw + 44);
    const unsigned long long footer_pos =
        (unsigned long long)size.QuadPart - (unsigned long long)kOnefileFooterSize;
    if (version != kOnefileVersion || reserved != 0 || entry_count == 0 ||
        (algorithm != kOnefileAlgorithmRaw && algorithm != kOnefileAlgorithmXpressHuff) ||
        archive_offset > footer_pos || archive_size > footer_pos - archive_offset ||
        archive_offset + archive_size != footer_pos || archive_size < kOnefileEntryHeaderSize)
    {
        return false;
    }
    info.algorithm = algorithm;
    info.archive_offset = archive_offset;
    info.archive_size = archive_size;
    info.total_size = total_size;
    info.entry_count = entry_count;
    return true;
}

bool EnsureDirectoryTree(const std::wstring &path)
{
    if (path.empty())
    {
        return false;
    }
    DWORD attr = ::GetFileAttributesW(path.c_str());
    if (attr != INVALID_FILE_ATTRIBUTES)
    {
        return (attr & FILE_ATTRIBUTE_DIRECTORY) != 0;
    }
    std::wstring parent = DirName(path);
    if (!parent.empty() && parent != path && !EnsureDirectoryTree(parent))
    {
        return false;
    }
    if (::CreateDirectoryW(path.c_str(), NULL))
    {
        return true;
    }
    return ::GetLastError() == ERROR_ALREADY_EXISTS && DirExists(path);
}

bool RemoveTree(const std::wstring &path)
{
    DWORD attr = ::GetFileAttributesW(path.c_str());
    if (attr == INVALID_FILE_ATTRIBUTES)
    {
        DWORD err = ::GetLastError();
        return err == ERROR_FILE_NOT_FOUND || err == ERROR_PATH_NOT_FOUND;
    }
    bool ok = true;
    if (attr & FILE_ATTRIBUTE_DIRECTORY)
    {
        WIN32_FIND_DATAW info;
        HANDLE find = ::FindFirstFileW(Join(path, L"*").c_str(), &info);
        if (find != INVALID_HANDLE_VALUE)
        {
            do
            {
                if (wcscmp(info.cFileName, L".") == 0 || wcscmp(info.cFileName, L"..") == 0)
                {
                    continue;
                }
                if (!RemoveTree(Join(path, info.cFileName)))
                {
                    ok = false;
                }
            } while (::FindNextFileW(find, &info));
            ::FindClose(find);
        }
        else
        {
            ok = false;
        }
        if (ok)
        {
            ::SetFileAttributesW(path.c_str(), FILE_ATTRIBUTE_NORMAL);
            if (!::RemoveDirectoryW(path.c_str()))
            {
                ok = false;
            }
        }
        return ok;
    }
    ::SetFileAttributesW(path.c_str(), FILE_ATTRIBUTE_NORMAL);
    return ::DeleteFileW(path.c_str()) != FALSE;
}

bool RemoveTreeRetry(const std::wstring &path)
{
    for (int attempt = 0; attempt < 20; ++attempt)
    {
        if (RemoveTree(path))
        {
            return true;
        }
        ::Sleep(attempt < 5 ? 50 : 200);
    }
    return RemoveTree(path);
}

bool SpawnCleanupHelper(const std::wstring &exe, const std::wstring &root)
{
    if (!::SetEnvironmentVariableW(kOnefileCleanupEnv, root.c_str()))
    {
        return false;
    }
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi{};
    std::wstring command = QuoteArg(exe);
    std::vector<wchar_t> buffer(command.begin(), command.end());
    buffer.push_back(L'\0');
    const BOOL ok = ::CreateProcessW(exe.c_str(), buffer.data(), NULL, NULL, FALSE,
                                     CREATE_NO_WINDOW, NULL, NULL, &si, &pi);
    ::SetEnvironmentVariableW(kOnefileCleanupEnv, NULL);
    if (!ok)
    {
        return false;
    }
    ::CloseHandle(pi.hThread);
    ::CloseHandle(pi.hProcess);
    return true;
}

int RunOnefileCleanupHelper()
{
    const std::wstring dir = GetEnvValue(kOnefileCleanupEnv);
    if (dir.empty())
    {
        return -1;
    }
    const std::wstring full = FullPath(dir);
    const std::wstring::size_type slash = full.find_last_of(L"\\/");
    if (slash == std::wstring::npos ||
        full.compare(slash + 1, 7, L"PackGo-") != 0)
    {
        return 0;
    }
    const ULONGLONG start = ::GetTickCount64();
    int attempt = 0;
    for (;;)
    {
        if (RemoveTree(full))
        {
            return 0;
        }
        if (::GetTickCount64() - start >= 60000)
        {
            return 1;
        }
        ::Sleep(attempt < 5 ? 100 : 500);
        ++attempt;
    }
}

bool CreateOnefileTempDir(std::wstring &root)
{
    wchar_t temp[MAX_PATH * 4 + 2];
    DWORD length = ::GetTempPathW((DWORD)(sizeof(temp) / sizeof(temp[0])), temp);
    if (length == 0 || length >= sizeof(temp) / sizeof(temp[0]))
    {
        return false;
    }
    std::wstring base(temp, length);
    if (!EnsureDirectoryTree(base))
    {
        return false;
    }
    LARGE_INTEGER qpc{};
    ::QueryPerformanceCounter(&qpc);
    const unsigned long long stamp = ::GetTickCount64();
    for (int attempt = 0; attempt < 32; ++attempt)
    {
        std::wstring name = L"PackGo-" + std::to_wstring(::GetCurrentProcessId()) +
                            L"-" + std::to_wstring(stamp) +
                            L"-" + std::to_wstring((unsigned long long)qpc.QuadPart) +
                            L"-" + std::to_wstring(attempt);
        std::wstring candidate = Join(base, name);
        if (::CreateDirectoryW(candidate.c_str(), NULL))
        {
            root = candidate;
            return true;
        }
        if (::GetLastError() != ERROR_ALREADY_EXISTS)
        {
            return false;
        }
    }
    return false;
}

struct OnefileDecompressor
{
    typedef BOOL (WINAPI *CreateFn)(DWORD, void *, HANDLE *);
    typedef BOOL (WINAPI *DecompressFn)(HANDLE, LPCVOID, SIZE_T, LPVOID, SIZE_T, SIZE_T *);
    typedef BOOL (WINAPI *CloseFn)(HANDLE);

    HMODULE module = NULL;
    HANDLE handle = NULL;
    DecompressFn fn_decompress = NULL;
    CloseFn fn_close = NULL;

    ~OnefileDecompressor()
    {
        Close();
    }

    bool Open(DWORD algorithm, std::wstring &error)
    {
        module = ::LoadLibraryW(L"cabinet.dll");
        if (module == NULL)
        {
            error = L"无法加载 Windows 解压组件";
            return false;
        }
        CreateFn fn_create = (CreateFn)::GetProcAddress(module, "CreateDecompressor");
        fn_decompress = (DecompressFn)::GetProcAddress(module, "Decompress");
        fn_close = (CloseFn)::GetProcAddress(module, "CloseDecompressor");
        if (fn_create == NULL || fn_decompress == NULL || fn_close == NULL)
        {
            error = L"Windows 解压组件接口不完整";
            return false;
        }
        if (!fn_create(algorithm, NULL, &handle))
        {
            error = L"无法初始化解压器（错误码 " + std::to_wstring(::GetLastError()) + L"）";
            return false;
        }
        return true;
    }

    void Close()
    {
        if (handle != NULL && fn_close != NULL)
        {
            fn_close(handle);
        }
        handle = NULL;
        if (module != NULL)
        {
            ::FreeLibrary(module);
        }
        module = NULL;
        fn_decompress = NULL;
        fn_close = NULL;
    }

    bool Decompress(const unsigned char *src, size_t src_size,
                    unsigned char *dst, size_t dst_size, size_t &written)
    {
        SIZE_T got = 0;
        if (!fn_decompress(handle, src, src_size, dst, dst_size, &got))
        {
            return false;
        }
        written = (size_t)got;
        return true;
    }
};

bool DecodeOnefilePath(const std::vector<unsigned char> &bytes, std::wstring &out)
{
    if (bytes.empty() || bytes.size() > 32767)
    {
        return false;
    }
    for (size_t i = 0; i < bytes.size(); ++i)
    {
        if (bytes[i] == 0)
        {
            return false;
        }
    }
    int require = ::MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS,
                                        reinterpret_cast<const char *>(bytes.data()),
                                        (int)bytes.size(), NULL, 0);
    if (require <= 0)
    {
        return false;
    }
    std::wstring wide((size_t)require, L'\0');
    ::MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS,
                          reinterpret_cast<const char *>(bytes.data()),
                          (int)bytes.size(), &wide[0], require);
    std::wstring normalized;
    std::wstring part;
    for (size_t i = 0; i <= wide.size(); ++i)
    {
        const wchar_t ch = (i < wide.size()) ? wide[i] : L'\\';
        if (ch == L'\\' || ch == L'/')
        {
            if (part.empty() || part == L"." || part == L".." ||
                part.find(L':') != std::wstring::npos)
            {
                return false;
            }
            if (!normalized.empty())
            {
                normalized.push_back(L'\\');
            }
            normalized += part;
            part.clear();
            continue;
        }
        if (ch < 0x20)
        {
            return false;
        }
        part.push_back(ch);
    }
    if (normalized.empty())
    {
        return false;
    }
    out = normalized;
    return true;
}

bool ExtractOnefileBundle(const std::wstring &exe, const OnefileInfo &info,
                          const std::wstring &root, std::wstring &error)
{
    HANDLE handle = ::CreateFileW(exe.c_str(), GENERIC_READ,
                                  FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                  NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (handle == INVALID_HANDLE_VALUE)
    {
        error = L"无法打开可执行文件";
        return false;
    }
    LARGE_INTEGER offset{};
    offset.QuadPart = (LONGLONG)info.archive_offset;
    if (!::SetFilePointerEx(handle, offset, NULL, FILE_BEGIN))
    {
        ::CloseHandle(handle);
        error = L"无法定位归档数据";
        return false;
    }
    OnefileDecompressor codec;
    if (info.algorithm == kOnefileAlgorithmXpressHuff &&
        !codec.Open(info.algorithm, error))
    {
        ::CloseHandle(handle);
        return false;
    }
    bool ok = true;
    unsigned long long remaining = info.archive_size;
    unsigned long long written_total = 0;
    for (unsigned int index = 0; ok && index < info.entry_count; ++index)
    {
        if (remaining < kOnefileEntryHeaderSize)
        {
            error = L"归档条目头不完整";
            ok = false;
            break;
        }
        unsigned char header[kOnefileEntryHeaderSize];
        if (!ReadExact(handle, header, sizeof(header)))
        {
            error = L"读取归档条目失败";
            ok = false;
            break;
        }
        remaining -= kOnefileEntryHeaderSize;
        const unsigned int path_length = ReadU32(header);
        const unsigned char type = header[4];
        const unsigned char flags = header[5];
        const unsigned int entry_reserved =
            (unsigned int)header[6] | ((unsigned int)header[7] << 8);
        const unsigned long long original_size = ReadU64(header + 8);
        const unsigned long long stored_size = ReadU64(header + 16);
        if (path_length == 0 || path_length > 32767 || type > 1 ||
            entry_reserved != 0 || (flags & 0xFE) != 0 ||
            (unsigned long long)path_length > remaining ||
            stored_size > remaining || original_size > 0x80000000ULL)
        {
            error = L"归档条目头无效";
            ok = false;
            break;
        }
        std::vector<unsigned char> path_bytes(path_length);
        if (!ReadExact(handle, path_bytes.data(), path_bytes.size()))
        {
            error = L"读取归档路径失败";
            ok = false;
            break;
        }
        remaining -= path_length;
        std::wstring relative;
        if (!DecodeOnefilePath(path_bytes, relative))
        {
            error = L"归档路径无效";
            ok = false;
            break;
        }
        if (type == 1)
        {
            if (original_size != 0 || stored_size != 0 || flags != 0 ||
                !EnsureDirectoryTree(Join(root, relative)))
            {
                error = L"无法创建归档目录";
                ok = false;
                break;
            }
            continue;
        }
        if (stored_size > remaining)
        {
            error = L"归档数据不完整";
            ok = false;
            break;
        }
        std::vector<unsigned char> stored_data((size_t)stored_size);
        if (stored_size > 0 && !ReadExact(handle, stored_data.data(), stored_data.size()))
        {
            error = L"读取归档文件失败";
            ok = false;
            break;
        }
        remaining -= stored_size;
        std::vector<unsigned char> raw;
        const unsigned char *data = NULL;
        size_t data_size = 0;
        if ((flags & 1) != 0)
        {
            if (info.algorithm != kOnefileAlgorithmXpressHuff || original_size > (1ULL << 32))
            {
                error = L"归档压缩格式无效";
                ok = false;
                break;
            }
            raw.resize((size_t)original_size);
            size_t got = 0;
            if (original_size > 0 &&
                !codec.Decompress(stored_data.empty() ? NULL : stored_data.data(),
                                  stored_data.size(), raw.data(), raw.size(), got))
            {
                error = L"解压归档文件失败";
                ok = false;
                break;
            }
            if (got != original_size)
            {
                error = L"解压归档文件大小不符";
                ok = false;
                break;
            }
            data = raw.empty() ? NULL : raw.data();
            data_size = raw.size();
        }
        else
        {
            if (stored_size != original_size)
            {
                error = L"未压缩归档文件大小不符";
                ok = false;
                break;
            }
            data = stored_data.empty() ? NULL : stored_data.data();
            data_size = stored_data.size();
        }
        std::wstring full = Join(root, relative);
        if (!EnsureDirectoryTree(DirName(full)))
        {
            error = L"无法创建文件目录";
            ok = false;
            break;
        }
        HANDLE output = ::CreateFileW(full.c_str(), GENERIC_WRITE, 0, NULL,
                                      CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
        if (output == INVALID_HANDLE_VALUE)
        {
            error = L"无法写入临时文件";
            ok = false;
            break;
        }
        bool written = WriteExact(output, data, data_size);
        if (!::CloseHandle(output))
        {
            written = false;
        }
        if (!written)
        {
            error = L"写入临时文件失败";
            ok = false;
            break;
        }
        written_total += original_size;
    }
    if (ok && remaining != 0)
    {
        error = L"归档末尾存在多余数据";
        ok = false;
    }
    if (ok && written_total != info.total_size)
    {
        error = L"归档总大小不符";
        ok = false;
    }
    codec.Close();
    ::CloseHandle(handle);
    return ok;
}

void ReportOnefileError(const std::wstring &message)
{
    HANDLE err = ::GetStdHandle(STD_ERROR_HANDLE);
    bool printed = false;
    if (err != NULL && err != INVALID_HANDLE_VALUE)
    {
        std::string text = WideToUtf8(message);
        text += "\n";
        DWORD written = 0;
        printed = ::WriteFile(err, text.data(), (DWORD)text.size(), &written, NULL) != FALSE;
    }
#if !defined(PACKGO_NO_MESSAGEBOX)
    if (!printed)
    {
        ::MessageBoxW(NULL, message.c_str(), L"PackGo", MB_OK | MB_ICONERROR);
    }
#endif
}

bool OnefileDirectChild(std::wstring &root)
{
    const std::wstring dir = GetEnvValue(kOnefileDirEnv);
    DWORD expected = 0;
    if (dir.empty() || !ParseDecimalPid(GetEnvValue(kOnefileParentEnv), expected))
    {
        return false;
    }
    if (CurrentParentProcessId() != expected)
    {
        return false;
    }
    const std::wstring full = FullPath(dir);
    if (!DirExists(full))
    {
        return false;
    }
    root = full;
    return true;
}

bool OnefileSpawnRoot(std::wstring &root)
{
    const std::wstring dir = GetEnvValue(kOnefileDirEnv);
    if (dir.empty())
    {
        return false;
    }
    const std::wstring full = FullPath(dir);
    if (!DirExists(full))
    {
        return false;
    }
    root = full;
    return true;
}

// An independent relaunch can outlive the application that started it.
// Windows pins the inherited cwd even while this launcher is only waiting.
// Leave the previous extraction before unpacking; the Python bootstrap still
// switches to the new core directory. Direct and spawn children bypass this.
bool ReleaseInheritedOnefileCwd()
{
    const std::wstring previous = FullPath(GetEnvValue(kOnefileDirEnv));
    if (previous.empty())
    {
        return true;
    }
    const std::wstring cwd = FullPath(L".");
    const size_t n = previous.size();
    if (cwd.size() < n || (cwd.size() > n && cwd[n] != L'\\' && cwd[n] != L'/') ||
        _wcsnicmp(cwd.c_str(), previous.c_str(), n) != 0)
    {
        return true;
    }
    wchar_t system[MAX_PATH + 1];
    const UINT length = ::GetSystemDirectoryW(system, MAX_PATH + 1);
    return length > 0 && length <= MAX_PATH && ::SetCurrentDirectoryW(system) != FALSE;
}

int RunOnefileParent(const std::wstring &exe, const OnefileInfo &info)
{
    if (!ReleaseInheritedOnefileCwd())
    {
        ReportOnefileError(L"PackGo 单文件启动失败。\n\n无法切换出上一个实例的临时目录。");
        return 1;
    }
    std::wstring root;
    if (!CreateOnefileTempDir(root))
    {
        ReportOnefileError(L"PackGo 单文件启动失败。\n\n无法创建临时解压目录。");
        return 1;
    }
    std::wstring error;
    if (!ExtractOnefileBundle(exe, info, root, error))
    {
        RemoveTreeRetry(root);
        ReportOnefileError(L"PackGo 单文件启动失败。\n\n解压归档失败：" + error);
        return 1;
    }
    SetEnv(kOnefileDirEnv, root);
    SetEnv(kOnefileParentEnv, std::to_wstring(::GetCurrentProcessId()));
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi{};
    std::wstring command = ::GetCommandLineW();
    std::vector<wchar_t> buffer(command.begin(), command.end());
    buffer.push_back(L'\0');
    if (!::CreateProcessW(exe.c_str(), buffer.data(), NULL, NULL, TRUE, 0,
                          NULL, NULL, &si, &pi))
    {
        const DWORD code = ::GetLastError();
        RemoveTreeRetry(root);
        ReportOnefileError(L"PackGo 单文件启动失败。\n\n无法启动应用进程（错误码 " +
                           std::to_wstring(code) + L"）。");
        return 1;
    }
    ::CloseHandle(pi.hThread);
    ::WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD exit_code = 1;
    ::GetExitCodeProcess(pi.hProcess, &exit_code);
    ::CloseHandle(pi.hProcess);
    if (!RemoveTreeRetry(root))
    {
        SpawnCleanupHelper(exe, root);
    }
    return (int)exit_code;
}

bool CngOk(NTSTATUS status)
{
    return status >= 0;
}

const unsigned int kCodeBundleAlgorithmXpressHuff = 4;
const size_t kCodeBundleHeaderSize = 44;
const size_t kCodeBundleTagSize = 16;
const wchar_t kCodePtrEnv[] = L"PACKGO_CODE_PTR";
const wchar_t kCodeSizeEnv[] = L"PACKGO_CODE_SIZE";
const wchar_t kCodeEventEnv[] = L"PACKGO_CODE_EVENT";

std::wstring CngError(const wchar_t *what, NTSTATUS status)
{
    wchar_t buffer[96];
    swprintf_s(buffer, L"%s failed: 0x%08X", what,
               (unsigned int)(status & 0xFFFFFFFF));
    return std::wstring(buffer);
}

typedef NTSTATUS (WINAPI *FnCngOpenAlgorithmProvider)(BCRYPT_ALG_HANDLE *, LPCWSTR, LPCWSTR, ULONG);
typedef NTSTATUS (WINAPI *FnCngGetProperty)(BCRYPT_HANDLE, LPCWSTR, PUCHAR, ULONG, ULONG *, ULONG);
typedef NTSTATUS (WINAPI *FnCngSetProperty)(BCRYPT_HANDLE, LPCWSTR, PUCHAR, ULONG, ULONG);
typedef NTSTATUS (WINAPI *FnCngCreateHash)(BCRYPT_ALG_HANDLE, BCRYPT_HASH_HANDLE *, PUCHAR, ULONG, PUCHAR, ULONG, ULONG);
typedef NTSTATUS (WINAPI *FnCngHashData)(BCRYPT_HASH_HANDLE, PUCHAR, ULONG, ULONG);
typedef NTSTATUS (WINAPI *FnCngFinishHash)(BCRYPT_HASH_HANDLE, PUCHAR, ULONG, ULONG);
typedef NTSTATUS (WINAPI *FnCngDestroyHash)(BCRYPT_HASH_HANDLE);
typedef NTSTATUS (WINAPI *FnCngCloseAlgorithmProvider)(BCRYPT_ALG_HANDLE, ULONG);
typedef NTSTATUS (WINAPI *FnCngGenerateSymmetricKey)(BCRYPT_ALG_HANDLE, BCRYPT_KEY_HANDLE *, PUCHAR, ULONG, PUCHAR, ULONG, ULONG);
typedef NTSTATUS (WINAPI *FnCngDecrypt)(BCRYPT_KEY_HANDLE, PUCHAR, ULONG, VOID *, PUCHAR, ULONG, PUCHAR, ULONG, ULONG *, ULONG);
typedef NTSTATUS (WINAPI *FnCngDestroyKey)(BCRYPT_KEY_HANDLE);
typedef NTSTATUS (WINAPI *FnCngGenRandom)(BCRYPT_ALG_HANDLE, PUCHAR, ULONG, ULONG);

struct CngApi
{
    FnCngOpenAlgorithmProvider OpenAlgorithmProvider;
    FnCngGetProperty GetProperty;
    FnCngSetProperty SetProperty;
    FnCngCreateHash CreateHash;
    FnCngHashData HashData;
    FnCngFinishHash FinishHash;
    FnCngDestroyHash DestroyHash;
    FnCngCloseAlgorithmProvider CloseAlgorithmProvider;
    FnCngGenerateSymmetricKey GenerateSymmetricKey;
    FnCngDecrypt Decrypt;
    FnCngDestroyKey DestroyKey;
    FnCngGenRandom GenRandom;
};

template <size_t N>
void DecodeWideName(const wchar_t (&src)[N], wchar_t (&dst)[N])
{
    for (size_t i = 0; i < N; ++i)
    {
        dst[i] = (wchar_t)(src[i] ^ 0x5A);
    }
}

static const wchar_t kEncCngDll[] = {
    0x0038, 0x0039, 0x0028, 0x0023, 0x002a, 0x002e, 0x0074,
    0x003e, 0x0036, 0x0036, 0x005a
};
static const wchar_t kEncSha256[] = {
    0x0009, 0x0012, 0x001b, 0x0068, 0x006f, 0x006c, 0x005a
};
static const wchar_t kEncAes[] = {
    0x001b, 0x001f, 0x0009, 0x005a
};
static const wchar_t kEncChainingMode[] = {
    0x0019, 0x0032, 0x003b, 0x0033, 0x0034, 0x0033, 0x0034,
    0x003d, 0x0017, 0x0035, 0x003e, 0x003f, 0x005a
};
static const wchar_t kEncChainingModeGcm[] = {
    0x0019, 0x0032, 0x003b, 0x0033, 0x0034, 0x0033, 0x0034,
    0x003d, 0x0017, 0x0035, 0x003e, 0x003f, 0x001d, 0x0019, 0x0017, 0x005a
};
static const wchar_t kEncObjectLength[] = {
    0x0015, 0x0038, 0x0030, 0x003f, 0x0039, 0x002e, 0x0016,
    0x003f, 0x0034, 0x003d, 0x002e, 0x0032, 0x005a
};

unsigned int ExportNameHash(const char *name)
{
    unsigned int hash = 0;
    while (*name)
    {
        hash = (hash >> 13) | (hash << 19);
        hash += (unsigned char)*name++;
    }
    return hash;
}

void *ResolveExportByHash(HMODULE module, unsigned int target)
{
    const unsigned char *base = (const unsigned char *)module;
    const IMAGE_DOS_HEADER *dos = (const IMAGE_DOS_HEADER *)base;
    if (dos->e_magic != IMAGE_DOS_SIGNATURE)
    {
        return NULL;
    }
    const IMAGE_NT_HEADERS *nt =
        (const IMAGE_NT_HEADERS *)(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE)
    {
        return NULL;
    }
    const IMAGE_DATA_DIRECTORY &dir =
        nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_EXPORT];
    if (dir.VirtualAddress == 0 || dir.Size == 0)
    {
        return NULL;
    }
    const IMAGE_EXPORT_DIRECTORY *exp =
        (const IMAGE_EXPORT_DIRECTORY *)(base + dir.VirtualAddress);
    const DWORD *names = (const DWORD *)(base + exp->AddressOfNames);
    const WORD *ordinals = (const WORD *)(base + exp->AddressOfNameOrdinals);
    const DWORD *functions = (const DWORD *)(base + exp->AddressOfFunctions);
    for (DWORD i = 0; i < exp->NumberOfNames; ++i)
    {
        const char *name = (const char *)(base + names[i]);
        if (ExportNameHash(name) != target)
        {
            continue;
        }
        const WORD ord = ordinals[i];
        if (ord >= exp->NumberOfFunctions)
        {
            return NULL;
        }
        const DWORD rva = functions[ord];
        if (rva == 0 || (rva >= dir.VirtualAddress &&
                         rva < dir.VirtualAddress + dir.Size))
        {
            return NULL;
        }
        return (void *)(base + rva);
    }
    return NULL;
}

bool InitCngApi(CngApi *api)
{
    wchar_t dll_name[sizeof(kEncCngDll) / sizeof(kEncCngDll[0])];
    DecodeWideName(kEncCngDll, dll_name);
    HMODULE module = ::LoadLibraryW(dll_name);
    SecureZeroMemory(dll_name, sizeof(dll_name));
    if (module == NULL)
    {
        return false;
    }
    api->OpenAlgorithmProvider = (FnCngOpenAlgorithmProvider)ResolveExportByHash(module, 0xAD3B3E2Cu);
    api->GetProperty = (FnCngGetProperty)ResolveExportByHash(module, 0x211E1E4Cu);
    api->SetProperty = (FnCngSetProperty)ResolveExportByHash(module, 0x211E1E4Fu);
    api->CreateHash = (FnCngCreateHash)ResolveExportByHash(module, 0x8105A138u);
    api->HashData = (FnCngHashData)ResolveExportByHash(module, 0xE3122629u);
    api->FinishHash = (FnCngFinishHash)ResolveExportByHash(module, 0xF825EA57u);
    api->DestroyHash = (FnCngDestroyHash)ResolveExportByHash(module, 0x2616AE7Au);
    api->CloseAlgorithmProvider = (FnCngCloseAlgorithmProvider)ResolveExportByHash(module, 0xF783037Bu);
    api->GenerateSymmetricKey = (FnCngGenerateSymmetricKey)ResolveExportByHash(module, 0x6AC778EDu);
    api->Decrypt = (FnCngDecrypt)ResolveExportByHash(module, 0x592029A4u);
    api->DestroyKey = (FnCngDestroyKey)ResolveExportByHash(module, 0xD5E24588u);
    api->GenRandom = (FnCngGenRandom)ResolveExportByHash(module, 0x4AACE573u);
    return api->OpenAlgorithmProvider != NULL &&
           api->GetProperty != NULL &&
           api->SetProperty != NULL &&
           api->CreateHash != NULL &&
           api->HashData != NULL &&
           api->FinishHash != NULL &&
           api->DestroyHash != NULL &&
           api->CloseAlgorithmProvider != NULL &&
           api->GenerateSymmetricKey != NULL &&
           api->Decrypt != NULL &&
           api->DestroyKey != NULL &&
           api->GenRandom != NULL;
}

CngApi *GetCngApi()
{
    static CngApi api = {};
    static bool ready = InitCngApi(&api);
    return ready ? &api : NULL;
}

bool ReadCodeBundleFile(const std::wstring &path, std::vector<unsigned char> &out)
{
    HANDLE handle = ::CreateFileW(path.c_str(), GENERIC_READ,
                                  FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                  NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (handle == INVALID_HANDLE_VALUE)
    {
        return false;
    }
    LARGE_INTEGER size;
    if (!::GetFileSizeEx(handle, &size) || size.QuadPart <= 0 ||
        size.QuadPart > (512LL << 20))
    {
        ::CloseHandle(handle);
        return false;
    }
    out.resize((size_t)size.QuadPart);
    size_t done = 0;
    bool ok = true;
    while (done < out.size())
    {
        DWORD got = 0;
        DWORD want = (DWORD)((out.size() - done > (1u << 20)) ? (1u << 20)
                                                              : (out.size() - done));
        if (!::ReadFile(handle, out.data() + done, want, &got, NULL) || got == 0)
        {
            ok = false;
            break;
        }
        done += got;
    }
    ::CloseHandle(handle);
    return ok;
}

struct GuardCodeBundleJob
{
    const std::vector<unsigned char> *raw = NULL;
    std::vector<unsigned char> *inner = NULL;
    std::vector<unsigned char> plain;
    std::wstring error;
};

static thread_local GuardCodeBundleJob *g_guard_job = NULL;

static const size_t kGuardVmDataSize = 1024;
static const size_t kGuardVmStackSize = 32;
static const size_t kGuardVmLocalCount = 16;

enum GuardVmOpcode : unsigned char
{
    kGuardOpPush = 1,
    kGuardOpLoad = 2,
    kGuardOpStore = 3,
    kGuardOpLd32 = 4,
    kGuardOpAdd = 16,
    kGuardOpSub = 17,
    kGuardOpAnd = 18,
    kGuardOpOr = 19,
    kGuardOpXor = 20,
    kGuardOpShl = 21,
    kGuardOpShr = 22,
    kGuardOpEq = 32,
    kGuardOpNe = 33,
    kGuardOpLt = 34,
    kGuardOpGt = 35,
    kGuardOpJmp = 48,
    kGuardOpJz = 49,
    kGuardOpJnz = 50,
    kGuardOpSys = 64,
    kGuardOpRet = 80,
};

struct GuardVmState
{
    unsigned char data[kGuardVmDataSize];
    uint32_t locals[kGuardVmLocalCount];
    uint32_t stack[kGuardVmStackSize];
    int sp;

    GuardVmState() : sp(0)
    {
        std::memset(data, 0, sizeof(data));
        std::memset(locals, 0, sizeof(locals));
        std::memset(stack, 0, sizeof(stack));
    }

    bool Push(uint32_t value)
    {
        if (sp >= (int)kGuardVmStackSize)
        {
            return false;
        }
        stack[sp++] = value;
        return true;
    }

    bool Pop(uint32_t &value)
    {
        if (sp <= 0)
        {
            return false;
        }
        value = stack[--sp];
        return true;
    }
};

struct GuardVmCleanup
{
    GuardVmState *vm;
    ~GuardVmCleanup()
    {
        if (vm != NULL)
        {
            SecureZeroMemory(vm, sizeof(*vm));
        }
    }
};

struct GuardCodeCleanup
{
    unsigned char *code;
    size_t size;
    ~GuardCodeCleanup()
    {
        if (code != NULL && size != 0)
        {
            SecureZeroMemory(code, size);
        }
    }
};

static unsigned char *GuardVmPtr(GuardVmState *vm, uint32_t address,
                                 size_t length)
{
    if (length > kGuardVmDataSize || (size_t)address > kGuardVmDataSize - length)
    {
        return NULL;
    }
    return vm->data + address;
}

static bool GuardVmReadU32(const unsigned char *code, size_t size, size_t &pos,
                           uint32_t &value)
{
    if (pos > size || size - pos < 4)
    {
        return false;
    }
    value = (uint32_t)code[pos]
        | ((uint32_t)code[pos + 1] << 8)
        | ((uint32_t)code[pos + 2] << 16)
        | ((uint32_t)code[pos + 3] << 24);
    pos += 4;
    return true;
}

static bool GuardHashSha256(const unsigned char *data, ULONG length,
                            unsigned char key[32])
{
    std::memset(key, 0, 32);
    CngApi *cng = GetCngApi();
    if (cng == NULL)
    {
        return false;
    }
    wchar_t algorithm[sizeof(kEncSha256) / sizeof(kEncSha256[0])];
    wchar_t object_name[sizeof(kEncObjectLength) / sizeof(kEncObjectLength[0])];
    DecodeWideName(kEncSha256, algorithm);
    DecodeWideName(kEncObjectLength, object_name);
    BCRYPT_ALG_HANDLE alg = NULL;
    BCRYPT_HASH_HANDLE hash = NULL;
    std::vector<unsigned char> object;
    bool ok = false;
    NTSTATUS status = cng->OpenAlgorithmProvider(&alg, algorithm, NULL, 0);
    if (CngOk(status))
    {
        DWORD object_length = 0;
        DWORD result = 0;
        status = cng->GetProperty(alg, object_name,
                                  (PUCHAR)&object_length, sizeof(object_length),
                                  &result, 0);
        if (CngOk(status) && object_length > 0)
        {
            object.resize(object_length);
            status = cng->CreateHash(alg, &hash, object.data(), object_length, NULL, 0, 0);
            if (CngOk(status))
            {
                status = cng->HashData(hash, (PUCHAR)data, length, 0);
                if (CngOk(status))
                {
                    status = cng->FinishHash(hash, key, 32, 0);
                    ok = CngOk(status);
                }
            }
        }
    }
    if (hash != NULL)
    {
        cng->DestroyHash(hash);
    }
    if (alg != NULL)
    {
        cng->CloseAlgorithmProvider(alg, 0);
    }
    SecureZeroMemory(algorithm, sizeof(algorithm));
    SecureZeroMemory(object_name, sizeof(object_name));
    if (!ok)
    {
        SecureZeroMemory(key, 32);
    }
    return ok;
}

static intptr_t GuardSystemCall(GuardVmState *vm, int id,
                                const uint32_t *args, int argc)
{
    GuardCodeBundleJob *job = g_guard_job;
    switch (id)
    {
    case 1:
        return (job != NULL && job->raw != NULL)
            ? (intptr_t)job->raw->size() : 0;
    case 2:
    {
        if (job == NULL || job->raw == NULL || argc < 3)
        {
            return 0;
        }
        const int32_t offset = (int32_t)args[1];
        const int32_t length = (int32_t)args[3];
        if (offset < 0 || length < 0)
        {
            return 0;
        }
        const size_t off = (size_t)offset;
        const size_t len = (size_t)length;
        if (off > job->raw->size() || len > job->raw->size() - off)
        {
            return 0;
        }
        unsigned char *dst = GuardVmPtr(vm, args[2], len);
        if (dst == NULL)
        {
            return 0;
        }
        if (len != 0)
        {
            std::memcpy(dst, job->raw->data() + off, len);
        }
        return 1;
    }
    case 3:
    {
        if (argc < 2)
        {
            return 0;
        }
        const char *notice = PACKGO_PROTECTION_NOTICE;
        const size_t length = std::strlen(notice);
        const int32_t max_length = (int32_t)args[2];
        if (length == 0 || max_length < 0 || length > (size_t)max_length)
        {
            return 0;
        }
        unsigned char *dst = GuardVmPtr(vm, args[1], length);
        if (dst == NULL)
        {
            return 0;
        }
        std::memcpy(dst, notice, length);
        return (intptr_t)length;
    }
    case 4:
    {
        if (job == NULL || argc < 3)
        {
            return 0;
        }
        const int32_t length = (int32_t)args[2];
        if (length <= 0)
        {
            return 0;
        }
        const unsigned char *src = GuardVmPtr(vm, args[1], (size_t)length);
        unsigned char *dst = GuardVmPtr(vm, args[3], 32);
        if (src == NULL || dst == NULL)
        {
            return 0;
        }
        unsigned char key[32] = {};
        if (!GuardHashSha256(src, (ULONG)length, key))
        {
            return 0;
        }
        std::memcpy(dst, key, sizeof(key));
        SecureZeroMemory(key, sizeof(key));
        return 1;
    }
    case 5:
    {
        if (job == NULL || job->raw == NULL || argc < 2)
        {
            return 0;
        }
        const unsigned char *key = GuardVmPtr(vm, args[1], 32);
        if (key == NULL)
        {
            return 0;
        }
        const std::vector<unsigned char> &raw = *job->raw;
        const unsigned int compressed_size = (unsigned int)args[2];
        if (raw.size() < kCodeBundleHeaderSize + kCodeBundleTagSize ||
            (size_t)compressed_size != raw.size() - kCodeBundleHeaderSize - kCodeBundleTagSize)
        {
            job->error = L"invalid encrypted code bundle size";
            return 0;
        }
        CngApi *cng = GetCngApi();
        if (cng == NULL)
        {
            job->error = L"code bundle cipher provider unavailable";
            return 0;
        }
        BCRYPT_ALG_HANDLE alg = NULL;
        BCRYPT_KEY_HANDLE hkey = NULL;
        wchar_t cipher[sizeof(kEncAes) / sizeof(kEncAes[0])];
        DecodeWideName(kEncAes, cipher);
        NTSTATUS status = cng->OpenAlgorithmProvider(&alg, cipher, NULL, 0);
        SecureZeroMemory(cipher, sizeof(cipher));
        if (!CngOk(status))
        {
            job->error = CngError(L"code bundle cipher initialization", status);
            return 0;
        }
        wchar_t chaining_name[sizeof(kEncChainingMode) / sizeof(kEncChainingMode[0])];
        wchar_t chaining_mode[sizeof(kEncChainingModeGcm) / sizeof(kEncChainingModeGcm[0])];
        DecodeWideName(kEncChainingMode, chaining_name);
        DecodeWideName(kEncChainingModeGcm, chaining_mode);
        status = cng->SetProperty(alg, chaining_name,
                                  (PUCHAR)chaining_mode,
                                  sizeof(chaining_mode), 0);
        SecureZeroMemory(chaining_name, sizeof(chaining_name));
        SecureZeroMemory(chaining_mode, sizeof(chaining_mode));
        if (!CngOk(status))
        {
            job->error = CngError(L"code bundle chaining mode setup", status);
            cng->CloseAlgorithmProvider(alg, 0);
            return 0;
        }
        status = cng->GenerateSymmetricKey(alg, &hkey, NULL, 0, (PUCHAR)key, 32, 0);
        if (!CngOk(status))
        {
            job->error = CngError(L"code bundle key setup", status);
            cng->CloseAlgorithmProvider(alg, 0);
            return 0;
        }
        job->plain.resize((size_t)compressed_size);
        BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO auth;
        BCRYPT_INIT_AUTH_MODE_INFO(auth);
        auth.pbNonce = (PUCHAR)(raw.data() + 16);
        auth.cbNonce = 12;
        auth.pbAuthData = (PUCHAR)raw.data();
        auth.cbAuthData = (ULONG)kCodeBundleHeaderSize;
        auth.pbTag = (PUCHAR)(raw.data() + kCodeBundleHeaderSize);
        auth.cbTag = (ULONG)kCodeBundleTagSize;
        ULONG got = 0;
        const PUCHAR input = compressed_size
            ? (PUCHAR)(raw.data() + kCodeBundleHeaderSize + kCodeBundleTagSize) : NULL;
        status = cng->Decrypt(hkey, input, (ULONG)compressed_size, &auth,
                              NULL, 0, job->plain.empty() ? NULL : job->plain.data(),
                              (ULONG)job->plain.size(), &got, 0);
        cng->DestroyKey(hkey);
        cng->CloseAlgorithmProvider(alg, 0);
        if (!CngOk(status))
        {
            job->error = CngError(L"code bundle decryption", status);
            return 0;
        }
        if (got != compressed_size)
        {
            job->error = L"code bundle decrypt size mismatch";
            return 0;
        }
        return 1;
    }
    case 6:
        return (job != NULL) ? (intptr_t)job->plain.size() : 0;
    case 7:
    {
        if (job == NULL || job->inner == NULL || argc < 2)
        {
            return 0;
        }
        const int algorithm = (int32_t)args[1];
        const unsigned int expected_size = (unsigned int)args[2];
        if (algorithm != (int)kCodeBundleAlgorithmXpressHuff)
        {
            job->error = L"unsupported code bundle algorithm";
            return 0;
        }
        OnefileDecompressor decompressor;
        std::wstring decompress_error;
        if (!decompressor.Open((DWORD)algorithm, decompress_error))
        {
            job->error = decompress_error;
            return 0;
        }
        if (expected_size == 0)
        {
            job->inner->clear();
            return 1;
        }
        job->inner->resize((size_t)expected_size);
        size_t written = 0;
        if (!decompressor.Decompress(job->plain.data(), job->plain.size(),
                                     job->inner->data(), job->inner->size(), written))
        {
            job->error = L"failed to decompress code bundle";
            return 0;
        }
        if (written != job->inner->size())
        {
            job->inner->resize(written);
        }
        return 1;
    }
    case 8:
        return (job != NULL && job->inner != NULL)
            ? (intptr_t)job->inner->size() : 0;
    case 9:
        if (job == NULL || job->inner == NULL)
        {
            return 0;
        }
        *job->inner = job->plain;
        return 1;
    default:
        return 0;
    }
}

static bool GuardVmRun(const unsigned char *encrypted_code, size_t size,
                       uint32_t seed, uint32_t command, int32_t &result)
{
    if (size == 0)
    {
        return false;
    }
    std::vector<unsigned char> decoded(size);
    GuardCodeCleanup code_cleanup = {decoded.data(), decoded.size()};
    uint32_t state = seed;
    for (size_t i = 0; i < size; ++i)
    {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        decoded[i] = (unsigned char)(encrypted_code[i] ^ (unsigned char)state);
    }
    const unsigned char *code = decoded.data();
    GuardVmState vm;
    GuardVmCleanup cleanup;
    cleanup.vm = &vm;
    vm.locals[0] = command;
    size_t pc = 0;
    int steps = 0;
    for (;;)
    {
        if (++steps > 10000 || pc >= size)
        {
            return false;
        }
        const unsigned char opcode = code[pc++];
        switch (opcode)
        {
        case kGuardOpPush:
        {
            uint32_t value = 0;
            if (!GuardVmReadU32(code, size, pc, value) || !vm.Push(value))
            {
                return false;
            }
            break;
        }
        case kGuardOpLoad:
        {
            if (pc >= size)
            {
                return false;
            }
            const unsigned char slot = code[pc++];
            if (slot >= kGuardVmLocalCount || !vm.Push(vm.locals[slot]))
            {
                return false;
            }
            break;
        }
        case kGuardOpStore:
        {
            if (pc >= size)
            {
                return false;
            }
            const unsigned char slot = code[pc++];
            uint32_t value = 0;
            if (slot >= kGuardVmLocalCount || !vm.Pop(value))
            {
                return false;
            }
            vm.locals[slot] = value;
            break;
        }
        case kGuardOpLd32:
        {
            uint32_t address = 0;
            if (!vm.Pop(address) || address > kGuardVmDataSize - 4)
            {
                return false;
            }
            const uint32_t value = (uint32_t)vm.data[address]
                | ((uint32_t)vm.data[address + 1] << 8)
                | ((uint32_t)vm.data[address + 2] << 16)
                | ((uint32_t)vm.data[address + 3] << 24);
            if (!vm.Push(value))
            {
                return false;
            }
            break;
        }
        case kGuardOpAdd:
        case kGuardOpSub:
        case kGuardOpAnd:
        case kGuardOpOr:
        case kGuardOpXor:
        case kGuardOpShl:
        case kGuardOpShr:
        case kGuardOpEq:
        case kGuardOpNe:
        case kGuardOpLt:
        case kGuardOpGt:
        {
            uint32_t right = 0;
            uint32_t left = 0;
            if (!vm.Pop(right) || !vm.Pop(left))
            {
                return false;
            }
            uint32_t value = 0;
            switch (opcode)
            {
            case kGuardOpAdd: value = left + right; break;
            case kGuardOpSub: value = left - right; break;
            case kGuardOpAnd: value = left & right; break;
            case kGuardOpOr: value = left | right; break;
            case kGuardOpXor: value = left ^ right; break;
            case kGuardOpShl: value = (right >= 32) ? 0 : (left << right); break;
            case kGuardOpShr: value = (right >= 32) ? 0 : (left >> right); break;
            case kGuardOpEq: value = (left == right) ? 1 : 0; break;
            case kGuardOpNe: value = (left != right) ? 1 : 0; break;
            case kGuardOpLt: value = (left < right) ? 1 : 0; break;
            case kGuardOpGt: value = (left > right) ? 1 : 0; break;
            default: break;
            }
            if (!vm.Push(value))
            {
                return false;
            }
            break;
        }
        case kGuardOpJmp:
        case kGuardOpJz:
        case kGuardOpJnz:
        {
            uint32_t rel_bits = 0;
            if (!GuardVmReadU32(code, size, pc, rel_bits))
            {
                return false;
            }
            bool take = true;
            if (opcode == kGuardOpJz || opcode == kGuardOpJnz)
            {
                uint32_t condition = 0;
                if (!vm.Pop(condition))
                {
                    return false;
                }
                take = (opcode == kGuardOpJz) ? (condition == 0) : (condition != 0);
            }
            if (take)
            {
                const int64_t target = (int64_t)pc + (int64_t)(int32_t)rel_bits;
                if (target < 0 || (uint64_t)target >= (uint64_t)size)
                {
                    return false;
                }
                pc = (size_t)target;
            }
            break;
        }
        case kGuardOpSys:
        {
            if (pc + 2 > size)
            {
                return false;
            }
            const int id = code[pc++];
            const int argc = code[pc++];
            if (argc < 0 || argc > 15 || vm.sp < argc)
            {
                return false;
            }
            uint32_t args[17] = {};
            args[0] = (uint32_t)argc;
            for (int i = 0; i < argc; ++i)
            {
                args[i + 1] = vm.stack[vm.sp - argc + i];
            }
            vm.sp -= argc;
            const intptr_t value = GuardSystemCall(&vm, id, args, argc);
            if (!vm.Push((uint32_t)value))
            {
                return false;
            }
            break;
        }
        case kGuardOpRet:
        {
            uint32_t value = 0;
            if (!vm.Pop(value))
            {
                return false;
            }
            result = (int32_t)value;
            return true;
        }
        default:
            return false;
        }
    }
}

static const wchar_t *GuardDecryptError(int code)
{
    switch (code)
    {
    case 1:
        return L"encrypted code bundle is truncated";
    case 2:
        return L"invalid encrypted code bundle header";
    case 3:
        return L"invalid encrypted code bundle size";
    case 4:
        return L"unsupported code bundle algorithm";
    case 5:
        return L"code bundle is too large";
    case 6:
        return L"cannot derive code bundle key";
    case 7:
        return L"code bundle payload size mismatch";
    case 8:
        return L"cannot decrypt code bundle";
    case 9:
        return L"failed to decompress code bundle";
    case 10:
        return L"unexpected code bundle decompressed size";
    case 11:
        return L"cannot store code bundle payload";
    default:
        return L"cannot load encrypted code bundle";
    }
}

bool DecryptCodeBundlePayload(const std::vector<unsigned char> &raw,
                              std::vector<unsigned char> &inner,
                              std::wstring &error)
{
    GuardCodeBundleJob job;
    job.raw = &raw;
    job.inner = &inner;
    GuardCodeBundleJob *previous = g_guard_job;
    g_guard_job = &job;
    int32_t result = -1;
    const bool ran = GuardVmRun(kPackGoGuardBytecode,
                                kPackGoGuardBytecodeSize,
                                kPackGoGuardBytecodeSeed, 1, result);
    g_guard_job = previous;
    const bool ok = ran && result == 0;
    if (!ok)
    {
        if (!job.error.empty())
        {
            error = job.error;
        }
        else if (!ran)
        {
            error = L"cannot load encrypted code bundle";
        }
        else
        {
            error = GuardDecryptError(result);
        }
    }
    if (!job.plain.empty())
    {
        SecureZeroMemory(job.plain.data(), job.plain.size());
    }
    if (!ok && !inner.empty())
    {
        SecureZeroMemory(inner.data(), inner.size());
        inner.clear();
    }
    return ok;
}

void ReportCodeBundleError(const std::wstring &error)
{
    const std::wstring message = L"Cannot load encrypted code bundle:\n" + error;
    HANDLE err = ::GetStdHandle(STD_ERROR_HANDLE);
    bool printed = false;
    if (err != NULL && err != INVALID_HANDLE_VALUE)
    {
        std::string text = WideToUtf8(message);
        text += "\n";
        DWORD written = 0;
        printed = ::WriteFile(err, text.data(), (DWORD)text.size(), &written, NULL) != FALSE;
    }
#if !defined(PACKGO_NO_MESSAGEBOX)
    if (!printed)
    {
        ::MessageBoxW(NULL, message.c_str(), L"PackGo - startup failed",
                      MB_OK | MB_ICONERROR);
    }
#endif
}

struct CodeBufferWait
{
    void *buffer;
    size_t size;
    HANDLE event;
};

DWORD WINAPI WaitCodeBufferRead(LPVOID param)
{
    CodeBufferWait *state = (CodeBufferWait *)param;
    ::WaitForSingleObject(state->event, INFINITE);
    if (state->buffer != NULL)
    {
        if (state->size != 0)
        {
            ::SecureZeroMemory(state->buffer, state->size);
        }
        ::VirtualFree(state->buffer, 0, MEM_RELEASE);
    }
    if (state->event != NULL)
    {
        ::CloseHandle(state->event);
    }
    ::HeapFree(::GetProcessHeap(), 0, state);
    return 0;
}

bool PrepareCodeBundle(const std::wstring &data_dir, std::wstring &error)
{
    ::SetEnvironmentVariableW(kCodePtrEnv, NULL);
    ::SetEnvironmentVariableW(kCodeSizeEnv, NULL);
    ::SetEnvironmentVariableW(kCodeEventEnv, NULL);
    if (!Encrypted())
    {
        return true;
    }
    const std::wstring code = Join(data_dir, PACKGO_CODE_PATH);
    std::vector<unsigned char> raw;
    if (!ReadCodeBundleFile(code, raw))
    {
        error = L"cannot read encrypted code bundle";
        return false;
    }
    std::vector<unsigned char> inner;
    if (!DecryptCodeBundlePayload(raw, inner, error))
    {
        return false;
    }
    const size_t inner_size = inner.size();
    if (inner_size > 0xFFFFFFFFULL)
    {
        if (inner_size)
        {
            SecureZeroMemory(inner.data(), inner.size());
        }
        error = L"code bundle is too large";
        return false;
    }
    std::wstring name = L"Local\\PackGoCode-";
    name += std::to_wstring(::GetCurrentProcessId());
    name += L"-";
    unsigned char random[12] = {};
    CngApi *cng = GetCngApi();
    if (cng != NULL && CngOk(cng->GenRandom(NULL, random, sizeof(random),
                                            BCRYPT_USE_SYSTEM_PREFERRED_RNG)))
    {
        static const wchar_t digits[] = L"0123456789abcdef";
        for (size_t i = 0; i < sizeof(random); ++i)
        {
            name.push_back(digits[(random[i] >> 4) & 0x0F]);
            name.push_back(digits[random[i] & 0x0F]);
        }
    }
    else
    {
        LARGE_INTEGER qpc{};
        ::QueryPerformanceCounter(&qpc);
        name += std::to_wstring((unsigned long long)qpc.QuadPart);
    }
    const std::wstring event_name = name + L"-ready";
    const size_t alloc_size = inner_size ? inner_size : 1;
    void *buffer = ::VirtualAlloc(NULL, alloc_size,
                                  MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (buffer == NULL)
    {
        if (inner_size)
        {
            SecureZeroMemory(inner.data(), inner.size());
        }
        error = L"cannot allocate code bundle memory";
        return false;
    }
    if (inner_size)
    {
        std::memcpy(buffer, inner.data(), inner_size);
        SecureZeroMemory(inner.data(), inner.size());
    }
    HANDLE event = ::CreateEventW(NULL, TRUE, FALSE, event_name.c_str());
    if (event == NULL)
    {
        if (inner_size)
        {
            SecureZeroMemory(buffer, inner_size);
        }
        ::VirtualFree(buffer, 0, MEM_RELEASE);
        error = L"cannot create code bundle release event";
        return false;
    }
    CodeBufferWait *state = (CodeBufferWait *)::HeapAlloc(
        ::GetProcessHeap(), 0, sizeof(CodeBufferWait));
    if (state == NULL)
    {
        ::CloseHandle(event);
        if (inner_size)
        {
            SecureZeroMemory(buffer, inner_size);
        }
        ::VirtualFree(buffer, 0, MEM_RELEASE);
        error = L"cannot allocate code bundle state";
        return false;
    }
    state->buffer = buffer;
    state->size = inner_size;
    state->event = event;
    HANDLE thread = ::CreateThread(NULL, 0, WaitCodeBufferRead, state, 0, NULL);
    if (thread == NULL)
    {
        ::HeapFree(::GetProcessHeap(), 0, state);
        ::CloseHandle(event);
        if (inner_size)
        {
            SecureZeroMemory(buffer, inner_size);
        }
        ::VirtualFree(buffer, 0, MEM_RELEASE);
        error = L"cannot start code bundle cleanup thread";
        return false;
    }
    ::CloseHandle(thread);
    SetEnv(kCodePtrEnv,
           std::to_wstring((unsigned long long)(uintptr_t)buffer));
    SetEnv(kCodeSizeEnv, std::to_wstring(inner_size));
    SetEnv(kCodeEventEnv, event_name);
    return true;
}

HANDLE g_debugTimer = NULL;
volatile LONG g_debugNoticeShown = 0;

void ReportVirtualMachine()
{
#if !defined(PACKGO_NO_MESSAGEBOX)
    ::MessageBoxW(NULL, L"检测到当前运行环境为虚拟机，程序无法继续运行。",
                  L"PackGo", MB_OK | MB_ICONERROR);
#endif
}

void WriteProtectionLine(const char *notice, FILE *stream, DWORD std_id)
{
    bool wrote = false;
    if (stream != NULL)
    {
        if (fputs(notice, stream) != EOF)
        {
            fputc('\n', stream);
            if (fflush(stream) == 0)
            {
                wrote = true;
            }
        }
    }
    if (!wrote)
    {
        HANDLE handle = ::GetStdHandle(std_id);
        if (handle != NULL && handle != INVALID_HANDLE_VALUE)
        {
            std::string line(notice);
            line += "\n";
            DWORD written = 0;
            ::WriteFile(handle, line.data(), (DWORD)line.size(), &written, NULL);
        }
    }
}

VOID CALLBACK DebuggerGuardCallback(PVOID, BOOLEAN)
{
    if (::InterlockedCompareExchange(&g_debugNoticeShown, 0, 0) != 0)
    {
        return;
    }
    if (!::np::IsDebuggerDetected())
    {
        return;
    }
    if (::InterlockedCompareExchange(&g_debugNoticeShown, 1, 0) != 0)
    {
        return;
    }
    const char *notice = PACKGO_PROTECTION_NOTICE;
    WriteProtectionLine(notice, stderr, STD_ERROR_HANDLE);
    WriteProtectionLine(PACKGO_PROTECTION_NOTICE_ASCII, stdout, STD_OUTPUT_HANDLE);
    std::wstring wide = Utf8ToWide(notice);
    wide += L"\n";
    ::OutputDebugStringW(wide.c_str());
    HANDLE timer = (HANDLE)::InterlockedExchangePointer(
        (PVOID volatile *)&g_debugTimer, NULL);
    if (timer != NULL)
    {
        ::DeleteTimerQueueTimer(NULL, timer, NULL);
    }
}

void StartDebuggerGuard()
{
    HANDLE timer = NULL;
    if (!::CreateTimerQueueTimer(&timer, NULL, DebuggerGuardCallback, NULL, 0, 2000, 0))
    {
        return;
    }
    if (::InterlockedCompareExchangePointer((PVOID volatile *)&g_debugTimer, timer, NULL) != NULL)
    {
        ::DeleteTimerQueueTimer(NULL, timer, NULL);
        return;
    }
    if (::InterlockedCompareExchange(&g_debugNoticeShown, 0, 0) != 0)
    {
        HANDLE current = (HANDLE)::InterlockedExchangePointer(
            (PVOID volatile *)&g_debugTimer, NULL);
        if (current != NULL)
        {
            ::DeleteTimerQueueTimer(NULL, current, NULL);
        }
    }
}

void AttachParentConsoleIfNeeded()
{
#ifndef PACKGO_CONSOLE
    if (::GetStdHandle(STD_OUTPUT_HANDLE) == NULL)
    {
        if (::AttachConsole(ATTACH_PARENT_PROCESS))
        {
            freopen("CONOUT$", "w", stdout);
            freopen("CONOUT$", "w", stderr);
        }
    }
#endif
}

}


#include "bootstrap_code.h"


PackGo::PackGo()
    : _Py_Main(NULL)
    , _hDLL(NULL)
    , _ui_errors(true)
{
}

PackGo::~PackGo()
{
    if (_hDLL != NULL)
    {
        ::FreeLibrary(_hDLL);
    }
}


bool PackGo::Init(const wchar_t *data_dir, bool ui_errors)
{
    _ui_errors = ui_errors;
    if (_hDLL != NULL)
    {
        return true;
    }
    if (!CheckEnviron(data_dir))
    {
        return false;
    }


    packgo::PrepareScripts(_data, _runtime,
                            packgo::Join(_data, PACKGO_SCRIPTS_NAME));

    if (!LoadPython())
    {
        return false;
    }
    return true;
}


bool PackGo::CheckEnviron(const wchar_t *data_dir)
{

    _args = ::GetCommandLineW();
    int argc = 0;
    LPWSTR *argvw = ::CommandLineToArgvW(_args.c_str(), &argc);
    if (argvw == NULL)
    {
        Report();
        return false;
    }
    _argv.clear();
    for (int i = 0; i < argc; i++)
    {
        _argv.push_back(argvw[i]);
    }
    ::LocalFree(argvw);


    _packgo = packgo::ModulePath();
    if (_packgo.empty())
    {
        Report();
        return false;
    }
    if (data_dir != NULL && *data_dir != 0)
    {
        _data = packgo::FullPath(data_dir);
    }
    else
    {
        _data = packgo::Join(packgo::DirName(_packgo), PACKGO_DATA_DIR_NAME);
    }
    _home = packgo::DirName(_data);
    _runtime = packgo::Join(_data, PACKGO_RUNTIME_NAME);


    if (!packgo::DirExists(_data))
    {
        Report();
        return false;
    }
    std::wstring python_dll = packgo::Join(_runtime, L"python3.dll");
    if (!packgo::FileExists(python_dll))
    {
        Report();
        return false;
    }
    std::wstring code_error;
    if (!packgo::PrepareCodeBundle(_data, code_error))
    {
        packgo::ReportCodeBundleError(code_error);
        return false;
    }
    if (packgo::Encrypted())
    {
        packgo::StartDebuggerGuard();
    }


    packgo::SetEnv(L"PACKGO", _packgo);
    packgo::SetEnv(L"PACKGO_HOME", _home);
    packgo::SetEnv(L"PACKGO_DATA", _data);
    packgo::SetEnv(L"PACKGO_RUNTIME", _runtime);
    packgo::SetEnv(L"PACKGO_SCRIPTS", packgo::Join(_data, PACKGO_SCRIPTS_NAME));
    packgo::SetEnv(L"PACKGO_SITE", packgo::Join(_data, PACKGO_SITE_NAME));
    packgo::SetEnv(L"PACKGO_VERSION", PACKGO_VERSION_TEXT);


    int pth_result = packgo::EnsureRuntimePth(_runtime);
    if (pth_result < 0 || pth_result == 2)
    {
        packgo::ReportRuntimePthError(_runtime, pth_result);
        return false;
    }
    return true;
}


bool PackGo::LoadPython()
{
    std::wstring python_dll = packgo::Join(_runtime, L"python3.dll");


    ::SetDllDirectoryW(_runtime.c_str());


    _hDLL = (HINSTANCE)::LoadLibraryExW(python_dll.c_str(), NULL,
                                        LOAD_WITH_ALTERED_SEARCH_PATH);
    if (_hDLL == NULL)
    {
        Report();
        return false;
    }
    _Py_Main = (t_Py_Main)::GetProcAddress(_hDLL, "Py_Main");
    if (_Py_Main == NULL)
    {
        Report();
        return false;
    }
    return true;
}


void PackGo::Report()
{
#if defined(PACKGO_NO_MESSAGEBOX)
    return;
#endif
    if (!_ui_errors)
    {
        return;
    }
    const wchar_t *message =
        L"PackGo 启动失败。\n\n"
        L"请确认部署目录完整：\n"
        L"  core\\main.py 或 core\\.packgo\\code.pak\n"
        L"  core\\.runtime\\python3.dll\n"
        L"  core\\site-packages\\";
    ::MessageBoxW(NULL, message, L"PackGo", MB_OK | MB_ICONERROR);
}


int PackGo::RunScript(const wchar_t *script)
{
    if (_Py_Main == NULL)
    {
        return 1;
    }
    _script = (script != NULL) ? script : L"";
    const bool has_entry = packgo::Encrypted() ||
        (!_script.empty() && packgo::FileExists(_script));
    if (!has_entry)
    {
        Report();
        return 1;
    }
    packgo::SetEnv(L"PACKGO_SCRIPT", _script);

    std::wstring bootstrap = packgo::Utf8ToWide(bootstrap_source());
    if (bootstrap.empty())
    {
        Report();
        return 1;
    }


    _py_argv.clear();
    _py_argv.push_back(_argv.empty() ? _packgo : _argv[0]);
    _py_argv.push_back(L"-I");
    _py_argv.push_back(L"-s");
    _py_argv.push_back(L"-S");
    _py_argv.push_back(L"-c");
    _py_argv.push_back(bootstrap);
    _py_argv.push_back(_script);
    for (size_t i = 1; i < _argv.size(); i++)
    {
        _py_argv.push_back(_argv[i]);
    }

    _py_args.clear();
    for (size_t i = 0; i < _py_argv.size(); i++)
    {
        _py_args.push_back(const_cast<wchar_t *>(_py_argv[i].c_str()));
    }
    return _Py_Main((int)_py_args.size(), _py_args.data());
}


#ifdef PACKGO_CONSOLE
int main()
#else
int WINAPI WinMain(HINSTANCE, HINSTANCE, LPSTR, int)
#endif
{
    const int elevated = packgo::EnsureElevated();
    if (elevated >= 0)
    {
        return elevated;
    }
    const int cleanup = packgo::RunOnefileCleanupHelper();
    if (cleanup >= 0)
    {
        return cleanup;
    }
    if (packgo::AntiVm() && ::np::IsVirtualMachineDetected())
    {
        packgo::ReportVirtualMachine();
        return 1;
    }

    const std::wstring exe = packgo::ModulePath();
    packgo::OnefileInfo info{};
    const bool onefile = packgo::ReadOnefileInfo(exe, info);
    bool direct_child = false;
    bool spawn_reuse = false;
    std::wstring extract_root;
    if (onefile)
    {
        if (packgo::OnefileDirectChild(extract_root))
        {
            direct_child = true;
        }
        else if (packgo::OnefileSpawnRoot(extract_root) && packgo::IsSpawnChild())
        {
            spawn_reuse = true;
        }
    }
    if (!direct_child && !spawn_reuse)
    {
        if (!packgo::AcquireSingleInstance())
        {
            return 0;
        }
    }

    packgo::AttachParentConsoleIfNeeded();

    if (onefile && !direct_child && !spawn_reuse)
    {
        return packgo::RunOnefileParent(exe, info);
    }

    PackGo app;
    if (direct_child || spawn_reuse)
    {
        const std::wstring data = packgo::Join(extract_root, PACKGO_DATA_DIR_NAME);
        if (!app.Init(data.c_str(), true))
        {
            return 1;
        }
    }
    else if (!app.Init(NULL, true))
    {
        return 1;
    }
    std::wstring script = app.data_dir() + PACKGO_SCRIPT_PATH;
    return app.RunScript(script.c_str());
}
