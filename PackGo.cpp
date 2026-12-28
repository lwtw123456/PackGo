// PackGo.cpp - Python 独立部署启动器。
// 检查部署目录、修正 Scripts 入口、按标记检查单实例、加载 python3.dll，以隔离模式运行内嵌 bootstrap 并拉起 core\main.py。

#ifdef _MSC_VER
#define _CRT_SECURE_NO_WARNINGS 1
#endif

#include <windows.h>
#include <shellapi.h>
#include <tlhelp32.h>
#include <cwchar>
#include <stdio.h>
#include <string>
#include <vector>
#include <cstring>
#include <cwctype>

#include "PackGo.h"
#include "PackGoConfig.h"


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


    packgo::SetEnv(L"PACKGO", _packgo);
    packgo::SetEnv(L"PACKGO_HOME", _home);
    packgo::SetEnv(L"PACKGO_DATA", _data);
    packgo::SetEnv(L"PACKGO_RUNTIME", _runtime);
    packgo::SetEnv(L"PACKGO_SCRIPTS", packgo::Join(_data, PACKGO_SCRIPTS_NAME));
    packgo::SetEnv(L"PACKGO_SITE", packgo::Join(_data, PACKGO_SITE_NAME));
    packgo::SetEnv(L"PACKGO_VERSION", PACKGO_VERSION_TEXT);


    packgo::EnsureRuntimePth(_runtime);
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
        L"  core\\main.py\n"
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
    if (_script.empty() || !packgo::FileExists(_script))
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
    if (!packgo::AcquireSingleInstance())
    {
        return 0;
    }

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

    PackGo app;
    if (!app.Init(NULL, true))
    {
        return 1;
    }
    std::wstring script = app.data_dir() + PACKGO_SCRIPT_PATH;
    return app.RunScript(script.c_str());
}
