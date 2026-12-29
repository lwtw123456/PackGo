// PackGoConfig.h - 部署布局配置：内容目录名、入口脚本与相对路径常量。

#ifndef _PACKGO_CONFIG_H_
#define _PACKGO_CONFIG_H_

#include <string>

namespace packgo
{
namespace layout
{

inline std::wstring DataDirName()
{
    return L"core";
}

inline std::wstring ScriptPath()
{
    return L"\\main.py";
}

inline std::wstring RuntimeName()
{
    return L".runtime";
}

inline std::wstring SiteName()
{
    return L"site-packages";
}

inline std::wstring ScriptsName()
{
    return L"Scripts";
}

inline std::wstring RuntimeExeName()
{
    return L"python.exe";
}

inline std::wstring VersionText()
{
    return L"PackGo 1.3.0";
}

}
}


#define PACKGO_DATA_DIR_NAME   (packgo::layout::DataDirName())


#define PACKGO_SCRIPT_PATH     (packgo::layout::ScriptPath())

#define PACKGO_RUNTIME_NAME    (packgo::layout::RuntimeName())

#define PACKGO_SITE_NAME       (packgo::layout::SiteName())

#define PACKGO_SCRIPTS_NAME    (packgo::layout::ScriptsName())


#define PACKGO_VERSION_TEXT    (packgo::layout::VersionText())


#define PACKGO_PATCH_SCRIPTS       1
#define PACKGO_RUNTIME_EXE_NAME    (packgo::layout::RuntimeExeName())


#endif
