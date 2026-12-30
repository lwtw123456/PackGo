# CMakeLists.txt - 构建 PackGo.exe 启动器与 packgo_pack.exe 打包器，
# 把 bootstrap 与打包核心嵌入对应 exe，产物输出到 build/<arch>/bin。

cmake_minimum_required(VERSION 3.15)

project(PackGo LANGUAGES C CXX)

find_package(Python3 COMPONENTS Interpreter REQUIRED)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

option(PACKGO_CONSOLE "Build PackGo as a console application (debugging only)." OFF)

set(PACKGO_OUTPUT_NAME "PackGo" CACHE STRING "Output name of the launcher executable")

set(BOOTSTRAP_HEADER "${CMAKE_CURRENT_BINARY_DIR}/bootstrap_code.h")
set(QVM_HEADER "${CMAKE_CURRENT_BINARY_DIR}/qvm_code.h")

add_custom_command(
	OUTPUT ${BOOTSTRAP_HEADER}
	COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/tools/embed_bootstrap.py
		--out ${BOOTSTRAP_HEADER}
		${CMAKE_CURRENT_SOURCE_DIR}/bootstrap/packgo_entry.py
	DEPENDS
		${CMAKE_CURRENT_SOURCE_DIR}/bootstrap/packgo_entry.py
		${CMAKE_CURRENT_SOURCE_DIR}/tools/embed_bootstrap.py
	COMMENT "Embedding PackGo bootstrap")

add_custom_command(
	OUTPUT ${QVM_HEADER}
	COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/tools/build_qvm.py
		--lcc ${CMAKE_CURRENT_SOURCE_DIR}/third_party/q3vm/bin/win32/lcc.exe
		--q3asm ${CMAKE_CURRENT_SOURCE_DIR}/third_party/q3vm/bin/win32/q3asm.exe
		--source ${CMAKE_CURRENT_SOURCE_DIR}/qvm/packgo_guard.c
		--syscalls ${CMAKE_CURRENT_SOURCE_DIR}/qvm/packgo_guard_syscalls.asm
		--out ${QVM_HEADER}
		--work ${CMAKE_CURRENT_BINARY_DIR}/qvm
	DEPENDS
		${CMAKE_CURRENT_SOURCE_DIR}/qvm/packgo_guard.c
		${CMAKE_CURRENT_SOURCE_DIR}/qvm/packgo_guard_syscalls.asm
		${CMAKE_CURRENT_SOURCE_DIR}/tools/build_qvm.py
	COMMENT "Building embedded q3vm bytecode")

if(PACKGO_CONSOLE)
	add_executable(PackGo PackGo.cpp third_party/anti_debug.cpp third_party/q3vm/vm.c ${BOOTSTRAP_HEADER} ${QVM_HEADER})
	target_compile_definitions(PackGo PRIVATE PACKGO_CONSOLE)
else()
	add_executable(PackGo WIN32 PackGo.cpp third_party/anti_debug.cpp third_party/q3vm/vm.c ${BOOTSTRAP_HEADER} ${QVM_HEADER})
endif()

set_target_properties(PackGo PROPERTIES OUTPUT_NAME "${PACKGO_OUTPUT_NAME}")
target_include_directories(PackGo PRIVATE ${CMAKE_CURRENT_BINARY_DIR}
	${CMAKE_CURRENT_SOURCE_DIR}/third_party
	${CMAKE_CURRENT_SOURCE_DIR}/third_party/q3vm)

set(PACK_CORE_HEADER "${CMAKE_CURRENT_BINARY_DIR}/pack_code.h")
add_custom_command(
	OUTPUT ${PACK_CORE_HEADER}
	COMMAND ${CMAKE_COMMAND}
		-DIN=${CMAKE_CURRENT_SOURCE_DIR}/packer/packgo_pack.py
		-DOUT=${PACK_CORE_HEADER}
		-P ${CMAKE_CURRENT_SOURCE_DIR}/packer/embed_pack.cmake
	DEPENDS
		${CMAKE_CURRENT_SOURCE_DIR}/packer/packgo_pack.py
		${CMAKE_CURRENT_SOURCE_DIR}/packer/embed_pack.cmake
		${CMAKE_CURRENT_SOURCE_DIR}/packer/embed_chunks.cmake
	COMMENT "Embedding packer core")

add_executable(packgo_pack packer/packgo_pack.cpp packer/packgo_icon.cpp
	${PACK_CORE_HEADER})
target_include_directories(packgo_pack PRIVATE ${CMAKE_CURRENT_BINARY_DIR}
	${CMAKE_CURRENT_SOURCE_DIR}/third_party)

target_link_libraries(PackGo PRIVATE shell32 user32 ole32)
target_link_libraries(packgo_pack PRIVATE shell32 user32 advapi32)

if(CMAKE_GENERATOR MATCHES "Visual Studio")
	foreach(target PackGo packgo_pack)

		target_compile_options(${target} PRIVATE /utf-8 /W3 /EHsc)

		target_compile_options(${target} PRIVATE
			$<$<CONFIG:Release>:/O1>
			$<$<CONFIG:Release>:/GL>
			$<$<CONFIG:Release>:/Gy>
			$<$<CONFIG:Release>:/Gw>)

		target_compile_options(${target} PRIVATE
			$<$<CONFIG:Debug>:/MTd>
			$<$<CONFIG:Release>:/MT>
			$<$<CONFIG:MinSizeRel>:/MT>
			$<$<CONFIG:RelWithDebInfo>:/MT>
			)
		target_link_options(${target} PRIVATE /INCREMENTAL:NO /NODEFAULTLIB:MSVCRT
			$<$<CONFIG:Release>:/LTCG>
			$<$<CONFIG:Release>:/OPT:REF>
			$<$<CONFIG:Release>:/OPT:ICF>)
	endforeach()
else()

	target_compile_options(PackGo PRIVATE -Wall -Wextra)
	target_link_options(PackGo PRIVATE -static -s)
	target_compile_options(packgo_pack PRIVATE -Wall -Wextra)
	target_link_options(packgo_pack PRIVATE -static -s)
endif()

set(PACKGO_BIN_DIR "${CMAKE_BINARY_DIR}/bin")
foreach(config "" _DEBUG _RELEASE _MINSIZEREL _RELWITHDEBINFO)
	set_target_properties(PackGo PROPERTIES RUNTIME_OUTPUT_DIRECTORY${config}
		"${PACKGO_BIN_DIR}")
	set_target_properties(packgo_pack PROPERTIES RUNTIME_OUTPUT_DIRECTORY${config}
		"${PACKGO_BIN_DIR}")
endforeach()

if(NOT PACKGO_CONSOLE AND PACKGO_OUTPUT_NAME STREQUAL "PackGo")
	add_custom_command(TARGET PackGo POST_BUILD
		COMMAND ${CMAKE_COMMAND} -E make_directory "${PACKGO_BIN_DIR}"
		COMMENT "PackGo binaries are written to ${PACKGO_BIN_DIR}")
endif()
