// packgo_icon.h - 图标资源替换接口声明。

#ifndef PACKGO_ICON_H
#define PACKGO_ICON_H

#include <stddef.h>
#include <wchar.h>


int packgo_set_icon(const wchar_t *exe_path,
                    const wchar_t *icon_path,
                    wchar_t *error,
                    size_t error_capacity);

#endif
