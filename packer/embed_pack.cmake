# embed_pack.cmake - 把 packgo_pack.py 生成为 C++ 头文件 pack_code.h。

if(NOT EXISTS "${IN}")
	message(FATAL_ERROR "packer source not found: ${IN}")
endif()

include("${CMAKE_CURRENT_LIST_DIR}/embed_chunks.cmake")

file(READ "${IN}" PY_HEX HEX)
if(PY_HEX STREQUAL "")
	message(FATAL_ERROR "packer source is empty: ${IN}")
endif()

packgo_emit_hex("${OUT}" "kPackCore" "pack_core_source"
	"${PY_HEX}" "${IN}")
