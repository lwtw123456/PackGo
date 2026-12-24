// PackGo.h - 启动器路径/文件/环境工具函数的声明。

#ifndef _PACKGO_H_
#define _PACKGO_H_

#include <windows.h>
#include <string>
#include <vector>


namespace packgo
{

std::wstring ModulePath();

std::wstring DirName(const std::wstring &path);
std::wstring Join(const std::wstring &dir, const std::wstring &name);
std::wstring FullPath(const std::wstring &path);

bool FileExists(const std::wstring &path);
bool DirExists(const std::wstring &path);

std::wstring Utf8ToWide(const char *text);

void SetEnv(const wchar_t *name, const std::wstring &value);

}


class PackGo
{
public:
    PackGo();
    ~PackGo();


    bool Init(const wchar_t *data_dir = NULL, bool ui_errors = true);


    int RunScript(const wchar_t *script);

    const std::wstring &data_dir() const { return _data; }

protected:
    bool CheckEnviron(const wchar_t *data_dir);
    bool LoadPython();
    void Report();

protected:
    typedef int (*t_Py_Main)(int argc, wchar_t **argv);
    t_Py_Main _Py_Main;

protected:
    HINSTANCE _hDLL;
    bool _ui_errors;

    std::wstring _args;
    std::wstring _packgo;
    std::wstring _home;
    std::wstring _data;
    std::wstring _runtime;
    std::wstring _script;

    std::vector<std::wstring> _argv;
    std::vector<std::wstring> _py_argv;
    std::vector<wchar_t *> _py_args;
};

#endif
