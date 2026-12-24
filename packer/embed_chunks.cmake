# embed_chunks.cmake - 把文本分块生成为 C++ 字符串常量头文件，
# 避免 MSVC 单字符串字面量 16380 字符上限（C2026）。

function(packgo_emit_hex OUT VAR FUNC HEX SOURCE)
    string(LENGTH "${HEX}" TOTAL)
    if(TOTAL EQUAL 0)
        message(FATAL_ERROR "embedded source is empty: ${SOURCE}")
    endif()

    set(CHUNK_HEX 3000)
    set(OFFSET 0)
    set(INDEX 0)
    set(DECLS "")
    set(PARTS "")

    while(OFFSET LESS TOTAL)
        math(EXPR ROOM "${TOTAL} - ${OFFSET}")
        set(TAKE ${CHUNK_HEX})
        if(ROOM LESS TAKE)
            set(TAKE ${ROOM})
        endif()
        string(SUBSTRING "${HEX}" ${OFFSET} ${TAKE} PIECE_HEX)
        set(PIECE "")
        set(I 0)
        while(I LESS TAKE)
            string(SUBSTRING "${PIECE_HEX}" ${I} 2 BYTE_HEX)
            string(APPEND PIECE "\\x${BYTE_HEX}")
            math(EXPR I "${I} + 2")
        endwhile()
        string(APPEND DECLS
            "static const char ${VAR}_${INDEX}[] = \"${PIECE}\";\n")
        if(PARTS STREQUAL "")
            set(PARTS "std::string(${VAR}_${INDEX})")
        else()
            string(APPEND PARTS " + ${VAR}_${INDEX}")
        endif()
        math(EXPR OFFSET "${OFFSET} + ${TAKE}")
        math(EXPR INDEX "${INDEX} + 1")
    endwhile()

    file(WRITE "${OUT}"
        "// generated from ${SOURCE} - do not edit\n"
        "#pragma once\n"
        "#include <string>\n\n"
        "${DECLS}\n"
        "inline const char *${FUNC}()\n"
        "{\n"
        "    static const std::string joined =\n"
        "        ${PARTS};\n"
        "    return joined.c_str();\n"
        "}\n")
endfunction()

function(packgo_emit_source OUT VAR FUNC DELIM CONTENT SOURCE)
    string(LENGTH "${CONTENT}" TOTAL)
    if(TOTAL EQUAL 0)
        message(FATAL_ERROR "embedded source is empty: ${SOURCE}")
    endif()

    set(CHUNK_LIMIT 2000)
    set(OFFSET 0)
    set(INDEX 0)
    set(DECLS "")
    set(PARTS "")

    while(OFFSET LESS TOTAL)
        math(EXPR ROOM "${TOTAL} - ${OFFSET}")
        set(TAKE ${CHUNK_LIMIT})
        if(ROOM LESS TAKE)
            set(TAKE ${ROOM})
        endif()

        if(TAKE EQUAL CHUNK_LIMIT)

            while(TAKE GREATER 0)
                math(EXPR NEXT "${OFFSET} + ${TAKE}")
                if(NOT NEXT LESS TOTAL)
                    break()
                endif()
                string(SUBSTRING "${CONTENT}" ${NEXT} 1 NEXT_BYTE)
                if(NEXT_BYTE MATCHES "[\\x80-\\xBF]")
                    math(EXPR TAKE "${TAKE} - 1")
                else()
                    break()
                endif()
            endwhile()
            if(TAKE EQUAL 0)
                set(TAKE ${CHUNK_LIMIT})
            endif()
        endif()

        string(SUBSTRING "${CONTENT}" ${OFFSET} ${TAKE} PIECE)
        string(APPEND DECLS
            "static const char ${VAR}_${INDEX}[] = R\"${DELIM}(${PIECE})${DELIM}\";\n")
        if(PARTS STREQUAL "")
            set(PARTS "std::string(${VAR}_${INDEX})")
        else()
            string(APPEND PARTS " + ${VAR}_${INDEX}")
        endif()
        math(EXPR OFFSET "${OFFSET} + ${TAKE}")
        math(EXPR INDEX "${INDEX} + 1")
    endwhile()

    file(WRITE "${OUT}"
        "// generated from ${SOURCE} - do not edit\n"
        "#pragma once\n"
        "#include <string>\n\n"
        "${DECLS}\n"
        "inline const char *${FUNC}()\n"
        "{\n"
        "    static const std::string joined =\n"
        "        ${PARTS};\n"
        "    return joined.c_str();\n"
        "}\n")
endfunction()
