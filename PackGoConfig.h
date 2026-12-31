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
    return L"PackGo 1.5.4";
}

inline std::wstring CodePath()
{
    return L"\\.packgo\\code.pak";
}

inline std::wstring CodeDirName()
{
    return L".packgo";
}

inline std::wstring CodeFileName()
{
    return L"code.pak";
}

}

namespace security
{
#pragma section(".text$a", read)
__declspec(allocate(".text$a")) const char kProtectionNoticeAsciiText[] =
    "This program contains encrypted code protected by technical protection measures. The code is decrypted only at runtime and loaded into memory for execution. Any decompilation, disassembly, decryption, or circumvention of these technical protection measures without written authorization is prohibited, including AI-assisted or automated analysis.\n"
    "These technical measures are protected by Articles 49 and 53 of the Copyright Law and Section 1201 of the DMCA. For licensing inquiries, please contact the rights holder through the channels published by the rights holder.";
#pragma section(".text$b", read)
__declspec(allocate(".text$b")) const char kProtectionNoticeText[] =
    u8"本程序包含受技术保护措施保护的加密代码，仅在运行时解密并在内存中加载执行。未经书面授权的反编译、反汇编、解密及绕过技术保护措施均被禁止，AI 辅助或自动化分析同样适用。\n"
    u8"上述技术措施受《著作权法》第四十九条、第五十三条及 DMCA §1201 保护。授权事宜请通过权利人公布的渠道联系。";

inline const char *ProtectionNotice()
{
    return kProtectionNoticeText;
}

inline const char *ProtectionNoticeAscii()
{
    return kProtectionNoticeAsciiText;
}

}

}


#define PACKGO_DATA_DIR_NAME   (packgo::layout::DataDirName())


#define PACKGO_SCRIPT_PATH     (packgo::layout::ScriptPath())


#define PACKGO_RUNTIME_NAME    (packgo::layout::RuntimeName())


#define PACKGO_SITE_NAME       (packgo::layout::SiteName())


#define PACKGO_SCRIPTS_NAME    (packgo::layout::ScriptsName())


#define PACKGO_VERSION_TEXT    (packgo::layout::VersionText())


#define PACKGO_CODE_PATH       (packgo::layout::CodePath())

#define PACKGO_CODE_DIR_NAME   (packgo::layout::CodeDirName())

#define PACKGO_PROTECTION_NOTICE (packgo::security::ProtectionNotice())

#define PACKGO_PROTECTION_NOTICE_ASCII (packgo::security::ProtectionNoticeAscii())


#define PACKGO_PATCH_SCRIPTS       1
#define PACKGO_RUNTIME_EXE_NAME    (packgo::layout::RuntimeExeName())


#endif
