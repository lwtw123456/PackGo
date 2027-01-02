// pyd_deps_native.h - 声明 .pyd 依赖分析的本地接口。

#pragma once

extern "C" char *pyd_deps_analyze(const char *utf8_path, const char *static_index);
extern "C" void pyd_deps_free(void *ptr);
