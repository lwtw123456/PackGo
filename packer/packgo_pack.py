# packgo_pack.py - 打包核心：解析 import 依赖、复制运行时与第三方库、裁剪并生成 PackGo 输出目录。

import argparse
import ast
import base64
import csv
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import glob
import io
import json
import os
import platform
import posixpath
import re
import shutil
import site
import stat
import struct
import subprocess
import sys
import sysconfig
import tokenize
import zipfile
import zlib

RUNTIME_EXTENSION_TRIGGERS = {
    "asyncio": ("_asyncio", "_overlapped", "select"),
    "multiprocessing": ("_multiprocessing", "_winapi", "_ctypes"),
    "tkinter": ("_tkinter",),
    "ctypes": ("_ctypes",),
    "xml": ("pyexpat", "_elementtree"),
}

SKIP_LIB_TOP = {"site-packages", "test", "tests", "idlelib", "turtledemo",
                "ensurepip", "venv", "__pycache__"}

TCL_SKIP_TOP = {"tix8.4.3", "nmake", "dde1.4", "reg1.3", "registry1.3"}
TCL_SKIP_ANY = {"demos", "msgs", "tzdata", "images", "http1.0", "opt0.4"}
TCL_SKIP_SUFFIXES = (".lib", ".sh", ".h", ".c", ".in", ".pc")


def _skip_tcl_file(name):
    return name.lower().endswith(TCL_SKIP_SUFFIXES)


def _apply_icon(exe, icon, helper):
    if not helper:
        if icon is None:
            return
        raise RuntimeError("packgo_pack.exe not found for --icon")
    if not os.path.isfile(helper):
        raise RuntimeError("packgo_pack.exe not found for --icon: %s" % helper)
    command = [helper, "--set-icon", exe]
    if icon is not None:
        command.append(icon)
    try:
        completed = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False)
    except OSError as exc:
        raise RuntimeError("cannot run icon helper: %s" % exc)
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        if not detail:
            detail = completed.stdout.decode("utf-8", "replace").strip()
        if not detail:
            detail = "helper exited with code %d" % completed.returncode
        raise RuntimeError("icon update failed: %s" % detail)


def _set_marker(exe, helper, option):
    if not helper or not os.path.isfile(helper):
        raise RuntimeError("packgo_pack.exe not found for --%s" % option)
    command = [helper, "--set-%s" % option, exe]
    try:
        completed = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False)
    except OSError as exc:
        raise RuntimeError("cannot run %s helper: %s" % (option, exc))
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        if not detail:
            detail = completed.stdout.decode("utf-8", "replace").strip()
        if not detail:
            detail = "helper exited with code %d" % completed.returncode
        raise RuntimeError("%s update failed: %s" % (option, detail))


def _version_key(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _version_text(name, value):
    if not isinstance(value, str):
        raise ValueError("%s must be a string" % name)
    if "\x00" in value:
        raise ValueError("%s must not contain NUL" % name)
    try:
        value.encode("utf-16le")
    except UnicodeEncodeError:
        raise ValueError("%s contains invalid Unicode" % name)
    return value


def _version_quad(name, value):
    if isinstance(value, str):
        text = value.strip()
        parts = text.split(".")
        if not text or len(parts) > 4 or any(
                not part.isdigit() for part in parts):
            raise ValueError("%s must be 1-4 dot-separated integers" % name)
        numbers = [int(part, 10) for part in parts]
    elif isinstance(value, (list, tuple)):
        if not 1 <= len(value) <= 4:
            raise ValueError("%s must contain 1-4 numbers" % name)
        numbers = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, int):
                raise ValueError("%s must contain integers" % name)
            numbers.append(item)
    else:
        raise ValueError("%s must be a version string or number list" % name)
    for number in numbers:
        if number < 0 or number > 0xFFFF:
            raise ValueError("%s values must be between 0 and 65535" % name)
    numbers.extend([0] * (4 - len(numbers)))
    return tuple(numbers), ".".join(str(number) for number in numbers)


def _version_uint(name, value, maximum=0xFFFFFFFF):
    if isinstance(value, bool):
        raise ValueError("%s must be an integer" % name)
    if isinstance(value, int):
        number = value
    elif isinstance(value, str):
        text = value.strip()
        try:
            number = int(text, 16) if text.lower().startswith("0x") else int(text, 10)
        except ValueError:
            raise ValueError("%s must be an integer" % name)
    else:
        raise ValueError("%s must be an integer" % name)
    if number < 0 or number > maximum:
        raise ValueError("%s must be between 0 and %d" % (name, maximum))
    return number


def _version_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key: %s" % key)
        result[key] = value
    return result


_VERSION_STRING_ORDER = (
    ("companyname", "CompanyName"),
    ("filedescription", "FileDescription"),
    ("internalname", "InternalName"),
    ("legalcopyright", "LegalCopyright"),
    ("legaltrademarks", "LegalTrademarks"),
    ("originalfilename", "OriginalFilename"),
    ("privatebuild", "PrivateBuild"),
    ("productname", "ProductName"),
    ("specialbuild", "SpecialBuild"),
    ("comments", "Comments"),
)

_VERSION_NUMERIC_FIELDS = (
    ("fileflagsmask", "FileFlagsMask", 0xFFFFFFFF, 0x3F),
    ("fileflags", "FileFlags", 0xFFFFFFFF, 0),
    ("fileos", "FileOS", 0xFFFFFFFF, 0x00040004),
    ("filetype", "FileType", 0xFFFFFFFF, 1),
    ("filesubtype", "FileSubtype", 0xFFFFFFFF, 0),
    ("language", "Language", 0xFFFF, 0x0409),
    ("codepage", "CodePage", 0xFFFF, 0x04B0),
)

_VERSION_ALLOWED = {
    "fileversion", "productversion", "strings",
} | {item[0] for item in _VERSION_STRING_ORDER} | {
    item[0] for item in _VERSION_NUMERIC_FIELDS}


def _load_version_info(path):
    with open(path, "r", encoding="utf-8-sig") as handle:
        try:
            raw = json.load(handle, object_pairs_hook=_version_pairs)
        except json.JSONDecodeError as exc:
            raise ValueError("invalid JSON: %s" % exc)
    if not isinstance(raw, dict):
        raise ValueError("version info JSON must be an object")
    fields = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise ValueError("version info field names must be strings")
        norm = _version_key(key)
        if norm in fields:
            raise ValueError("duplicate version info field: %s" % key)
        if norm not in _VERSION_ALLOWED:
            raise ValueError("unknown version info field: %s" % key)
        fields[norm] = (key, value)

    if "fileversion" in fields:
        file_version, file_text = _version_quad(
            "FileVersion", fields["fileversion"][1])
    else:
        file_version, file_text = (0, 0, 0, 0), None
    if "productversion" in fields:
        product_version, product_text = _version_quad(
            "ProductVersion", fields["productversion"][1])
    elif file_text is not None:
        product_version, product_text = file_version, file_text
    else:
        product_version, product_text = (0, 0, 0, 0), None

    strings = {}
    for norm, canonical in _VERSION_STRING_ORDER:
        if norm in fields:
            strings[canonical] = _version_text(
                canonical, fields[norm][1])
    ordered = {}
    for norm, canonical in _VERSION_STRING_ORDER:
        if canonical in strings:
            ordered[canonical] = strings[canonical]
        if norm == "companyname" and file_text is not None:
            ordered["FileVersion"] = file_text
        if norm == "productname" and product_text is not None:
            ordered["ProductVersion"] = product_text

    if "strings" in fields:
        extra = fields["strings"][1]
        if not isinstance(extra, dict):
            raise ValueError("Strings must be an object")
        seen = {_version_key(key) for key in ordered}
        for key, value in extra.items():
            if not isinstance(key, str):
                raise ValueError("Strings field names must be strings")
            norm = _version_key(key)
            if not norm:
                raise ValueError("Strings field names must not be empty")
            if norm in seen:
                raise ValueError("duplicate version info field: %s" % key)
            try:
                key.encode("utf-16le")
            except UnicodeEncodeError:
                raise ValueError("Strings field name contains invalid Unicode")
            text = _version_text("Strings.%s" % key, value)
            seen.add(norm)
            ordered[key] = text

    result = {
        "file_version": file_version,
        "product_version": product_version,
        "strings": list(ordered.items()),
    }
    for norm, canonical, maximum, default in _VERSION_NUMERIC_FIELDS:
        if norm in fields:
            result[norm] = _version_uint(
                canonical, fields[norm][1], maximum)
        else:
            result[norm] = default
    _build_version_info_resource(result)
    return result


def _version_block(key, wtype=0, value=b"", value_length=0, children=()):
    block = bytearray(struct.pack("<HHH", 0, value_length, wtype))
    block += key.encode("utf-16le") + b"\x00\x00"
    block += b"\x00" * ((-len(block)) & 3)
    block += value
    for child in children:
        block += b"\x00" * ((-len(block)) & 3)
        block += child
    if len(block) > 0xFFFF:
        raise ValueError("version info resource is too large")
    struct.pack_into("<H", block, 0, len(block))
    return bytes(block)


def _build_version_info_resource(info):
    file_version = info["file_version"]
    product_version = info["product_version"]
    fixed = struct.pack(
        "<13I", 0xFEEF04BD, 0x00010000,
        (file_version[0] << 16) | file_version[1],
        (file_version[2] << 16) | file_version[3],
        (product_version[0] << 16) | product_version[1],
        (product_version[2] << 16) | product_version[3],
        info["fileflagsmask"], info["fileflags"], info["fileos"],
        info["filetype"], info["filesubtype"], 0, 0)
    children = []
    string_blocks = []
    for key, value in info["strings"]:
        encoded = value.encode("utf-16le") + b"\x00\x00"
        string_blocks.append(_version_block(
            key, wtype=1, value=encoded, value_length=len(encoded) // 2))
    if string_blocks:
        table_key = "%04X%04X" % (info["language"], info["codepage"])
        table = _version_block(table_key, wtype=1, children=string_blocks)
        children.append(_version_block(
            "StringFileInfo", wtype=1, children=(table,)))
    translation = _version_block(
        "Translation", wtype=0,
        value=struct.pack("<HH", info["language"], info["codepage"]),
        value_length=4)
    children.append(_version_block(
        "VarFileInfo", wtype=1, children=(translation,)))
    return _version_block(
        "VS_VERSION_INFO", wtype=0, value=fixed,
        value_length=len(fixed), children=children)


def _apply_version_info(exe, info, helper):
    if not helper or not os.path.isfile(helper):
        raise RuntimeError("packgo_pack.exe not found for --version-info")
    blob = _build_version_info_resource(info)
    command = [helper, "--set-version-info", exe, str(info["language"])]
    try:
        completed = subprocess.run(
            command, input=blob, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False)
    except OSError as exc:
        raise RuntimeError("cannot run version info helper: %s" % exc)
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        if not detail:
            detail = completed.stdout.decode("utf-8", "replace").strip()
        if not detail:
            detail = "helper exited with code %d" % completed.returncode
        raise RuntimeError("version info update failed: %s" % detail)


STRIP_TEST_DIRS = {"tests", "test", "testdata", "test_data", "tests_data",
                   "__tests__"}
STRIP_DEV_DIRS = {"include", "headers", "docs", "examples", "samples",
                  "demos", "benchmarks"}
STRIP_DEV_SUFFIXES = (".lib", ".exp", ".pdb")


def strip_payload(rel):
    parts = [p for p in rel.replace("\\", "/").split("/") if p]
    for part in parts[:-1]:
        lower = part.lower()
        if lower.endswith(".dist-info"):
            return True
        if lower in STRIP_TEST_DIRS or lower in STRIP_DEV_DIRS:
            return True
    return bool(parts) and parts[-1].lower().endswith(STRIP_DEV_SUFFIXES)


def _is_dist_info(rel):
    top = rel.replace("\\", "/").split("/", 1)[0]
    return top.endswith(".dist-info")


PYQT5_DIST_NAMES = {"pyqt5", "pyqt5-qt5", "pyqt5-sip"}
PYQT5_QML_MODULES = {"QtQml", "QtQuick", "QtQuickWidgets", "QtQuick3D",
                     "QtQuickControls2", "QtQuickLayouts", "QtQuickParticles",
                     "QtQuickShapes", "QtQuickTimeline"}
PYQT6_DIST_NAMES = {"pyqt6", "pyqt6-qt6", "pyqt6-sip", "pyqt6-charts",
                    "pyqt6-charts-qt6", "pyqt6-webengine", "pyqt6-webengine-qt6"}
PYQT6_QML_MODULES = {"QtQml", "QtQuick", "QtQuickWidgets", "QtQuick3D",
                     "QtQuickControls2", "QtQuickLayouts", "QtQuickParticles",
                     "QtQuickShapes", "QtQuickTimeline", "QtQuickTest"}
PYQT6_QML_EXTRA = {
    "QtCharts": "QtCharts",
    "QtMultimedia": "QtMultimedia",
    "QtMultimediaWidgets": "QtMultimedia",
    "QtPositioning": "QtPositioning",
    "QtQuick3D": "QtQuick3D",
    "QtRemoteObjects": "QtRemoteObjects",
    "QtSensors": "QtSensors",
    "QtTextToSpeech": "QtTextToSpeech",
    "QtWebChannel": "QtWebChannel",
    "QtWebSockets": "QtWebSockets",
}
NICEGUI_DIST_NAMES = {"nicegui"}
OPENCV_DIST_NAMES = {
    "opencv-python", "opencv-python-headless",
    "opencv-contrib-python", "opencv-contrib-python-headless",
}
ONNXRUNTIME_DIST_NAMES = {
    "onnxruntime", "onnxruntime-gpu", "onnxruntime-directml",
    "onnxruntime-openvino", "onnxruntime-cann",
}
SCIPY_DIST_NAMES = {"scipy"}
PYWIN32_DIST_NAMES = {"pywin32"}
ONNX_PROVIDER_FILES = {
    "CUDAExecutionProvider": "onnxruntime_providers_cuda.dll",
    "TensorrtExecutionProvider": "onnxruntime_providers_tensorrt.dll",
    "DmlExecutionProvider": "onnxruntime_providers_dml.dll",
    "OpenVINOExecutionProvider": "onnxruntime_providers_openvino.dll",
    "ROCMExecutionProvider": "onnxruntime_providers_rocm.dll",
    "MIGraphXExecutionProvider": "onnxruntime_providers_migraphx.dll",
    "QNNExecutionProvider": "onnxruntime_providers_qnn.dll",
    "VSINPUExecutionProvider": "onnxruntime_providers_vsinpu.dll",
    "CoreMLExecutionProvider": "onnxruntime_providers_coreml.dll",
}
NICEGUI_OPTIONAL_ELEMENTS = {
    "aggrid", "anywidget", "codemirror", "echart", "joystick",
    "json_editor", "leaflet", "mermaid", "plotly", "scene",
    "sortable", "uplot", "xterm",
}


def resolve_qml_module(qml_dir, module):
    rel = module.replace(".", "/")
    parts = rel.split("/")
    candidates = [rel]
    if len(parts) > 1:
        candidates.append("/".join(parts[:-1] + [parts[-1] + ".2"]))
    candidates.append(parts[0] + ".2")
    for candidate in candidates:
        base = os.path.join(qml_dir, *candidate.split("/"))
        if os.path.isfile(os.path.join(base, "qmldir")):
            return candidate
    return None


def qml_allowed_path(sub, plan):
    sub = sub.replace("\\", "/")
    for root in plan.get("qml_bare", ()):
        if sub == root:
            return True
        if sub.startswith(root + "/") and "/" not in sub[len(root) + 1:]:
            return True
    for root in plan.get("qml_roots", ()):
        if sub == root or sub.startswith(root + "/"):
            return True
    return False


def is_pyqt5_dist(dist):
    return norm_dist(dist.name) in PYQT5_DIST_NAMES


def is_pyqt6_dist(dist):
    return norm_dist(dist.name) in PYQT6_DIST_NAMES


def is_nicegui_dist(dist):
    return norm_dist(dist.name) in NICEGUI_DIST_NAMES


def pe_imports(path):
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return set()
    if len(data) < 0x40 or data[:2] != b"MZ":
        return set()
    try:
        pe = struct.unpack_from("<I", data, 0x3c)[0]
        if pe + 24 > len(data) or data[pe:pe + 4] != b"PE\0\0":
            return set()
        coff = pe + 4
        num_sections = struct.unpack_from("<H", data, coff + 2)[0]
        opt_size = struct.unpack_from("<H", data, coff + 16)[0]
        opt = coff + 20
        magic = struct.unpack_from("<H", data, opt)[0]
        if magic == 0x20b:
            directories = opt + 112
        elif magic == 0x10b:
            directories = opt + 96
        else:
            return set()
        import_rva = struct.unpack_from("<I", data, directories + 8)[0]
        if not import_rva:
            return set()

        sections = []
        section = opt + opt_size
        for _ in range(num_sections):
            if section + 40 > len(data):
                break
            virtual_size, virtual_addr, raw_size, raw_ptr = struct.unpack_from(
                "<IIII", data, section + 8)
            sections.append((virtual_addr, max(virtual_size, raw_size), raw_ptr))
            section += 40

        def offset(rva):
            for virtual_addr, size, raw_ptr in sections:
                if virtual_addr <= rva < virtual_addr + size:
                    return raw_ptr + (rva - virtual_addr)
            return None

        names = set()
        entry = offset(import_rva)
        if entry is None:
            return names
        while entry + 20 <= len(data):
            original, _stamp, _chain, name_rva, _thunk = struct.unpack_from(
                "<IIIII", data, entry)
            if not (original or name_rva or _thunk):
                break
            name_offset = offset(name_rva) if name_rva else None
            if name_offset is None:
                break
            end = data.find(b"\0", name_offset)
            if end < 0:
                break
            name = data[name_offset:end].decode("ascii", "ignore").lower()
            if name:
                names.add(name)
            entry += 20
        return names
    except (struct.error, ValueError):
        return set()


def pyd_module_refs(path, prefix):
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return set()
    pattern = re.escape(prefix.encode()) + rb"\.([A-Za-z_][A-Za-z0-9_]*)"
    return {match.group(1).decode("ascii") for match in re.finditer(pattern, data)}


def pyqt5_stub_imports(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            tree = ast.parse(handle.read(), filename=path)
    except (OSError, SyntaxError):
        return None
    deps = set()
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            break
        if isinstance(node, ast.ImportFrom):
            if node.module == "PyQt5":
                for alias in node.names:
                    deps.add(alias.name)
            elif node.module and node.module.startswith("PyQt5."):
                deps.add(node.module.split(".", 1)[1].split(".")[0])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("PyQt5."):
                    deps.add(alias.name.split(".", 1)[1].split(".")[0])
    return deps


def build_pyqt5_plan(env, used_modules):
    dist = env.by_name.get("pyqt5")
    if dist is None:
        return {"full": True, "reason": "PyQt5 distribution not found"}
    root = os.path.join(dist.site_root, "PyQt5")
    qt_root = os.path.join(root, "Qt5")
    if not os.path.isdir(root) or not os.path.isdir(qt_root):
        return {"full": True, "reason": "PyQt5/Qt5 not found"}

    bases = set()
    for dotted in used_modules:
        if dotted == "PyQt5":
            bases.add("")
        elif dotted.startswith("PyQt5."):
            bases.add(dotted.split(".", 1)[1].split(".")[0])
    bases.discard("")
    if not bases:
        return {"full": True, "reason": "only PyQt5 was imported"}
    qml = any(base in PYQT5_QML_MODULES for base in bases)

    available = {name[:-4] for name in os.listdir(root)
                 if name.lower().endswith(".pyd")}
    qml_roots = set()
    qml_bare = set()
    if qml:
        qml_dir = os.path.join(qt_root, "qml")
        qml_bare.add("QtQuick.2")
        if os.path.isdir(os.path.join(qml_dir, "QtQml")):
            qml_roots.add("QtQml")
        for module in scan_qml_imports(env.script_dir):
            resolved = resolve_qml_module(qml_dir, module)
            if module == "QtQuick":
                qml_bare.add("QtQuick.2")
                continue
            if module == "QtQuick.Controls" or module.startswith("QtQuick.Controls."):
                qml_bare.add("QtQuick/Controls.2")
                for extra in ("QtQuick/Templates.2", "QtQuick/Window.2",
                              "QtQuick/Controls.2/Fusion"):
                    if os.path.isdir(os.path.join(qml_dir, *extra.split("/"))):
                        qml_roots.add(extra)
                continue
            if resolved:
                qml_roots.add(resolved)
        if "QtQuick" in bases or "QtQuickWidgets" in bases:
            qml_bare.add("QtQuick.2")
        for base in bases:
            if base == "QtQuick3D":
                qml_roots.add("QtQuick3D")

    roots = set()
    sip = True
    uic = False
    tools = False
    for base in bases:
        if base == "uic":
            uic = True
            roots.update({"QtCore", "QtGui", "QtWidgets"})
        elif base == "sip":
            sip = True
        elif base in ("pyrcc_main", "pylupdate_main"):
            tools = True
            roots.add("QtCore")
        elif base in available:
            roots.add(base)
        else:
            return {"full": True, "reason": "unsupported PyQt5 module: " + base}

    selected = set()
    queue = list(roots)
    while queue:
        tail = queue.pop(0)
        if tail in selected:
            continue
        pyd_path = os.path.join(root, tail + ".pyd")
        if not os.path.isfile(pyd_path):
            continue
        selected.add(tail)
        deps = pyqt5_stub_imports(os.path.join(root, tail + ".pyi"))
        if deps is None:
            if tail not in ("Qt", "pyrcc", "pylupdate"):
                return {"full": True,
                        "reason": "missing PyQt5 stub for " + tail}
            continue
        for dep in deps:
            if dep == "sip":
                sip = True
            elif dep in available and dep not in selected:
                queue.append(dep)
        for dep in pyd_module_refs(pyd_path, "PyQt5"):
            if dep == "sip":
                sip = True
            elif dep in available and dep not in selected:
                queue.append(dep)

    pyd_files = {tail + ".pyd" for tail in selected}
    if sip:
        for name in os.listdir(root):
            if name.lower().startswith("sip.") and name.lower().endswith(".pyd"):
                pyd_files.add(name)

    qt_bin = os.path.join(qt_root, "bin")
    qt_libs = {}
    if os.path.isdir(qt_bin):
        for name in os.listdir(qt_bin):
            if name.lower().endswith(".dll"):
                qt_libs[name.lower()] = name

    dll_queue = []
    for name in pyd_files:
        for dep in pe_imports(os.path.join(root, name)):
            if dep in qt_libs:
                dll_queue.append(qt_libs[dep])

    plugins = set()

    def add_plugin(rel):
        source = os.path.join(qt_root, "plugins", *rel.split("/"))
        if os.path.isfile(source):
            plugins.add(rel)

    def add_plugin_dir(rel):
        source = os.path.join(qt_root, "plugins", rel)
        if os.path.isdir(source):
            for name in os.listdir(source):
                if name.lower().endswith(".dll"):
                    add_plugin(rel + "/" + name)

    if "QtGui" in selected or "QtWidgets" in selected:
        add_plugin("platforms/qwindows.dll")
        add_plugin("imageformats/qico.dll")
        add_plugin("imageformats/qjpeg.dll")
        add_plugin("imageformats/qsvg.dll")
    if "QtWidgets" in selected:
        add_plugin("styles/qwindowsvistastyle.dll")
    if "QtSvg" in selected:
        add_plugin("imageformats/qsvg.dll")
        add_plugin("iconengines/qsvgicon.dll")
    if "QtNetwork" in selected:
        add_plugin("bearer/qgenericbearer.dll")
    if "QtPrintSupport" in selected:
        add_plugin("printsupport/windowsprintersupport.dll")
    if "QtSql" in selected:
        add_plugin("sqldrivers/qsqlite.dll")
    if "QtMultimedia" in selected or "QtMultimediaWidgets" in selected:
        add_plugin_dir("audio")
        add_plugin_dir("mediaservice")
    if "QtSensors" in selected:
        add_plugin_dir("sensors")
        add_plugin_dir("sensorgestures")
    if "QtPositioning" in selected:
        add_plugin_dir("position")
    if "QtLocation" in selected:
        add_plugin_dir("geoservices")
    if "QtTextToSpeech" in selected:
        add_plugin_dir("texttospeech")

    for rel in sorted(plugins):
        source = os.path.join(qt_root, "plugins", *rel.split("/"))
        for dep in pe_imports(source):
            if dep in qt_libs:
                dll_queue.append(qt_libs[dep])

    if "QtNetwork" in selected:
        for name in qt_libs.values():
            lower = name.lower()
            if lower.startswith("libssl") or lower.startswith("libcrypto"):
                dll_queue.append(name)

    if qml:
        qml_dir = os.path.join(qt_root, "qml")
        for rel_root in sorted(qml_bare):
            base = os.path.join(qml_dir, *rel_root.split("/"))
            if not os.path.isdir(base):
                continue
            for name in os.listdir(base):
                path = os.path.join(base, name)
                if not name.lower().endswith(".dll") or not os.path.isfile(path):
                    continue
                for dep in pe_imports(path):
                    if dep in qt_libs:
                        dll_queue.append(qt_libs[dep])
        for rel_root in sorted(qml_roots, key=lambda item: (len(item), item)):
            base = os.path.join(qml_dir, *rel_root.split("/"))
            if not os.path.isdir(base):
                continue
            for current, _dirs, files in os.walk(base):
                for name in files:
                    if not name.lower().endswith(".dll"):
                        continue
                    for dep in pe_imports(os.path.join(current, name)):
                        if dep in qt_libs:
                            dll_queue.append(qt_libs[dep])

    qt_dlls = set()
    seen = set()
    while dll_queue:
        name = dll_queue.pop(0)
        lower = name.lower()
        if lower in seen or lower not in qt_libs:
            continue
        seen.add(lower)
        actual = qt_libs[lower]
        qt_dlls.add(actual)
        for dep in pe_imports(os.path.join(qt_bin, actual)):
            if dep in qt_libs:
                dll_queue.append(qt_libs[dep])

    if any(tail.startswith("Qt") for tail in selected) and not qt_dlls:
        return {"full": True, "reason": "Qt DLL import scan failed"}

    log("  + pyqt5-minimal: %s -> %d pyd, %d Qt DLLs, %d plugins" % (
        ", ".join(sorted(bases)), len(pyd_files), len(qt_dlls), len(plugins)))
    return {
        "full": False,
        "pyd_files": pyd_files,
        "qt_dlls": qt_dlls,
        "plugins": plugins,
        "qml_roots": qml_roots,
        "qml_bare": qml_bare,
        "uic": uic,
        "tools": tools,
    }


def pyqt6_stub_imports(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            tree = ast.parse(handle.read(), filename=path)
    except (OSError, SyntaxError):
        return None
    deps = set()
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            break
        if isinstance(node, ast.ImportFrom):
            if node.module == "PyQt6":
                for alias in node.names:
                    deps.add(alias.name)
            elif node.module and node.module.startswith("PyQt6."):
                deps.add(node.module.split(".", 1)[1].split(".")[0])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("PyQt6."):
                    deps.add(alias.name.split(".", 1)[1].split(".")[0])
    return deps


def build_pyqt6_plan(env, used_modules):
    dist = None
    for candidate in env.dists:
        if norm_dist(candidate.name) == "pyqt6":
            dist = candidate
            break
    if dist is None:
        return {"full": True, "reason": "PyQt6 distribution not found"}
    root = os.path.join(dist.site_root, "PyQt6")
    qt_root = os.path.join(root, "Qt6")
    if not os.path.isdir(root) or not os.path.isdir(qt_root):
        return {"full": True, "reason": "PyQt6/Qt6 not found"}

    bases = set()
    for dotted in used_modules:
        if dotted == "PyQt6":
            bases.add("")
        elif dotted.startswith("PyQt6."):
            bases.add(dotted.split(".", 1)[1].split(".")[0])
    bases.discard("")
    if not bases:
        return {"full": True, "reason": "only PyQt6 was imported"}
    if any(base in ("QtWebEngineCore", "QtWebEngineWidgets", "QtWebEngineQuick")
           for base in bases):
        return {"full": True,
                "reason": "QtWebEngine needs the full Qt6 payload"}
    qml = any(base in PYQT6_QML_MODULES for base in bases)

    available = {name[:-4] for name in os.listdir(root)
                 if name.lower().endswith(".pyd")}
    roots = set()
    uic = False
    sip = True
    for base in bases:
        if base == "uic":
            uic = True
            roots.update({"QtCore", "QtGui", "QtWidgets"})
        elif base == "sip":
            sip = True
        elif base in available:
            roots.add(base)
        else:
            return {"full": True, "reason": "unsupported PyQt6 module: " + base}
    if roots:
        roots.add("QtCore")

    selected = set()
    queue = list(roots)
    while queue:
        tail = queue.pop(0)
        if tail in selected:
            continue
        pyd_path = os.path.join(root, tail + ".pyd")
        if not os.path.isfile(pyd_path):
            continue
        selected.add(tail)
        deps = pyqt6_stub_imports(os.path.join(root, tail + ".pyi"))
        if deps is None:
            return {"full": True, "reason": "missing PyQt6 stub for " + tail}
        for dep in deps:
            if dep == "sip":
                sip = True
            elif dep in available and dep not in selected:
                queue.append(dep)
        for dep in pyd_module_refs(pyd_path, "PyQt6"):
            if dep == "sip":
                sip = True
            elif dep in available and dep not in selected:
                queue.append(dep)

    pyd_files = {tail + ".pyd" for tail in selected}
    if sip:
        for name in os.listdir(root):
            lower = name.lower()
            if lower.startswith("sip.") and lower.endswith(".pyd"):
                pyd_files.add(name)

    qml_roots = set()
    qml_bare = set()
    if qml:
        qml_dir = os.path.join(qt_root, "qml")
        qml_bare.add("QtQuick")
        if os.path.isdir(os.path.join(qml_dir, "QtQml")):
            qml_roots.add("QtQml")

        def add_qml_module(rel):
            if os.path.isdir(os.path.join(qml_dir, *rel.split("/"))):
                qml_roots.add(rel)

        for base in bases:
            extra = PYQT6_QML_EXTRA.get(base)
            if extra:
                add_qml_module(extra)
        for module in scan_qml_imports(env.script_dir):
            resolved = resolve_qml_module(qml_dir, module)
            if module == "QtQuick":
                qml_bare.add("QtQuick")
                continue
            if module == "QtQuick.Controls" or module.startswith("QtQuick.Controls."):
                qml_bare.add("QtQuick/Controls")
                for extra in ("QtQuick/Controls/Basic", "QtQuick/Controls/Windows",
                              "QtQuick/Controls/Fusion", "QtQuick/Controls/impl",
                              "QtQuick/Templates", "QtQuick/Window",
                              "QtQuick/NativeStyle"):
                    if os.path.isdir(os.path.join(qml_dir, *extra.split("/"))):
                        qml_roots.add(extra)
                if module != "QtQuick.Controls":
                    qml_roots.add(module.replace(".", "/"))
                continue
            if resolved:
                qml_roots.add(resolved)

    qt_bin = os.path.join(qt_root, "bin")
    qt_libs = {}
    if os.path.isdir(qt_bin):
        for name in os.listdir(qt_bin):
            if name.lower().endswith(".dll"):
                qt_libs[name.lower()] = name

    dll_queue = []
    for name in pyd_files:
        for dep in pe_imports(os.path.join(root, name)):
            if dep in qt_libs:
                dll_queue.append(qt_libs[dep])

    plugins = set()

    def add_plugin(rel):
        source = os.path.join(qt_root, "plugins", *rel.split("/"))
        if os.path.isfile(source):
            plugins.add(rel)

    def add_plugin_dir(rel):
        source = os.path.join(qt_root, "plugins", rel)
        if os.path.isdir(source):
            for name in os.listdir(source):
                if name.lower().endswith(".dll"):
                    add_plugin(rel + "/" + name)

    if "QtGui" in selected or "QtWidgets" in selected:
        add_plugin("platforms/qwindows.dll")
        add_plugin("imageformats/qico.dll")
        add_plugin("imageformats/qjpeg.dll")
    if "QtWidgets" in selected:
        add_plugin("styles/qmodernwindowsstyle.dll")
    if "QtSvg" in selected or "QtSvgWidgets" in selected:
        add_plugin("imageformats/qsvg.dll")
        add_plugin("iconengines/qsvgicon.dll")
    if "QtNetwork" in selected:
        add_plugin("tls/qschannelbackend.dll")
        add_plugin("networkinformation/qnetworklistmanager.dll")
    if "QtPrintSupport" in selected:
        add_plugin("printsupport/windowsprintersupport.dll")
    if "QtSql" in selected:
        add_plugin("sqldrivers/qsqlite.dll")
    if "QtMultimedia" in selected or "QtMultimediaWidgets" in selected:
        add_plugin("multimedia/windowsmediaplugin.dll")
    if "QtTextToSpeech" in selected:
        add_plugin("texttospeech/qtexttospeech_sapi.dll")
    if "QtPositioning" in selected:
        add_plugin_dir("position")
    if "QtLocation" in selected:
        add_plugin("geoservices/qtgeoservices_osm.dll")
    if "QtPdf" in selected or "QtPdfWidgets" in selected:
        add_plugin("imageformats/qpdf.dll")

    for rel in sorted(plugins):
        source = os.path.join(qt_root, "plugins", *rel.split("/"))
        for dep in pe_imports(source):
            if dep in qt_libs:
                dll_queue.append(qt_libs[dep])

    if qml:
        qml_dir = os.path.join(qt_root, "qml")
        for rel_root in sorted(qml_bare):
            base = os.path.join(qml_dir, *rel_root.split("/"))
            if not os.path.isdir(base):
                continue
            for name in os.listdir(base):
                path = os.path.join(base, name)
                if not name.lower().endswith(".dll") or not os.path.isfile(path):
                    continue
                for dep in pe_imports(path):
                    if dep in qt_libs:
                        dll_queue.append(qt_libs[dep])
        for rel_root in sorted(qml_roots, key=lambda item: (len(item), item)):
            base = os.path.join(qml_dir, *rel_root.split("/"))
            if not os.path.isdir(base):
                continue
            for current, _dirs, files in os.walk(base):
                for name in files:
                    if not name.lower().endswith(".dll"):
                        continue
                    for dep in pe_imports(os.path.join(current, name)):
                        if dep in qt_libs:
                            dll_queue.append(qt_libs[dep])

    dll_files = set()
    seen = set()
    while dll_queue:
        name = dll_queue.pop(0)
        lower = name.lower()
        if lower in seen or lower not in qt_libs:
            continue
        seen.add(lower)
        actual = qt_libs[lower]
        dll_files.add(actual)
        for dep in pe_imports(os.path.join(qt_bin, actual)):
            if dep in qt_libs:
                dll_queue.append(qt_libs[dep])

    if selected and not dll_files:
        return {"full": True, "reason": "Qt6 DLL import scan failed"}

    log("  + pyqt6-minimal: %s -> %d pyd, %d Qt DLLs, %d plugins%s" % (
        ", ".join(sorted(bases)) or "(package only)", len(pyd_files),
        len(dll_files), len(plugins), ", qml" if qml else ""))
    return {
        "full": False,
        "pyd_files": pyd_files,
        "qt_dlls": dll_files,
        "plugins": plugins,
        "qml_roots": qml_roots,
        "qml_bare": qml_bare,
        "uic": uic,
    }


def pyqt6_allows(rel, plan):
    rel = rel.replace("\\", "/")
    if _keep_scripts(rel) or _is_dist_info(rel):
        return True
    if not rel.startswith("PyQt6/"):
        return False
    rest = rel[len("PyQt6/"):]
    if rest in ("__init__.py", "py.typed"):
        return True
    if rest.startswith("uic/"):
        return plan.get("uic", False)
    if rest.startswith("Qt6/bin/"):
        return rest[len("Qt6/bin/"):] in plan["qt_dlls"]
    if rest.startswith("Qt6/plugins/"):
        return rest[len("Qt6/plugins/"):] in plan["plugins"]
    if rest.startswith("Qt6/qml/"):
        return qml_allowed_path(rest[len("Qt6/qml/"):], plan)
    if "/" in rest:
        return False
    return rest in plan["pyd_files"]


def pyqt5_allows(rel, plan):
    rel = rel.replace("\\", "/")
    if _keep_scripts(rel) or _is_dist_info(rel):
        return True
    if not rel.startswith("PyQt5/"):
        return False
    rest = rel[len("PyQt5/"):]
    if rest == "__init__.py":
        return True
    if rest.startswith("uic/"):
        return plan.get("uic", False)
    if rest in ("pylupdate_main.py", "pyrcc_main.py"):
        return plan.get("tools", False)
    if rest.startswith("Qt5/"):
        sub = rest[4:]
        if sub.startswith("bin/"):
            return sub[4:] in plan["qt_dlls"]
        if sub.startswith("plugins/"):
            return sub[8:] in plan["plugins"]
        if sub.startswith("qml/"):
            return qml_allowed_path(sub[4:], plan)
        return False
    if "/" in rest:
        return False
    return rest in plan["pyd_files"]


PYSIDE6_DIST_NAMES = {"pyside6", "pyside6-essentials", "pyside6-addons",
                      "pyside6-webengine", "pyside6-pdf"}
PYSIDE6_QML_MODULES = {
    "QtQml", "QtQmlCore", "QtQmlModels", "QtQmlNetwork", "QtQmlWorkerScript",
    "QtQmlXmlListModel", "QtQuick", "QtQuickControls2", "QtQuickWidgets",
    "QtQuickTest", "QtQuick3D", "QtQuick3DParticles", "QtQuick3DPhysics",
    "QtQuickEffects", "QtQuickLayouts", "QtQuickParticles", "QtQuickShapes",
    "QtQuickTimeline", "QtQuickVectorImage", "QtLabsAnimation",
    "QtLabsFolderListModel", "QtLabsPlatform", "QtLabsQmlModels",
    "QtLabsSettings", "QtLabsSharedImage", "QtLabsWavefrontMesh",
}
PYSIDE6_WEBENGINE_MODULES = {
    "QtWebEngineCore", "QtWebEngineWidgets", "QtWebEngineQuick", "QtWebView",
}
PYSIDE6_QML_EXTRA = {
    "QtCharts": "QtCharts",
    "QtDataVisualization": "QtDataVisualization",
    "QtGraphs": "QtGraphs",
    "QtLocation": "QtLocation",
    "QtMultimedia": "QtMultimedia",
    "QtMultimediaWidgets": "QtMultimedia",
    "QtPositioning": "QtPositioning",
    "QtQuick3D": "QtQuick3D",
    "QtRemoteObjects": "QtRemoteObjects",
    "QtScxml": "QtScxml",
    "QtSensors": "QtSensors",
    "QtTest": "QtTest",
    "QtTextToSpeech": "QtTextToSpeech",
    "QtWebChannel": "QtWebChannel",
    "QtWebSockets": "QtWebSockets",
}


def is_pyside6_dist(dist):
    return norm_dist(dist.name) in PYSIDE6_DIST_NAMES


def pyside6_stub_imports(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            source = handle.read()
    except OSError:
        return None
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError:
        # PySide6 6.6.3.1 QtGui.pyi has invalid indentation inside QColorConstants.
        # Only the imports before the first top-level declaration are used below.
        declaration = re.search(r"^(?:class|(?:async )?def)\s+\w+", source, re.M)
        if not declaration:
            return None
        try:
            tree = ast.parse(source[:declaration.start()], filename=path)
        except SyntaxError:
            return None
    deps = set()
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            break
        if isinstance(node, ast.ImportFrom):
            if node.module == "PySide6":
                for alias in node.names:
                    deps.add(alias.name)
            elif node.module and node.module.startswith("PySide6."):
                deps.add(node.module.split(".", 1)[1].split(".")[0])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("PySide6."):
                    deps.add(alias.name.split(".", 1)[1].split(".")[0])
    return deps


def scan_qml_imports(directory):
    names = set()
    if not os.path.isdir(directory):
        return names
    for current, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git",
                                                "site-packages", ".site-packages",
                                                ".runtime", "node_modules",
                                                "build", "dist")
                   and not d.lower().startswith("out_")]
        for name in files:
            lower = name.lower()
            if not lower.endswith(".qml") and not lower.endswith(".py"):
                continue
            try:
                with open(os.path.join(current, name), "r",
                          encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError:
                continue
            for line in text.splitlines():
                match = re.match(r"\s*import\s+(Qt[A-Za-z0-9_.]*)", line)
                if match:
                    names.add(match.group(1))
    return names


def scan_qml_controls1(directory):
    if not os.path.isdir(directory):
        return False
    for current, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git",
                                                "site-packages", ".site-packages",
                                                ".runtime", "node_modules",
                                                "build", "dist")
                   and not d.lower().startswith("out_")]
        for name in files:
            if not name.lower().endswith(".qml"):
                continue
            try:
                with open(os.path.join(current, name), "r",
                          encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError:
                continue
            for line in text.splitlines():
                if re.match(r"\s*import\s+QtQuick\.Controls[\w.]*\s+1(?:\.\d+)?\b",
                            line):
                    return True
    return False


def build_pyside6_plan(env, used_modules):
    root = None
    for dist in env.dists:
        if not is_pyside6_dist(dist):
            continue
        candidate = os.path.join(dist.site_root, "PySide6")
        if os.path.isdir(candidate):
            root = candidate
            break
    if root is None:
        return {"full": True, "reason": "PySide6 package not found"}

    bases = set()
    for dotted in used_modules:
        if dotted == "PySide6":
            bases.add("")
        elif dotted.startswith("PySide6."):
            bases.add(dotted.split(".", 1)[1].split(".")[0])
    bases.discard("")

    if any(base in PYSIDE6_WEBENGINE_MODULES for base in bases):
        return {"full": True,
                "reason": "QtWebEngine/QtWebView needs the full Qt6 payload"}

    available = {name[:-4] for name in os.listdir(root)
                 if name.lower().endswith(".pyd")}
    qml = any(base in PYSIDE6_QML_MODULES for base in bases)
    qtasyncio = "QtAsyncio" in bases
    qml_roots = set()
    qml_bare = set()
    if qml:
        qml_roots.add("QtQml")
        qml_roots.add("QtCore")
        qml_bare.add("QtQuick")

        def add_qml_module(rel):
            if os.path.isdir(os.path.join(root, "qml", *rel.split("/"))):
                qml_roots.add(rel)

        for base in bases:
            extra = PYSIDE6_QML_EXTRA.get(base)
            if extra:
                add_qml_module(extra)
        for module in scan_qml_imports(env.script_dir):
            rel = module.replace(".", "/")
            if module == "QtQuick":
                qml_bare.add("QtQuick")
                continue
            if module == "QtQuick.Controls" or module.startswith("QtQuick.Controls."):
                qml_bare.add("QtQuick/Controls")
                add_qml_module("QtQuick/Controls/impl")
                add_qml_module("QtQuick/Templates")
                add_qml_module("QtQuick/Window")
                add_qml_module("QtQuick/Controls/Windows")
                add_qml_module("QtQuick/Controls/Fusion")
                add_qml_module("QtQuick/NativeStyle")
                if module == "QtQuick.Controls":
                    add_qml_module("QtQuick/Controls/Basic")
                else:
                    add_qml_module(rel)
                continue
            if os.path.isdir(os.path.join(root, "qml", *rel.split("/"))):
                qml_roots.add(rel)
            else:
                top = module.split(".", 1)[0]
                if os.path.isdir(os.path.join(root, "qml", top)):
                    qml_roots.add(top)
    roots = set(bases)
    roots.discard("QtAsyncio")
    if roots:
        roots.add("QtCore")
    for base in roots:
        if base not in available:
            return {"full": True, "reason": "unsupported PySide6 module: " + base}

    selected = set()
    queue = list(roots)
    while queue:
        tail = queue.pop(0)
        if tail in selected:
            continue
        pyd_path = os.path.join(root, tail + ".pyd")
        if not os.path.isfile(pyd_path):
            continue
        selected.add(tail)
        deps = pyside6_stub_imports(os.path.join(root, tail + ".pyi"))
        if deps is None:
            return {"full": True, "reason": "missing PySide6 stub for " + tail}
        for dep in deps:
            if dep == "QtAsyncio":
                qtasyncio = True
            elif dep in available and dep not in selected:
                queue.append(dep)
        for dep in pyd_module_refs(pyd_path, "PySide6"):
            if dep == "QtAsyncio":
                qtasyncio = True
            elif dep in available and dep not in selected:
                queue.append(dep)

    pyd_files = {tail + ".pyd" for tail in selected}

    root_dlls = {}
    for name in os.listdir(root):
        if name.lower().endswith(".dll"):
            root_dlls[name.lower()] = name

    dll_queue = []
    for name in pyd_files:
        for dep in pe_imports(os.path.join(root, name)):
            if dep in root_dlls:
                dll_queue.append(root_dlls[dep])

    plugins = set()

    def add_plugin(rel):
        source = os.path.join(root, "plugins", *rel.split("/"))
        if os.path.isfile(source):
            plugins.add(rel)

    def add_plugin_dir(rel):
        source = os.path.join(root, "plugins", rel)
        if os.path.isdir(source):
            for name in os.listdir(source):
                if name.lower().endswith(".dll"):
                    add_plugin(rel + "/" + name)

    if "QtGui" in selected or "QtWidgets" in selected:
        add_plugin("platforms/qwindows.dll")
        add_plugin("imageformats/qico.dll")
        add_plugin("imageformats/qjpeg.dll")
    if "QtWidgets" in selected:
        add_plugin("styles/qmodernwindowsstyle.dll")
    if "QtSvg" in selected:
        add_plugin("imageformats/qsvg.dll")
        add_plugin("iconengines/qsvgicon.dll")
    if "QtNetwork" in selected:
        add_plugin("tls/qschannelbackend.dll")
        add_plugin("networkinformation/qnetworklistmanager.dll")
    if "QtSql" in selected:
        add_plugin("sqldrivers/qsqlite.dll")
    if "QtPrintSupport" in selected:
        add_plugin("printsupport/windowsprintersupport.dll")
    if "QtMultimedia" in selected or "QtMultimediaWidgets" in selected:
        add_plugin("multimedia/windowsmediaplugin.dll")
    if "QtTextToSpeech" in selected:
        add_plugin("texttospeech/qtexttospeech_sapi.dll")
    if "QtPositioning" in selected:
        add_plugin_dir("position")
    if "QtLocation" in selected:
        add_plugin("geoservices/qtgeoservices_osm.dll")
    if "QtPdf" in selected or "QtPdfWidgets" in selected:
        add_plugin("imageformats/qpdf.dll")

    for rel in sorted(plugins):
        source = os.path.join(root, "plugins", *rel.split("/"))
        for dep in pe_imports(source):
            if dep in root_dlls:
                dll_queue.append(root_dlls[dep])

    if qml:
        qml_root = os.path.join(root, "qml")
        for rel_root in sorted(qml_bare):
            base = os.path.join(qml_root, *rel_root.split("/"))
            if not os.path.isdir(base):
                continue
            for name in os.listdir(base):
                path = os.path.join(base, name)
                if not name.lower().endswith(".dll") or not os.path.isfile(path):
                    continue
                for dep in pe_imports(path):
                    if dep in root_dlls:
                        dll_queue.append(root_dlls[dep])
        scanned = []
        for rel_root in sorted(qml_roots, key=lambda item: (len(item), item)):
            base = os.path.join(qml_root, *rel_root.split("/"))
            if not os.path.isdir(base):
                continue
            if any(base == old or base.startswith(old + os.sep)
                   for old in scanned):
                continue
            scanned.append(base)
            for current, _dirs, files in os.walk(base):
                for name in files:
                    if not name.lower().endswith(".dll"):
                        continue
                    for dep in pe_imports(os.path.join(current, name)):
                        if dep in root_dlls:
                            dll_queue.append(root_dlls[dep])

    dll_files = set()
    seen = set()
    while dll_queue:
        name = dll_queue.pop(0)
        lower = name.lower()
        if lower in seen or lower not in root_dlls:
            continue
        seen.add(lower)
        actual = root_dlls[lower]
        dll_files.add(actual)
        for dep in pe_imports(os.path.join(root, actual)):
            if dep in root_dlls:
                dll_queue.append(root_dlls[dep])

    if selected and not dll_files:
        return {"full": True, "reason": "Qt6 DLL import scan failed"}

    files = set(pyd_files) | set(dll_files)
    if "pyside6.abi3.dll" in root_dlls:
        files.add("pyside6.abi3.dll")
    if qml and "pyside6qml.abi3.dll" in root_dlls:
        files.add("pyside6qml.abi3.dll")

    log("  + pyside6-minimal: %s -> %d pyd, %d Qt DLLs, %d plugins%s" % (
        ", ".join(sorted(bases)) or "(package only)", len(pyd_files),
        len(dll_files), len(plugins), ", qml" if qml else ""))
    return {
        "full": False,
        "files": files,
        "plugins": plugins,
        "qml": qml,
        "qml_roots": qml_roots,
        "qml_bare": qml_bare,
        "qtasyncio": qtasyncio,
    }


def pyside6_allows(rel, plan):
    rel = rel.replace("\\", "/")
    if _keep_scripts(rel) or _is_dist_info(rel):
        return True
    if not rel.startswith("PySide6/"):
        return False
    rest = rel[len("PySide6/"):]
    if rest in ("__init__.py", "_config.py", "_git_pyside_version.py",
                "py.typed"):
        return True
    if rest.startswith("QtAsyncio/"):
        return plan.get("qtasyncio", False)
    if rest.startswith("qml/"):
        sub = rest[len("qml/"):]
        for root in plan.get("qml_bare", ()):
            if sub == root:
                return True
            if sub.startswith(root + "/") and "/" not in sub[len(root) + 1:]:
                return True
        for root in plan.get("qml_roots", ()):
            if sub == root or sub.startswith(root + "/"):
                return True
        return False
    if rest.startswith("plugins/"):
        return rest[len("plugins/"):] in plan["plugins"]
    if rest.startswith("resources/") or rest.startswith("translations/"):
        return False
    if "/" in rest:
        return False
    return rest in plan["files"]


PYSIDE2_DIST_NAMES = {"pyside2"}
PYSIDE2_QML_MODULES = {
    "QtQml", "QtQuick", "QtQuickControls2", "QtQuickWidgets", "QtQuickTest",
    "QtQuick3D", "QtQuickParticles", "QtQuickShapes", "QtQuickTimeline",
}
PYSIDE2_WEBENGINE_MODULES = {
    "QtWebEngine", "QtWebEngineCore", "QtWebEngineWidgets", "QtWebView",
}
PYSIDE2_QML_EXTRA = {
    "QtCharts": "QtCharts",
    "QtDataVisualization": "QtDataVisualization",
    "QtLocation": "QtLocation",
    "QtMultimedia": "QtMultimedia",
    "QtMultimediaWidgets": "QtMultimedia",
    "QtPositioning": "QtPositioning",
    "QtQuick3D": "QtQuick3D",
    "QtRemoteObjects": "QtRemoteObjects",
    "QtScxml": "QtScxml",
    "QtSensors": "QtSensors",
    "QtTest": "QtTest",
    "QtTextToSpeech": "QtTextToSpeech",
    "QtWebChannel": "QtWebChannel",
    "QtWebSockets": "QtWebSockets",
}


def is_pyside2_dist(dist):
    return norm_dist(dist.name) in PYSIDE2_DIST_NAMES


def is_opencv_dist(dist):
    return norm_dist(dist.name) in OPENCV_DIST_NAMES


def is_onnxruntime_dist(dist):
    return norm_dist(dist.name) in ONNXRUNTIME_DIST_NAMES


def is_scipy_dist(dist):
    return norm_dist(dist.name) in SCIPY_DIST_NAMES


def is_pywin32_dist(dist):
    return norm_dist(dist.name) in PYWIN32_DIST_NAMES


def pyside2_stub_imports(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            tree = ast.parse(handle.read(), filename=path)
    except (OSError, SyntaxError):
        return None
    deps = set()
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            break
        if isinstance(node, ast.ImportFrom):
            if node.module == "PySide2":
                for alias in node.names:
                    deps.add(alias.name)
            elif node.module and node.module.startswith("PySide2."):
                deps.add(node.module.split(".", 1)[1].split(".")[0])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("PySide2."):
                    deps.add(alias.name.split(".", 1)[1].split(".")[0])
    return deps


def build_pyside2_plan(env, used_modules):
    dist = None
    for candidate in env.dists:
        if is_pyside2_dist(candidate):
            dist = candidate
            break
    if dist is None:
        return {"full": True, "reason": "PySide2 distribution not found"}
    root = os.path.join(dist.site_root, "PySide2")
    if not os.path.isdir(root):
        return {"full": True, "reason": "PySide2 package not found"}

    bases = set()
    for dotted in used_modules:
        if dotted == "PySide2":
            bases.add("")
        elif dotted.startswith("PySide2."):
            bases.add(dotted.split(".", 1)[1].split(".")[0])
    bases.discard("")

    if any(base in PYSIDE2_WEBENGINE_MODULES for base in bases):
        return {"full": True,
                "reason": "QtWebEngine/QtWebView needs the full Qt5 payload"}

    available = {name[:-4] for name in os.listdir(root)
                 if name.lower().endswith(".pyd")}
    qml = any(base in PYSIDE2_QML_MODULES for base in bases)
    qml_roots = set()
    qml_bare = set()
    qml_dir = os.path.join(root, "qml")
    controls1 = scan_qml_controls1(env.script_dir)
    if qml:
        qml_roots.add("QtQml")
        qml_bare.add("QtQuick.2")

        def add_qml_module(rel):
            if os.path.isdir(os.path.join(qml_dir, *rel.split("/"))):
                qml_roots.add(rel)

        def add_qt5_controls1():
            add_qml_module("QtQuick/Controls")
            add_qml_module("QtQuick/PrivateWidgets")
            add_qml_module("Qt/labs/folderlistmodel")
            add_qml_module("Qt/labs/settings")

        for base in bases:
            extra = PYSIDE2_QML_EXTRA.get(base)
            if extra:
                add_qml_module(extra)
        for module in scan_qml_imports(env.script_dir):
            if module == "QtQuick":
                qml_bare.add("QtQuick.2")
                continue
            if module == "QtQuick.Controls" or module.startswith("QtQuick.Controls."):
                qml_roots.add("QtQuick/Controls.2")
                qml_roots.add("QtQuick/Templates.2")
                qml_roots.add("QtQuick/Window.2")
                if controls1:
                    add_qt5_controls1()
                continue
            if module == "QtQuick.Dialogs" or module.startswith("QtQuick.Dialogs."):
                qml_roots.add("QtQuick/Dialogs")
                add_qt5_controls1()
                continue
            resolved = resolve_qml_module(qml_dir, module)
            if resolved:
                qml_roots.add(resolved)
            else:
                top = module.split(".", 1)[0]
                if os.path.isdir(os.path.join(qml_dir, top)):
                    qml_roots.add(top)

    roots = set(bases)
    if roots:
        roots.add("QtCore")
    for base in roots:
        if base not in available:
            return {"full": True, "reason": "unsupported PySide2 module: " + base}

    selected = set()
    queue = list(roots)
    while queue:
        tail = queue.pop(0)
        if tail in selected:
            continue
        pyd_path = os.path.join(root, tail + ".pyd")
        if not os.path.isfile(pyd_path):
            continue
        selected.add(tail)
        deps = pyside2_stub_imports(os.path.join(root, tail + ".pyi"))
        if deps is None:
            return {"full": True, "reason": "missing PySide2 stub for " + tail}
        for dep in deps:
            if dep in available and dep not in selected:
                queue.append(dep)
        for dep in pyd_module_refs(pyd_path, "PySide2"):
            if dep in available and dep not in selected:
                queue.append(dep)

    pyd_files = {tail + ".pyd" for tail in selected}

    root_dlls = {}
    for name in os.listdir(root):
        if name.lower().endswith(".dll"):
            root_dlls[name.lower()] = name

    dll_queue = []
    for name in pyd_files:
        for dep in pe_imports(os.path.join(root, name)):
            if dep in root_dlls:
                dll_queue.append(root_dlls[dep])

    plugins = set()

    def add_plugin(rel):
        source = os.path.join(root, "plugins", *rel.split("/"))
        if os.path.isfile(source):
            plugins.add(rel)

    def add_plugin_dir(rel):
        source = os.path.join(root, "plugins", rel)
        if os.path.isdir(source):
            for name in os.listdir(source):
                if name.lower().endswith(".dll"):
                    add_plugin(rel + "/" + name)

    if "QtGui" in selected or "QtWidgets" in selected:
        add_plugin("platforms/qwindows.dll")
        add_plugin("imageformats/qico.dll")
        add_plugin("imageformats/qjpeg.dll")
        add_plugin("imageformats/qsvg.dll")
    if "QtWidgets" in selected:
        add_plugin("styles/qwindowsvistastyle.dll")
    if "QtSvg" in selected:
        add_plugin("imageformats/qsvg.dll")
        add_plugin("iconengines/qsvgicon.dll")
    if "QtNetwork" in selected:
        add_plugin("bearer/qgenericbearer.dll")
    if "QtPrintSupport" in selected:
        add_plugin("printsupport/windowsprintersupport.dll")
    if "QtSql" in selected:
        add_plugin("sqldrivers/qsqlite.dll")
    if "QtMultimedia" in selected or "QtMultimediaWidgets" in selected:
        add_plugin_dir("audio")
        add_plugin_dir("mediaservice")
    if "QtSensors" in selected:
        add_plugin_dir("sensors")
        add_plugin_dir("sensorgestures")
    if "QtPositioning" in selected:
        add_plugin_dir("position")
    if "QtLocation" in selected:
        add_plugin_dir("geoservices")
    if "QtTextToSpeech" in selected:
        add_plugin_dir("texttospeech")

    for rel in sorted(plugins):
        source = os.path.join(root, "plugins", *rel.split("/"))
        for dep in pe_imports(source):
            if dep in root_dlls:
                dll_queue.append(root_dlls[dep])

    if "QtNetwork" in selected:
        for name in root_dlls.values():
            lower = name.lower()
            if lower.startswith("libssl") or lower.startswith("libcrypto"):
                dll_queue.append(name)

    if qml:
        # Qt 5 loads ANGLE dynamically for OpenGL ES; it is absent from PE imports.
        for dll in ('libegl.dll', 'libglesv2.dll', 'd3dcompiler_47.dll'):
            if dll in root_dlls:
                dll_queue.append(root_dlls[dll])
        for rel_root in sorted(qml_bare):
            base = os.path.join(qml_dir, *rel_root.split("/"))
            if not os.path.isdir(base):
                continue
            for name in os.listdir(base):
                path = os.path.join(base, name)
                if not name.lower().endswith(".dll") or not os.path.isfile(path):
                    continue
                for dep in pe_imports(path):
                    if dep in root_dlls:
                        dll_queue.append(root_dlls[dep])
        scanned = []
        for rel_root in sorted(qml_roots, key=lambda item: (len(item), item)):
            base = os.path.join(qml_dir, *rel_root.split("/"))
            if not os.path.isdir(base):
                continue
            if any(base == old or base.startswith(old + os.sep)
                   for old in scanned):
                continue
            scanned.append(base)
            for current, _dirs, files in os.walk(base):
                for name in files:
                    if not name.lower().endswith(".dll"):
                        continue
                    for dep in pe_imports(os.path.join(current, name)):
                        if dep in root_dlls:
                            dll_queue.append(root_dlls[dep])

    dll_files = set()
    seen = set()
    while dll_queue:
        name = dll_queue.pop(0)
        lower = name.lower()
        if lower in seen or lower not in root_dlls:
            continue
        seen.add(lower)
        actual = root_dlls[lower]
        dll_files.add(actual)
        for dep in pe_imports(os.path.join(root, actual)):
            if dep in root_dlls:
                dll_queue.append(root_dlls[dep])

    if selected and not dll_files:
        return {"full": True, "reason": "Qt5 DLL import scan failed"}

    files = set(pyd_files) | set(dll_files)
    if "pyside2.abi3.dll" in root_dlls:
        files.add("pyside2.abi3.dll")

    log("  + pyside2-minimal: %s -> %d pyd, %d Qt DLLs, %d plugins%s" % (
        ", ".join(sorted(bases)) or "(package only)", len(pyd_files),
        len(dll_files), len(plugins), ", qml" if qml else ""))
    return {
        "full": False,
        "files": files,
        "plugins": plugins,
        "qml": qml,
        "qml_roots": qml_roots,
        "qml_bare": qml_bare,
    }


def pyside2_allows(rel, plan):
    rel = rel.replace("\\", "/")
    if _keep_scripts(rel) or _is_dist_info(rel):
        return True
    if not rel.startswith("PySide2/"):
        return False
    rest = rel[len("PySide2/"):]
    if rest in ("__init__.py", "_config.py", "_git_pyside_version.py",
                "py.typed", "qt.conf"):
        return True
    if rest.startswith("qml/"):
        return qml_allowed_path(rest[len("qml/"):], plan)
    if rest.startswith("plugins/"):
        return rest[len("plugins/"):] in plan["plugins"]
    if "/" in rest:
        return False
    return rest in plan["files"]


def scan_business_features(env, output_dir=None):
    flags = set()
    skip = set()
    if output_dir:
        skip.add(os.path.normcase(os.path.abspath(output_dir)))
    for current, dirs, files in os.walk(env.script_dir):
        dirs[:] = [d for d in dirs
                   if d not in ("__pycache__", ".git", ".runtime", "site-packages",
                                ".site-packages", "Scripts", "node_modules",
                                "build", "dist")
                   and os.path.normcase(os.path.abspath(os.path.join(current, d))) not in skip]
        for name in files:
            if not name.lower().endswith(".py"):
                continue
            full = os.path.join(current, name)
            try:
                with open(full, "r", encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError:
                continue
            if re.search(r"\bVideoCapture\b|\bVideoWriter\b|CAP_(?:FFMPEG|MSMF|DSHOW)", text):
                flags.add("opencv-video")
            if re.search(r"\bcv2\.data\b|\bhaarcascades\b|\bCascadeClassifier\b", text):
                flags.add("opencv-data")
            for provider in ONNX_PROVIDER_FILES:
                if provider in text:
                    flags.add("onnx:" + provider)
            if re.search(r"\bget_available_providers\b|\bset_providers\b|\bproviders\s*=", text):
                flags.add("onnx-dynamic")
    return flags


def scan_nicegui_elements(directory):
    used = set()
    if not os.path.isdir(directory):
        return used
    optional = "|".join(sorted(NICEGUI_OPTIONAL_ELEMENTS))
    ui_re = re.compile(r"\bui\.(" + optional + r")\b")
    import_re = re.compile(r"\bnicegui\.elements\.(" + optional + r")\b")
    for current, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git",
                                                "site-packages", ".site-packages",
                                                ".runtime", "node_modules",
                                                "build", "dist")
                   and not d.lower().startswith("out_")]
        for name in files:
            if not name.lower().endswith(".py"):
                continue
            try:
                with open(os.path.join(current, name), "r",
                          encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError:
                continue
            used.update(ui_re.findall(text))
            used.update(import_re.findall(text))
    return used


def build_nicegui_plan(env):
    dist = env.by_name.get("nicegui")
    if dist is None:
        return {"full": True, "reason": "NiceGUI distribution not found"}
    used = scan_nicegui_elements(env.script_dir)
    # Some NiceGUI releases import these elements eagerly at module scope.
    # Lazy imports under TYPE_CHECKING must not defeat the minimal profile.
    ui_path = os.path.join(dist.site_root, "nicegui", "ui.py")
    if os.path.isfile(ui_path):
        try:
            tree = ast.parse(read_text(ui_path), filename=ui_path)
        except (OSError, SyntaxError):
            used.update(NICEGUI_OPTIONAL_ELEMENTS)
        else:
            for node in tree.body:
                if isinstance(node, ast.ImportFrom) and node.module:
                    parts = node.module.split(".")
                    if parts[0] == "elements" and len(parts) > 1 and parts[1] in NICEGUI_OPTIONAL_ELEMENTS:
                        used.add(parts[1])
    log("  + nicegui-minimal: optional elements %s" % (
        ", ".join(sorted(used)) or "(none)"))
    return {"full": False, "used": used}


def nicegui_allows(rel, plan):
    rel = rel.replace("\\", "/")
    # NiceGUI ships its multiprocessing worker beside the main package.
    if rel == "_nicegui_worker.py" or rel.startswith("_nicegui_worker/"):
        return True
    if _is_dist_info(rel):
        return True
    if not rel.startswith("nicegui/"):
        return False
    rest = rel[len("nicegui/"):]
    if rest.startswith("elements/"):
        parts = rest.split("/")
        if len(parts) >= 2 and parts[1] in NICEGUI_OPTIONAL_ELEMENTS:
            return parts[1] in plan.get("used", ())
    return True


def _first_dist(env, names):
    for name in names:
        dist = env.by_name.get(norm_dist(name))
        if dist is not None:
            return dist
    return None


def _keep_scripts(rel):
    return (rel.startswith("../Scripts/") or rel.startswith("Scripts/"))


def build_opencv_plan(env, features):
    dist = _first_dist(env, OPENCV_DIST_NAMES)
    if dist is None:
        return {"full": True, "reason": "OpenCV distribution not found"}
    video = "opencv-video" in features
    data = "opencv-data" in features
    log("  + opencv-minimal: video=%s, data=%s" % (
        "yes" if video else "no", "yes" if data else "no"))
    return {"full": False, "video": video, "data": data}


def opencv_allows(rel, plan):
    rel = rel.replace("\\", "/")
    if _keep_scripts(rel) or _is_dist_info(rel):
        return True
    if not rel.startswith("cv2/"):
        return False
    rest = rel[len("cv2/"):]
    if rest.startswith(("samples/", "tests/")):
        return False
    if rest.startswith("data/") and not plan.get("data"):
        return False
    base = posixpath.basename(rest).lower()
    if (base.startswith("opencv_videoio_ffmpeg")
            and base.endswith(".dll") and not plan.get("video")):
        return False
    return True


def build_onnxruntime_plan(env, features):
    dist = _first_dist(env, ONNXRUNTIME_DIST_NAMES)
    if dist is None:
        return {"full": True, "reason": "onnxruntime distribution not found"}
    dynamic = "onnx-dynamic" in features
    providers = set()
    for provider in ONNX_PROVIDER_FILES:
        if "onnx:" + provider in features:
            providers.add(provider)
    if dynamic:
        providers = set(ONNX_PROVIDER_FILES)
    log("  + onnxruntime-minimal: providers=%s%s" % (
        ", ".join(sorted(providers)) or "(CPU only)",
        " (dynamic)" if dynamic else ""))
    return {"full": False, "providers": providers, "dynamic": dynamic}


def onnxruntime_allows(rel, plan):
    rel = rel.replace("\\", "/")
    if _keep_scripts(rel) or _is_dist_info(rel):
        return True
    if not rel.startswith("onnxruntime/"):
        return False
    rest = rel[len("onnxruntime/"):]
    base = posixpath.basename(rest).lower()
    if base.startswith("onnxruntime_providers_") and base.endswith(".dll"):
        if base == "onnxruntime_providers_shared.dll":
            return True
        if plan.get("dynamic"):
            return True
        for provider, filename in ONNX_PROVIDER_FILES.items():
            if base == filename.lower():
                return provider in plan.get("providers", ())
        return False
    return True


def build_scipy_plan(env, used_modules):
    dist = _first_dist(env, SCIPY_DIST_NAMES)
    if dist is None:
        return {"full": True, "reason": "SciPy distribution not found"}
    used = {name for name in used_modules
            if name == "scipy" or name.startswith("scipy.")}
    if not any(name != "scipy" for name in used):
        return {"full": True, "reason": "only top-level scipy import"}

    modules = {}
    for rel in dist.files:
        rel = posixpath.normpath(rel.replace("\\", "/"))
        if not rel.startswith("scipy/") or not rel.endswith(".py"):
            continue
        rest = rel[len("scipy/"):]
        if "__pycache__" in rest or rest.startswith("tests/"):
            continue
        parts = rest.split("/")
        if parts[-1] == "__init__.py":
            module = "scipy" + (("." + ".".join(parts[:-1])) if len(parts) > 1 else "")
            is_package = True
        else:
            module = "scipy." + ".".join(parts[:-1] + [parts[-1][:-3]])
            is_package = False
        modules[module] = (rel, is_package)

    tops = set()
    seen = set()
    queue = []
    for name in used:
        parts = name.split(".")
        for index in range(1, len(parts) + 1):
            queue.append(".".join(parts[:index]))

    while queue:
        name = queue.pop(0)
        if name in seen:
            continue
        seen.add(name)
        hit = modules.get(name)
        if hit is None:
            continue
        rel, is_package = hit
        rest = rel[len("scipy/"):]
        top = rest.split("/")[0] if "/" in rest else ""
        if top:
            tops.add(top)
        source = os.path.join(dist.site_root, *rel.split("/"))
        for dep in scan_imports(env, source, name, is_package,
                                top_level_only=True):
            if dep == "scipy" or dep.startswith("scipy."):
                queue.append(dep)

    tops.update({"_lib", "fft"})
    tops.discard("tests")
    if not tops:
        return {"full": True, "reason": "SciPy closure is empty"}
    log("  + scipy-minimal: %s" % ", ".join(sorted(tops)))
    return {"full": False, "tops": tops}


def scipy_allows(rel, plan):
    rel = rel.replace("\\", "/")
    if _keep_scripts(rel) or _is_dist_info(rel):
        return True
    if rel.startswith("scipy.libs/"):
        return True
    if not rel.startswith("scipy/"):
        return False
    rest = rel[len("scipy/"):]
    if "/" not in rest:
        return True
    top = rest.split("/")[0]
    if top == "tests":
        return False
    return top in plan.get("tops", ())


def build_pywin32_plan(env, used_modules):
    dist = _first_dist(env, PYWIN32_DIST_NAMES)
    if dist is None:
        return {"full": True, "reason": "pywin32 distribution not found"}
    roots = {name.split(".")[0] for name in used_modules}
    if not roots:
        return {"full": True, "reason": "no pywin32 module imports"}
    keep = {"pywin32_system32", "win32"}
    keep_com = bool(roots & {"win32com", "win32comext"})
    keep_pythonwin = bool(roots & {"pythonwin", "win32ui", "win32uiole", "dde"})
    if keep_com:
        keep.update({"win32com", "win32comext"})
    if keep_pythonwin:
        keep.add("pythonwin")
    log("  + pywin32-minimal: %s" % ", ".join(sorted(keep)))
    return {"full": False, "keep": keep}


def pywin32_allows(rel, plan):
    rel = rel.replace("\\", "/")
    if _keep_scripts(rel) or _is_dist_info(rel):
        return True
    if rel in ("pythoncom.py", "pywintypes.py"):
        return True
    top = rel.split("/")[0]
    if top == "PyWin32.chm":
        return False
    if top in ("win32", "win32com", "win32comext", "pythonwin",
               "pywin32_system32"):
        return top in plan.get("keep", ())
    return False


def flet_client_artifact():
    if os.name == "nt":
        return "flet-windows.zip"
    if sys.platform == "darwin":
        return "flet-macos.tar.gz"
    return None


def looks_like_flet_client(path):
    if not os.path.isdir(path):
        return False
    if os.path.isdir(os.path.join(path, "flet")):
        return True
    if os.path.basename(path).lower() == "flet":
        return (os.path.isfile(os.path.join(path, "flet.exe"))
                or os.path.isdir(os.path.join(path, "data")))
    return False


def resolve_flet_client(env, dist):
    artifact = flet_client_artifact()
    if artifact is None:
        raise ValueError("--flet-client currently supports Windows/macOS only")
    cache = os.path.join(os.path.expanduser("~"), ".flet", "client",
                         "flet-desktop-full-%s" % dist.version)
    if looks_like_flet_client(cache):
        return cache
    raise ValueError(
        "Flet client cache not found: %s; run the Flet app once so Flet "
        "downloads its client, then pack again" % cache)


def _write_flet_zip(source_dir, output, skip_path=None):
    prefix = "" if os.path.isdir(os.path.join(source_dir, "flet")) else "flet/"
    skip_abs = os.path.normcase(os.path.abspath(skip_path)) if skip_path else None
    count = 0
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=6) as archive:
        for root, dirs, files in os.walk(source_dir):
            dirs[:] = [name for name in dirs if name != "__pycache__"]
            for name in files:
                if name in (".last-used", ".extensions"):
                    continue
                full = os.path.join(root, name)
                if skip_abs and os.path.normcase(os.path.abspath(full)) == skip_abs:
                    continue
                rel = os.path.relpath(full, source_dir).replace(os.sep, "/")
                archive.write(full, prefix + rel)
                count += 1
    return count


def _zip_flet_client(source_dir, target):
    tmp = target + ".tmp"
    ensure_dir(os.path.dirname(target))
    try:
        count = _write_flet_zip(source_dir, tmp, target)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return count


def bundle_flet_client(env, payload, dist):
    artifact = flet_client_artifact()
    source = resolve_flet_client(env, dist)
    rel = posixpath.join("site-packages", "flet_desktop", "app", artifact)
    if isinstance(payload, DirPayload):
        target = payload.path(rel)
        ensure_dir(os.path.dirname(target))
        count = _zip_flet_client(source, target)
        if artifact.endswith(".zip") and not zipfile.is_zipfile(target):
            raise ValueError("Flet client archive is invalid: %s" % target)
    else:
        buffer = io.BytesIO()
        count = _write_flet_zip(source, buffer)
        data = buffer.getvalue()
        if artifact.endswith(".zip") and not zipfile.is_zipfile(io.BytesIO(data)):
            raise ValueError("Flet client archive is invalid: %s" % rel)
        payload.add_bytes(rel, data)
    log("  + flet-client: zipped %d files from %s" % (count, source))
    return rel


def log(message=""):
    print(message, flush=True)


def cleanup_output(out_dir):
    if out_dir and os.path.isdir(out_dir):
        shutil.rmtree(out_dir, ignore_errors=True)
        log("  ! partial output removed: %s" % out_dir)


def discard_output(out_dir, code, message):
    log("error: " + str(message))
    cleanup_output(out_dir)
    return code


def output_stats(out_dir):
    count = total = 0
    folders = [out_dir]
    while folders:
        with os.scandir(folders.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    folders.append(entry.path)
                else:
                    count += 1
                    total += entry.stat().st_size
    return count, total


def _is_reparse_point(path):
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(flag and (attrs & flag))


def _resolved_norm(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def _path_within(parent, child):
    parent = _resolved_norm(parent)
    child = _resolved_norm(child)
    try:
        return os.path.normcase(os.path.commonpath([parent, child])) == parent
    except ValueError:
        return False


def _is_filesystem_root(path):
    norm = os.path.normcase(os.path.normpath(path))
    _drive, tail = os.path.splitdrive(norm)
    return os.path.dirname(norm) == norm or not tail.strip("\\/")


def _protected_output_roots(script):
    roots = [("user home", os.path.expanduser("~")),
             ("current directory", os.getcwd()),
             ("entry script", script),
             ("Python runtime", sys.prefix),
             ("Python runtime", getattr(sys, "base_prefix", "")),
             ("Python runtime", sys.exec_prefix),
             ("Python runtime", getattr(sys, "base_exec_prefix", "")),
             ("Python executable", sys.executable)]
    for name, label in (("SystemRoot", "system directory"),
                        ("windir", "system directory"),
                        ("ProgramFiles", "Program Files"),
                        ("ProgramFiles(x86)", "Program Files"),
                        ("ProgramData", "ProgramData"),
                        ("USERPROFILE", "user profile"),
                        ("APPDATA", "application data"),
                        ("LOCALAPPDATA", "application data"),
                        ("PUBLIC", "public directory")):
        value = os.environ.get(name)
        if value:
            roots.append((label, value))
    home = os.path.expanduser("~")
    if home:
        for name in ("Desktop", "Documents", "Downloads", "Pictures",
                     "Videos", "Music"):
            roots.append(("user " + name.lower(), os.path.join(home, name)))
    return [(label, path) for label, path in roots if path]


def force_delete_refusal(out_dir, script):
    candidate = _resolved_norm(out_dir)
    if _is_filesystem_root(candidate):
        return "refusing to remove filesystem root: %s" % candidate
    for label, path in _protected_output_roots(script):
        root = _resolved_norm(path)
        if _path_within(candidate, root):
            return ("refusing to remove protected output directory: %s "
                    "(%s: %s)" % (out_dir, label, root))
    return None


def describe_existing_output(out_dir):
    files = folders = total = 0
    sample = []
    try:
        with os.scandir(out_dir) as entries:
            for entry in entries:
                if len(sample) < 16:
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                        if not is_dir and _is_reparse_point(entry.path):
                            is_dir = entry.is_dir()
                    except OSError:
                        is_dir = False
                    sample.append(entry.name + ("/" if is_dir else ""))
    except OSError:
        return 0, 0, 0, []
    stack = [out_dir]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if _is_reparse_point(entry.path):
                            if entry.is_dir():
                                folders += 1
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            folders += 1
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            files += 1
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return files, folders, total, sorted(sample)


def preview_existing_output(out_dir):
    display = os.path.abspath(out_dir)
    resolved = os.path.realpath(display)
    files, folders, total, sample = describe_existing_output(display)
    log("existing output folder: %s" % display)
    if os.path.normcase(resolved) != os.path.normcase(display):
        log("  resolves to: %s" % resolved)
    log("  contents: %d files, %d folders, %.1f MB" % (
        files, folders, total / 1048576.0))
    if sample:
        shown = sample[:8]
        line = "  top-level: " + ", ".join(shown)
        if len(sample) > len(shown):
            line += " ..."
        log(line)


def ensure_dir(path):
    if path and not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def norm_dist(name):
    return re.sub(r"[-_.]+", "-", name).lower()


if os.name == 'nt':
    import ctypes
    _copy_native = ctypes.WinDLL('kernel32', use_last_error=True).CopyFileW
    _copy_native.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int)
    _copy_native.restype = ctypes.c_int


def _copy_one(src, dst):
    # WinDLL releases the GIL. Only use CopyFileW for fresh targets; preserve
    # shutil's same-file and overwrite semantics on collisions or unsupported FS.
    if os.name == 'nt' and _copy_native(src, dst, True):
        return
    shutil.copy2(src, dst)


def copy_file(src, dst):
    ensure_dir(os.path.dirname(dst))
    _copy_one(src, dst)


def copy_batch(pairs):
    # Bound outstanding work and finish each phase before other writers (assets,
    # entry script, icon patching) can override its files. Last destination wins.
    directories = set()
    pending = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for src, dst in pairs:
            parent = os.path.dirname(dst)
            if parent not in directories:
                ensure_dir(parent)
                directories.add(parent)
            key = os.path.normcase(os.path.normpath(dst))
            if key in pending:
                pending.pop(key).result()
            pending[key] = pool.submit(_copy_one, src, dst)
            if len(pending) >= 128:
                for job in pending.values():
                    job.result()
                pending.clear()
        for job in pending.values():
            job.result()


def iter_py(directory):
    for current, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            if not name.endswith(".py"):
                continue
            full = os.path.join(current, name)
            yield full, os.path.relpath(full, directory)


def iter_business_sources(directory):
    for current, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            lower = name.lower()
            if not (lower.endswith(".py") or lower.endswith(".pyd")):
                continue
            full = os.path.join(current, name)
            yield full, os.path.relpath(full, directory)


def business_source_identity(dotted, rel):
    parts = rel.replace("\\", "/").split("/")
    last = parts[-1]
    lower = last.lower()
    if lower.endswith(".py"):
        stem = last[:-3]
    elif lower.endswith(".pyd"):
        stem = last[:-4].split(".", 1)[0]
    else:
        return None
    is_package = stem == "__init__"
    if is_package:
        sub = ".".join(parts[:-1])
    else:
        sub = ".".join(parts[:-1] + [stem])
    module_name = dotted + ("." + sub if sub else "")
    return module_name, is_package


class Dist(object):

    def __init__(self, name, version, site_root, info_dir):
        self.name = name
        self.version = version
        self.site_root = site_root
        self.info_dir = info_dir
        self.requires = []
        self.top_level = set()
        self.files = []
        self.copied = False

    def read_metadata(self):
        self.requires = parse_requires(os.path.join(self.info_dir, "METADATA"))
        tops = os.path.join(self.info_dir, "top_level.txt")
        if os.path.isfile(tops):
            self.top_level = {x.strip() for x in read_text(tops).splitlines() if x.strip()}
        record = os.path.join(self.info_dir, "RECORD")
        if os.path.isfile(record):
            try:
                with open(record, "r", encoding="utf-8", errors="replace", newline="") as handle:
                    for row in csv.reader(handle):
                        if row and row[0]:
                            self.files.append(row[0].replace("\\", "/"))
            except OSError:
                pass
        if not self.top_level:
            self.top_level = self.infer_top_level()

    def infer_top_level(self):
        tops = set()
        for rel in self.files:
            rel = posixpath.normpath(rel)
            if rel.startswith("..") or rel.startswith("__pycache__"):
                continue
            head = rel.split("/")[0]
            if head.endswith(".dist-info"):
                continue
            if head.endswith(".py"):
                tops.add(head[:-3])
            elif head.endswith((".pyc", ".pyo")):
                continue
            elif head.endswith(".pyd"):
                tops.add(head.split(".")[0])
            else:
                tops.add(head)
        return tops


def _version_tuple(value):
    result = []
    for part in value.split("."):
        match = re.match(r"(\d+)", part)
        if not match:
            break
        result.append(int(match.group(1)))
    return tuple(result)


def _compare_version(left, op, right):
    a = _version_tuple(left)
    b = _version_tuple(right)
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if op == "<":
        return a < b
    if op == "<=":
        return a <= b
    if op == ">":
        return a > b
    if op == ">=":
        return a >= b
    if op == "~=":
        return a >= b and a[:len(b) - 1] == b[:len(b) - 1]
    return True


def marker_allows(marker):
    marker = re.sub(r"\s+", " ", marker.strip())
    if not marker:
        return True
    clauses = re.split(r"\s+(and|or)\s+", marker)
    operators = clauses[1::2]
    values = clauses[0::2]
    results = []
    for clause in values:
        clause = clause.strip().strip("()")
        match = re.match(
            r"(python_full_version|python_version|sys_platform|platform_system|"
            r"os_name|implementation_name|platform_machine|extra)\s*"
            r"(==|!=|<=|>=|<|>|~=)\s*[\"']([^\"']*)[\"']",
            clause,
        )
        membership = None
        if not match:
            membership = re.match(
                r"[\"']([^\"']*)[\"']\s+(not\s+in|in)\s+"
                r"(python_full_version|python_version|sys_platform|platform_system|"
                r"os_name|implementation_name|platform_machine)\s*$",
                clause,
            )
            if not membership:
                membership = re.match(
                    r"(python_full_version|python_version|sys_platform|platform_system|"
                    r"os_name|implementation_name|platform_machine)\s+"
                    r"(not\s+in|in)\s+[\"']([^\"']*)[\"']\s*$",
                    clause,
                )
                if membership:
                    name, op, expected = membership.groups()
                else:
                    results.append(True)
                    continue
            else:
                expected, op, name = membership.groups()
            values_by_name = {
                "python_version": "%d.%d" % (sys.version_info[0], sys.version_info[1]),
                "python_full_version": platform.python_version(),
                "sys_platform": sys.platform,
                "platform_system": platform.system(),
                "os_name": os.name,
                "implementation_name": sys.implementation.name,
                "platform_machine": platform.machine(),
            }
            actual = values_by_name[name]
            if name in ("platform_system", "platform_machine"):
                actual, expected = actual.lower(), expected.lower()
            results.append((expected in actual) if op == "in" else (expected not in actual))
            continue
        name, op, expected = match.groups()
        if name == "extra":
            results.append(False)
        elif name == "python_version":
            results.append(_compare_version(
                "%d.%d" % (sys.version_info[0], sys.version_info[1]), op, expected))
        elif name == "python_full_version":
            results.append(_compare_version(platform.python_version(), op, expected))
        elif name == "sys_platform":
            results.append(_compare_text(sys.platform, op, expected))
        elif name == "platform_system":
            results.append(_compare_text(platform.system(), op, expected, True))
        elif name == "os_name":
            results.append(_compare_text(os.name, op, expected))
        elif name == "implementation_name":
            results.append(_compare_text(sys.implementation.name, op, expected))
        elif name == "platform_machine":
            results.append(_compare_text(platform.machine(), op, expected, True))
        else:
            results.append(True)
    if not results:
        return True
    if "or" in operators:
        return any(results)
    return all(results)


def _compare_text(actual, op, expected, case_insensitive=False):
    if case_insensitive:
        actual, expected = actual.lower(), expected.lower()
    if op == "==":
        return actual == expected
    if op == "!=":
        return actual != expected
    return True


def parse_requires(path):
    requires = []
    for line in read_text(path).splitlines():
        if not line.startswith("Requires-Dist:"):
            continue
        spec = line.split(":", 1)[1].strip()
        marker = ""
        if ";" in spec:
            spec, marker = spec.split(";", 1)
            marker = re.sub(r"\s+", " ", marker.strip())
            if "extra ==" in marker or "extra==" in marker.replace(" ", ""):
                continue
            if not marker_allows(marker):
                continue
        match = re.match(r"[A-Za-z0-9_.\-]+", spec.strip())
        if match:
            requires.append(match.group(0))
    return requires


def index_dists(site_dirs):
    dists = []
    for root in site_dirs:
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        for entry in entries:
            if not entry.endswith(".dist-info"):
                continue
            info = os.path.join(root, entry)
            base = entry[: -len(".dist-info")]
            name, _, version = base.rpartition("-")
            dist = Dist(name, version, root, info)
            dist.read_metadata()
            dists.append(dist)
    return dists


class Environment(object):
    def __init__(self, script_path, site_dirs, launcher, helper=None,
                 analyse_pyd=False):
        self._directories = {}
        self._resolved = {}
        self._imports = {}
        self.script = os.path.abspath(script_path)
        self.script_dir = os.path.dirname(self.script)
        self.site_dirs = site_dirs
        self.launcher = launcher
        self.helper = helper
        self.analyse_pyd = analyse_pyd
        self.prefix = sys.prefix
        self.runtime_prefix = getattr(sys, "base_prefix", sys.prefix) or sys.prefix
        self.stdlib = sysconfig.get_paths().get("stdlib") or os.path.join(self.runtime_prefix, "Lib")
        self.dll_dir = os.path.join(self.runtime_prefix, "DLLs")
        self.scripts_dir = os.path.join(self.prefix, "Scripts")
        self.version_tag = "%d%d" % (sys.version_info[0], sys.version_info[1])
        self.builtins = set(sys.builtin_module_names)
        self.stdlib_tops = set(getattr(sys, "stdlib_module_names", ()))
        self.planned_dists = None
        self.needs_tk = False
        self.dists = index_dists(site_dirs)
        self.by_name = {}
        self.top_owner = {}
        self.file_owner = {}
        for dist in self.dists:
            self.by_name.setdefault(norm_dist(dist.name), dist)
            for top in dist.top_level:
                self.top_owner.setdefault(top, dist)
            for entry in dist.files:
                rel = posixpath.normpath(entry)
                self.file_owner[(dist.site_root, rel)] = dist
        self.nested_modules = {}
        for dist in self.dists:
            for entry in dist.files:
                rel = posixpath.normpath(entry.replace("\\", "/"))
                if rel.startswith("..") or "__pycache__" in rel:
                    continue
                base = posixpath.basename(rel)
                if not base.endswith((".py", ".pyd")):
                    continue
                stem = base.rsplit(".", 1)[0]
                if stem and stem != "__init__":
                    self.nested_modules.setdefault(stem, (dist, rel))

    def _directory(self, path):
        # Snapshot each source directory once per invocation, including misses.
        if path not in self._directories:
            files, dirs = {}, {}
            try:
                with os.scandir(path) as entries:
                    for entry in entries:
                        key = os.path.normcase(entry.name)
                        if entry.is_dir():
                            dirs[key] = entry.path
                        elif entry.is_file():
                            files[key] = entry.path
            except (FileNotFoundError, NotADirectoryError, PermissionError):
                pass
            self._directories[path] = files, dirs
        return self._directories[path]

    def probe(self, root, parts):
        files, dirs = self._directory(root)
        for part in parts[:-1]:
            parent = dirs.get(os.path.normcase(part))
            if parent is None:
                return None
            files, dirs = self._directory(parent)
        stem = os.path.normcase(parts[-1])
        package = self._directory(dirs[stem])[0] if stem in dirs else {}
        if '__init__.pyd' in package:
            return package['__init__.pyd']
        tagged_init = [v for k, v in package.items()
                       if k.startswith('__init__.') and k.endswith('.pyd')]
        if tagged_init:
            return min(tagged_init)
        if '__init__.py' in package:
            return package['__init__.py']
        if stem + '.pyd' in files:
            return files[stem + '.pyd']
        tagged = [v for k, v in files.items() if k.endswith('.pyd') and k.startswith(stem + '.')]
        if tagged:
            return min(tagged)
        for ext in ('.py', '.pyw'):
            if stem + ext in files:
                return files[stem + ext]
        return min((v for k, v in package.items() if k.endswith('.pyd')), default=None)

    def resolve(self, dotted):
        if dotted not in self._resolved:
            self._resolved[dotted] = self._resolve(dotted)
        return self._resolved[dotted]

    def _resolve(self, dotted):
        parts = [p for p in dotted.split(".") if p]
        if not parts:
            return ("missing", None, None)
        if parts[0] in self.builtins:
            return ("builtin", None, None)
        hit = self.probe(self.script_dir, parts)
        if hit:
            return ("business", hit, self.script_dir)
        hit = self.probe(self.stdlib, parts)
        if hit:
            return ("stdlib", hit, self.stdlib)
        hit = self.probe(self.dll_dir, parts)
        if hit:
            return ("stdlib", hit, self.dll_dir)
        if parts[0] in self.stdlib_tops:
            return ("stdlib", None, None)
        for root in self.site_dirs:
            hit = self.probe(root, parts)
            if hit:
                return ("site", hit, root)
        if len(parts) != 1:
            return ("missing", None, None)
        top = parts[0]
        hit = self.nested_modules.get(top)
        if hit is not None:
            dist, rel = hit
            full = os.path.join(dist.site_root, *rel.split("/"))
            if os.path.isfile(full):
                return ("site", full, dist.site_root)
        return ("missing", None, None)

    def owner_of_file(self, path, site_root):
        try:
            rel = os.path.relpath(path, site_root).replace("\\", "/")
        except ValueError:
            return None
        return self.file_owner.get((site_root, rel))

    def owner_of_module(self, dotted, path, site_root):
        top = dotted.split(".")[0]
        owner = self.owner_of_file(path, site_root)
        if owner is not None:
            return owner
        dist = self.top_owner.get(top)
        if dist is not None and dist.site_root == site_root:
            return dist
        for candidate in self.dists:
            if candidate.site_root == site_root and top in candidate.top_level:
                return candidate
        return None

    def script_dirs(self):
        dirs = [self.scripts_dir]
        for root in self.site_dirs:
            sibling = os.path.join(os.path.dirname(root), "Scripts")
            if sibling not in dirs:
                dirs.append(sibling)
        return dirs


_PYD_STATIC_MODULE_INDEX_Z = (
    "eNqNXcmS3DiSvetfOiwzclHqONNdqtHMaDrbJOuqGw0kQQYUJMECwMwIff24A1wcG0MHSeHvOUEsDsfmoF6//O/hP+vmsxzMZ9Hx"
    "D68od+OXnrX8tZtaMTioj6GpUd/MVIb43yEpJgauvvzTyZMKVf5RXSKo1iH02xhDF9F8Z622wmdhIoXPnYggWrTPY/Tmz4ZH2O9l"
    "lOffa4usKf0umkhF9OPvitWCkzci+Mo6bgx5VokyVXX/VTdPKfxLNegYkxHUxwjI26+/n+SoidhTQXZSbeI/FHv3peMm/jac2FCR"
    "hNeSLZLhJC1sgU2CGio36SszJyLJmlNJjYT8J837XKUUoAn9i7zwG/9r4l52v50kKdw3w4j29zP5rdigG6n6DfpjrVkTVfZoqhD7"
    "75G3x/9JoSnsVXHNjSvl1+pLzaJW/yqiV3xNJPZ1jIzjq4568Ou3tZVDCwU5MqbXqo4h33O8xh37tW4S0CtTejaRV3FhUW97HaIy"
    "vY5xjnSco+t/VBXXrg7/JSNv8K2NoVHUPMrBt2kIoe9s8WnfWxaRomlS2Oqu/mCd31f+4OVr+MQffZTIn//+fpr6yCf8WUbV8Wdc"
    "Q0XRgy8uCieUYmDq6n7XfFS8YnMXKgQ8KIbWE6rZPyxyYzyxX3rcCqz9dUGM60yFOYsBXELRiKGem70w13F94WRE5369caWFnDP/"
    "zsvR/mo4MxN0DisoPkplPjB9HSohtyIuQMk0L/gbOGHtY83kEvFAPZWjktZkPNwwfd6gSg7aMJpiJZWEbA8kveCd/FLx0UBhNgh9"
    "CTPFiXcjlHODg4x1sjpTqV1/Q1ZZZaQKywe4kZXsNgR83kSSVNMw0Fdq3vFUQlp3Nq0NMKxtueI1QRRnPXkkrkG/8gy6UWwzCmko"
    "4ypOg7iEOXkHW5HvOgejyegPUGQsB1bygZUVyEM1KQVPrJUaQ9ARoIVTxFKOBGVOUOr6QwVmiykwcVl/86EWbFjEnlUn2YkylA/1"
    "tatTYEK1Uazn71KdF8ZwbejvzeopiH8VbJBDAlWKXQt4YpS2K2Y0dALXxcgwP8mnSmEawbs68WA5NQ2aXExcDc/B72yMmYp1Xcmw"
    "TySooGIc2kxDldI+8eqsuHljXUzWvGPGJMrIlRpkDKMzS6BK9q7kCQ5yNZoM4TxFRImhkv0IozNPccKkUGipgXWJxM4cvX6TYMDq"
    "qgQqYTYLTjoiQiMnDO93SjPASJa0CVn+gH6cIFbbS3F8fLi/f0kQojp3yYzP5p9KDN2eBRPc1ZzkULBRxBw4t1r2hTnB+xKPQnVX"
    "chpMkhpVCgWHM8ymknhKCzQHcLpVx7TmSY2fSbgTVbJOwKEDnjRMR+kkMVXYB9J939HO/4bcBLYp2oHXN7REhauBiIC+O6UeeIMp"
    "JRR8TjTmYeB4OCZhr9HtVGT+vXETTFdhhNGVEItwAsd45tdFHNnAu0WAJaUZYbSoy/5Qg8nbH+0w2X8H+OtDLbSxQ9ih6PVbhX0c"
    "5oWK4ExVJ/HG3dxog8tqHBPaqRSqvqaS7Hsw1Rg5lAjl8MLlP0P2WmQ5NfZZDmpWDOmXTqKrc3hRoc/JkVDpWW68ZildKTFC/4x5"
    "O1yk8I7DeJ/A5dCINkFgWWEMyzNFzQzboXnbgl9v5I7KCaYn6NjyGum6W9h8NSjeAuab1kzpjOlMIw4dHhFVjeJUvLZgEykrrnk5"
    "tZ48hn2iFiqGvHzBEC69ugFb4YNdaWxYw4bqWrTcyJE+20CGwuQR6/xX4DR9k7BTf0qUJtPZ9cjeaVb0VUc1hu5KhzLMvke7HArx"
    "eU6X9CFEI+z7IRV2/4j3PUBE+04gomM/QFUCVxBSoTeIeN8hRLTnEyI27g9EJfQMlAqcA6X6THHSbU25vWe9jkSZbJ8iSonuRNm4"
    "Z3lsrulS3YvQqS4V0F027diZxmToTxMasb9MKGUNLO81iZLvEgiR8w6Byr5Gwi0TVucbJ3Q2lMr5HUfjvMa2TprGZfyNTEcDA+Wy"
    "BrHsCu2RsLCphd3QolpxfnOZDN4evzJ6D4cleIfLf5yo1gWs12EqPIPOutxkFdcwuNs5U1Zidb0BsJKqrnZPwiH48/mxF/0CVCd8"
    "xiyShCXMYGCgZe2arMuFWjIwD3hOaDivvTy0fOCKGbnILree4KxLXWdQGPfAkmTPtcazhVnasoo/D2wcO6wjrEAKT7WQFCBltrLo"
    "/TQTrzn0U2cElMZQcJBDEkcDmGWvAlyVz8JfkxyVIGVwe0u2RnH1c4D1CsOVFkHsSmCTXYsV2AQVhUX7FIins65oSuXPY/QYNnfP"
    "RoqMdw8fPfn+7u45AI4BcH98CoDHOx84PkXAfQgcQ+AhBB5D4CkEnkPgYwi8eMDxo/+Sx6P/jsegMp7u/HJ8PAZyoP/xo5/Fl6Ae"
    "XoJSvzyF+s+B/DGQ/fK8PAfpP98HcvC+54dAfgzkID/PQX6eP/nyx+D5oPyfHvz3f3r0n//k1Q+fquKH0MXx7u4xhi93x/uHEB4D"
    "4KwI0Jb3L3cPdx5yfLg/esCZSCd+ifrMaSyUBJdIK/70kwiiHhgVtTzeHY9+1jawuE/DxwzsVwVhHtKw9UsR4VULgC8vT5/CnDjs"
    "LgUmNR9S4GMKfEqBzwnwmMBSr0m9JfWS1Ds+JrCXBEYN9Yc8sZLIZyleChUCJgQmCvy8v3uk7+lgFBu8NuhZBQsrVooqACsYlPmk"
    "ZAgrCWnAmiCAr0p0XZRIg9tYAdYqzs8BJire4XaOj9rcHgPQ9osUFmfKTOos9ImipTdcSd4TaWRdLyk9GvDm3oAwTsPVbuRtkBtv"
    "ox6s2Puy61dwXbGRPqOk8U1Zn0Rj0N+ksLA/rkTonAzoPnuDxTTUvBEDrz0sk6vJNH4PcUBRxkpFF2Kez3VA/CBg0YMfA/kllAsN"
    "E3iCTVFd/4SFzQyeTI+zRyOMgCmOleap0smY8QBrbCDn31KeBf/BFBW1E+ABmCB/ED3uRuAZVlFKaWAGCfOYFGiXiHhMQVg8wdsk"
    "PGPAOKIrxbhhdmm3QYprOakK8rFhdi7/Q8vhACXEabET5jmyE6At8UjUCUbK7gMs1/DQetmrWsQTdLMOZ9a9Fpi4hsV/z1ZpiS6Z"
    "ZTvjdHNRd5g4pzi4Y8oUlXyknvr+mkb3kmukOs9NEVIwrx8jcF5E6IgYsUZicORDge/YoTKvdwp27QkrHi0uuxputz7SmM9nQ3w+"
    "7A5hWKlN6WpajKbQMNVOZHblwVSrc0LBPlfjaZdU1wzrThFi0i6/I/Q6VCclB/GTR5w152Hqx+uhWPaDigXABaoS5YSH+fZAcMbb"
    "TpZ4CDiL43XesoDCxNDhBH35bxZPseT333QvzzylNJ+UJV6DDP7ZsDn4w5MOBSyKi1pW7tApIu0Jdie2ly8MLpesM9MhU2MLJJ+x"
    "G1S4ascoGGFX+oGGXSMLGOpx8ReSQ7lV9IphCetidQgBDf6mA78awSccUnwQlvrTuGDLRoQTXS3gQWQgLxXkDlJjdotgiSnF7VKd"
    "HENHOuh0C1ube0rO4COcd7yHQeRd6N3HcUYyTt3NvGhu97WHdl/J7NIwUtxKwUBOtBHQbntqnikTHDutMNedRzsBw1/8JG39DXW7"
    "/0mURnhkmp/uCt9ubbrF+wvtTvd9f6ml6YbjbjNRxZsNRrcEodPWbvvJaeF+HzOecMA93HGrrAUd+fj4eOeD4/Xh7CO0kWaIthCF"
    "lm16LwdDY0N6FlFx8tM5woG/oy/M4YE/mXltq8PDbKeMkaKindURJGKNwktAiQfi7IwpH+LmJGv/WTuUuTby6ycgJxtNSEmYDGBo"
    "RdF0rE08q2zzQteMKS362gfsgLKG3QUUxjFMaFaJpGxNLdt/lHAPzDNFj8CCxCnZUsKqZ6Btfqhm5+6pwvoDqzZqSQ72OtngGopi"
    "vBGIOFR58NxNXKgbIeatX15YjIwkMwvz5174eYdJDu5GUmRtOIomsjFDkalJKLgStQ/CSGy30Ankd7MFwM7Uk76NOA6jUWGjZnAd"
    "sugkdB6eYPiF2eiaQ2UjfuL3B2q2smDQD/020bW9P9O1qPsuqxzjN5Hn8lu7VMvS2LMqyVUl/NqKlGwXb1i1m5Tr33sakYFTB8i0"
    "c+AdbocMrY3EKuZziv1HYP1tMk25HJHOHWkOC82ojRPOlsENwwpO7Sit4cYZlUkb2fuznUjH2k+GhKGJGzxuyNAZB+Cf2tro7R2D"
    "qrsRli45MhwU6Bhu/UyOVArnRdlnL9Bg5v74kuGzbonoJH0Q4U+sa7KUPhlWdrmkMfz8smtyVmObz0W04X3hYqfzXYo4hZyGHNpa"
    "TvmMxqMrJSEP6EA7Nu5ozEdcWYU+/3TSuxOFoRYm24EGPj7dYTRlL/fMMzFYxOxeD0sOIYTf80VbuHyaT4xE/sG7wpV51gDc1Kyo"
    "TN7OZpXElClSmqOJ91TEAA5NmF2dcIIVKexV2M7wukal1jtU0ct6ylr7EmWaZqdwykO5nVK5mRirqkmxbEdwSi7E+pLTmUNRCRu9"
    "NzHts8aLASROXgMJQjne0yGUhklrV6SfgzbdAhlC8heYAuPcInYOE83gBzYZaUNLcgpb3FdWw8Z17bIutGtfBXdN9zXWzaxboZ83"
    "tFSV1fBWADm6yLfFrFfzN97JMcuv8Z85hSUo6ga/X69e8NQtpSV+KqenM1YyvEE3ge62TSKCoNAIHKdk0WEkr4qcuW4BaCHTZBtj"
    "ZQ6s1LIxewqq32HtWv+vHQU+vAklB9wq2dFqph8wC5p2NNpPT3vssPfsaZwuO7Qo90qI64Vuh+/YiV93+F6MeoceWLvHyoHv0W87"
    "JEz+T81urY17r9bTjkEd3ljC4nGBnrd4W5F5Xw299QjLgQQ+cHvvbBs2/UjkEOtB8/3hmH9TL3RVkIOGXChzis2Sw3gtxnNbZLyk"
    "24JYDzBSvRXbK58+XXJ7wdM4TU86DTpC34gc3lHaH0JzirYa9rR3PRpdRWUrJKVUpPxAUjHdq5Oq0EMbuf/+XbsPomR36JuW6+nm"
    "jJiuLfaN0pv15idfftBs1t78aNOZldX26xAezCA2ufuLMzCtW6/NcZ3S4M/tFqiHLXshHsymC03UYhWsUCGF0QfLQk3b5pjD4kft"
    "DlxCE89LwTLwzi/Fa8HaQa7LB4vhX0cf+XQHC4U4VXz9UU+lomCkRb2BA659iatgilEHsAHLHhyGJlQm2g6LFO2mmbXw8SrLHzk1"
    "rWEdW3tnfKFOiZe9o1PPUGu5AZujcbuo2tbkEU/3SxMkWue6N5NTy7Qs3VWSVa5qm2O1bTjEZGgIhDyL1RmGVC8uPMvZBWex9bVQ"
    "YbvUnOb/miRu4tyq2mgzIFbA+5y/kI5T81aiGSU0z/ZWSuBW8ehyX0nxrIbmPSx7O4kRGd26txBpYbxChtoz6GzXJJc8C7yOjUd0"
    "sRLx8RadNPe9xjp7h18YYV+ducmB4QEXsu6siACec2n8075Vnnchw2ep1QU52ZZjNjwKV14u8oSiQmJ8kqaQHxVgg6fsBjyrQ0jj"
    "fTYdonM4P4HdtykokNirRfwEg5tsFX4CYgPtvmkBLY639DcYeqgYKDCwITzBtfB4FZLIo+yug+zF2iYu0qtKPasrQXZjXEzW1lZW"
    "DnevLGhw9zDOMm3YVZ5PcZLNQxXilqJs3GjRAYrXfiEbNWWoELeqd6sKKr+CKoV55igUz7wpsoMb2/eBStI6wg32TK3PGjKN48Uh"
    "c8nkLDI0OuFL25w3FlTnUuSaPWmM/m7xjfSjQSLgkwYauNKsrc5Xs95lLfqdNNyhv723mOTtnJOESoU0mQVbKv2+1EtSKYPDVgU9"
    "Y1jCNrd3kOAYJyyH6ymqY9iGQBkeEAll3z9YyO/1G5Q9bouVUm/as4GerT8OJR+q0yaSfTCQYDGq1hA0kHv/eAIQWiAQaWEWkVwW"
    "TRGJEvoKYSZo34vyQ49pYDVNS7pfI57Rz5+42CYRM0/NBCHRc+Xia5TQJDGzDa4gKHFJyBht4YSI8St1Qf269dD19DaToOcF0VXT"
    "6XZSrWf6jFGmN9NzoG+CacXwbC+p5R/OJVWixou85AbYK45X4ioIBc6ivMJC+y2mTlz1W3+OiSJBdayd8PJigoEp81CnmL2c409q"
    "b4Si9kFgaiAhvF4ezxXZu0fuPu+yp5OtoVin2NfK1xtVylbh3miZV8tUbHiIuzmAtJJbS8wq7nM8noC3DiYb7DsvnHRAe8vjBdxC"
    "gZpGuPOEestJWotG48QacUhRpIPfR2K3XxaoeVuoYeG2u74+3pv7T58ePgboWLXPjyF2Ep28hCB+Yiksq26q8GmYVuWy0ONWQu1j"
    "idqhHYpCB3JM5eHLlwu22M6YzlSxF4YyZzpdU3uaxDnq7FMpQ41oGmuzqxP744T6bRXN4wj2hBa5AkAbDMmtSmfpgJ34bStGCNsr"
    "OvPd8owGNBY9M4543Fj03WVSxbuCEGms+0HiJ8++iXqshbQ+ag2zK2z8UaiTqCXPrj1s3UxL12dmUr7QIeb9nheieH5bxHgYsuCN"
    "Dz+vy9fgItKbavnTiPEarHqpc5/KDi9YrGFSnq1m3+Yf2hPinamBHIh5gfnzzYr+ipv/7vuoHuE1kIO8yiOQ9TtgLhojMIQ5gdGs"
    "U6WsnovEHFy4MTH1PX2yZNrTo3E7e3r+5kBGE9y1Dd7f9hkyitt8+4YiDTXMqESRzRm9Bu+GkC6c0YoiojOKia2IjCbelvT6VV4t"
    "sPacIjZGt6/Ur7G2eQWy5ZlTCif8Gb2hXo30l4qw6OOR269puk0OesnnxnO/0oaJQMGMpjfeZnT8OxU5JfsBxl/RKcbrw75e4hrB"
    "nuZtj+CdHGZ0Fj9Z4PUKLxrWe2Cb2wS34GItoe1HdnK0mgYS7hzznqderG+8wghod1wPRsJsU39QOC+x8fvkiHMDl138uaeuBKvZ"
    "aD/5uSEw4mzCZE6bVHH8TPEmuls7RHZXnleAxPWvGO7/EwkeISR0Wk5zh9tWrKVJ6mXmuCEww5v0fMWRoOvXM1fMFV3/hQ7m4VCX"
    "UNLjJkL9roK9fkSFA54vTr6CSyGAwlQOjf0k9dUHXbE9iMw/Pdx+H5rN+6c+Y7u1B+HG4bbbutwM2E7CV8R+MBqvEPAN8yWcYcBg"
    "ssqYApHwA9WrBBkHR0pk+z3tTdaitZ/c3YAJF+araKvbkxJZdrA/l/FJdyvcx5YvAProcgAN9uzXFGXjGiKfY1acnVNE7gFYhFYY"
    "lH1NkUuToZBLIGwP79u8eKSQosKGIUzQROTrtDjZS1aJPovR+qIUF7eo/cs3FA/OtfHK59vO0vjDttKeAsYG2DsPOzrL1bcdFfxi"
    "f7XEo+/p7RQXf9jrNXsKmrOb+dX4QQr8oO6OzjvMvTfenghPqsNtSjumLYLbk5mF2VFuoh6hc2y0LKWZv37xrluheLN9/mEF5sDX"
    "RZ7H+vmzBwtq87MI831U/uHSdwechcz/Hv4PXPr836UsEPwBR7mK/AIVale/RKcXGJJuhyYK0ZRhjtVRGf6lqXCjON9+HX5zF3e/"
    "wBxjqhOE/e9VIvS7n0gVwq4qNf3tCmQRzS7Lv97d0wWzmsp9mm7B5tZYZfjjxrwFgH+3R9RYLR8wmSXXSv8PAiBQow=="
)

_PYD_STATIC_SUBMODULES = None


def _pyd_static_submodules():
    global _PYD_STATIC_SUBMODULES
    if _PYD_STATIC_SUBMODULES is None:
        raw = zlib.decompress(base64.b64decode(_PYD_STATIC_MODULE_INDEX_Z))
        _PYD_STATIC_SUBMODULES = set(raw.decode("utf-8").splitlines())
    return _PYD_STATIC_SUBMODULES


def module_package(module_name, is_package):
    return module_name if is_package else module_name.rpartition(".")[0]


def _is_tk_import(name):
    return name.split(".", 1)[0] in ("tkinter", "_tkinter")


_UNKNOWN = object()
_PYD_STATIC_INDEX_BYTES = None


def _pyd_static_index_bytes():
    global _PYD_STATIC_INDEX_BYTES
    if _PYD_STATIC_INDEX_BYTES is None:
        _PYD_STATIC_INDEX_BYTES = "\n".join(
            sorted(_pyd_static_submodules())).encode("utf-8")
    return _PYD_STATIC_INDEX_BYTES


def _find_pyd_sibling(pyd_path, suffix):
    base = os.path.basename(pyd_path)
    if not base.lower().endswith(".pyd"):
        return None
    stem = base[:-4]
    logical = stem.split(".", 1)[0]
    names = []
    if logical:
        names.append(logical + suffix)
    exact = stem + suffix
    if exact not in names:
        names.append(exact)
    directory = os.path.dirname(os.path.abspath(pyd_path))
    for name in names:
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate):
            return candidate
    return None


def _is_package_source(path):
    name = os.path.basename(path).lower()
    return (name in ("__init__.py", "__init__.pyw", "__init__.pyd")
            or (name.startswith("__init__.") and name.endswith(".pyd")))


def _pyd_resolve_relative(module_name, is_package, level, rest):
    package = module_package(module_name, is_package)
    if not package or level < 1:
        return None
    for _ in range(level - 1):
        package = package.rpartition(".")[0]
        if not package:
            return None
    return package + "." + rest if rest else package


def _pyd_pyi_handler_catches_import_error(handler):
    if handler.type is None:
        return True
    names = set()

    def collect(node):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Tuple):
            for item in node.elts:
                collect(item)

    collect(handler.type)
    if names & {"ImportError", "ModuleNotFoundError", "Exception",
                "BaseException"}:
        return True
    return any(name.endswith(("ImportError", "ModuleNotFoundError"))
               for name in names)


def _pyd_pyi_handler_reraises(handler):
    def contains_raise(node):
        if isinstance(node, ast.Raise):
            return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.Lambda)):
            return False
        return any(contains_raise(child)
                   for child in ast.iter_child_nodes(node))

    return contains_raise(handler)


def _pyd_pyi_try_is_optional(node):
    return any(_pyd_pyi_handler_catches_import_error(handler)
               and not _pyd_pyi_handler_reraises(handler)
               for handler in node.handlers)


def _pyd_pyi_import_sites(tree):
    sites = []
    try_nodes = (ast.Try,)
    if hasattr(ast, "TryStar"):
        try_nodes = (ast.Try, ast.TryStar)

    def add_import(statement, optional):
        if isinstance(statement, ast.Import):
            for alias in statement.names:
                if alias.name != "__future__":
                    sites.append({"name": alias.name, "fromlist": [],
                                  "level": 0, "optional": optional})
        elif isinstance(statement, ast.ImportFrom):
            if statement.level == 0 and statement.module == "__future__":
                return
            sites.append({
                "name": statement.module or "",
                "fromlist": [alias.name for alias in statement.names],
                "level": statement.level,
                "optional": optional,
            })

    def visit_block(statements, optional):
        for statement in statements:
            visit_statement(statement, optional)

    def visit_generic(node, optional):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.stmt):
                visit_statement(child, optional)
            else:
                visit_generic(child, optional)

    def visit_statement(statement, optional):
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            add_import(statement, optional)
            return
        if isinstance(statement, try_nodes):
            inner_optional = optional or _pyd_pyi_try_is_optional(statement)
            visit_block(statement.body, inner_optional)
            for handler in statement.handlers:
                visit_block(handler.body, optional)
            visit_block(statement.orelse, optional)
            visit_block(statement.finalbody, optional)
            return
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            visit_block(statement.body, False)
            return
        if isinstance(statement, ast.ClassDef):
            visit_block(statement.body, optional)
            return
        visit_generic(statement, optional)

    visit_block(tree.body, False)
    return sites


def _pyd_pyi_import_details(env, stub_path, module_name, is_package,
                            top_level_only=False):
    try:
        with tokenize.open(stub_path) as handle:
            source = handle.read()
        tree = ast.parse(source, filename=stub_path)
    except (OSError, SyntaxError, UnicodeError) as exc:
        log("  ! cannot parse %s, skipped" % stub_path)
        return None

    if top_level_only:
        sites = []
        for statement in tree.body:
            if isinstance(statement, ast.Import):
                for alias in statement.names:
                    if alias.name != "__future__":
                        sites.append({"name": alias.name, "fromlist": [],
                                      "level": 0, "optional": False})
            elif isinstance(statement, ast.ImportFrom):
                if statement.level == 0 and statement.module == "__future__":
                    continue
                sites.append({
                    "name": statement.module or "",
                    "fromlist": [alias.name for alias in statement.names],
                    "level": statement.level,
                    "optional": False,
                })
    else:
        sites = _pyd_pyi_import_sites(tree)

    package_context = module_package(module_name, is_package)

    def is_submodule(base, item):
        full_name = base + "." + item
        if full_name in _pyd_static_submodules():
            return True
        return env.resolve(full_name)[0] != "missing"

    names = set()
    optional = set()

    def add_name(name, is_optional):
        if not name or name.startswith("."):
            return
        if name in names:
            if not is_optional:
                optional.discard(name)
            return
        names.add(name)
        if is_optional:
            optional.add(name)

    for site in sites:
        level = site["level"]
        module_value = site["name"]
        fromlist = site["fromlist"]
        is_optional = site["optional"]
        relative = level > 0
        if relative:
            dots = "." * level
            if package_context:
                if module_value:
                    resolved_base = _pyd_resolve_relative(
                        module_name, is_package, level, module_value)
                    if resolved_base:
                        add_name(resolved_base, is_optional)
                        for item in fromlist:
                            if item != "*" and is_submodule(resolved_base, item):
                                add_name(resolved_base + "." + item, is_optional)
                else:
                    for item in fromlist:
                        if item == "*":
                            continue
                        resolved = _pyd_resolve_relative(
                            module_name, is_package, level, item)
                        add_name(resolved if resolved else dots + item, is_optional)
            elif module_value:
                add_name(dots + module_value, is_optional)
            else:
                for item in fromlist:
                    if item != "*":
                        add_name(dots + item, is_optional)
        elif module_value:
            add_name(module_value, is_optional)
            for item in fromlist:
                if item != "*" and is_submodule(module_value, item):
                    add_name(module_value + "." + item, is_optional)
    return names, optional


def _analyze_pyd_native(env, pyd_path):
    helper = getattr(env, "helper", None)
    if not helper or not os.path.isfile(helper):
        raise RuntimeError("packgo_pack.exe helper not available for .pyd analysis")
    command = [helper, "--pyd-deps", os.path.abspath(pyd_path)]
    try:
        completed = subprocess.run(
            command, input=_pyd_static_index_bytes(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        raise RuntimeError("cannot run .pyd analyzer: %s" % exc)
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(detail or "native analyzer exited with code %d"
                           % completed.returncode)
    try:
        payload = json.loads(completed.stdout.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise RuntimeError("native analyzer returned invalid JSON: %s" % exc)
    if not isinstance(payload, dict) or not payload.get("ok"):
        error = (payload.get("error") if isinstance(payload, dict)
                 else None) or "unknown native analyzer error"
        raise ValueError(error)
    analysis = payload.get("analysis")
    if not isinstance(analysis, dict):
        raise RuntimeError("native analyzer returned malformed analysis")
    return analysis


def _scan_native_pyd_details(env, pyd_path, module_name, is_package):
    analysis = _analyze_pyd_native(env, pyd_path)
    internal = set(analysis.get("modules") or ())
    names = set()
    optional = set()
    for dep in analysis.get("dependencies") or ():
        if not isinstance(dep, dict):
            continue
        name = dep.get("name") or ""
        if not name:
            continue
        if name.startswith("."):
            dots = len(name) - len(name.lstrip("."))
            level = dep.get("level") or dots
            resolved = _pyd_resolve_relative(
                module_name, is_package, int(level), name.lstrip("."))
            if not resolved:
                continue
            name = resolved
        if name in internal:
            continue
        is_optional = bool(dep.get("optional"))
        if name in names:
            if not is_optional:
                optional.discard(name)
            continue
        names.add(name)
        if is_optional:
            optional.add(name)
    return names, optional


def _scan_pyd_import_details(env, path, module_name, is_package,
                             top_level_only):
    sibling = _find_pyd_sibling(path, ".py")
    if sibling is not None:
        return scan_import_details(
            env, sibling, module_name, is_package, top_level_only)
    stub = _find_pyd_sibling(path, ".pyi")
    if stub is not None:
        details = _pyd_pyi_import_details(
            env, stub, module_name, is_package, top_level_only)
        return details if details is not None else (set(), set())
    if getattr(env, "analyse_pyd", False):
        try:
            return _scan_native_pyd_details(env, path, module_name, is_package)
        except Exception as exc:
            log("  ! cannot analyse %s: %s" % (path, exc))
            return set(), set()
    return set(), set()


def scan_imports(env, path, module_name, is_package, top_level_only=False):
    names, _optional = scan_import_details(
        env, path, module_name, is_package, top_level_only)
    return names


def scan_import_details(env, path, module_name, is_package, top_level_only=False):
    key = (path, module_name, is_package, top_level_only)
    if key not in env._imports:
        env._imports[key] = _scan_imports(
            env, path, module_name, is_package, top_level_only)
    return env._imports[key]


def _eval_value(node, module_name):
    if node is None:
        return _UNKNOWN
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id == "__name__":
            if module_name == "__main__":
                return "__main__"
            return _UNKNOWN
        if node.id == "TYPE_CHECKING":
            return False
        return _UNKNOWN
    if isinstance(node, ast.Attribute):
        if isinstance(node.value, ast.Name):
            base = node.value.id
            if base == "sys":
                if node.attr == "platform":
                    return "win32"
                if node.attr == "version_info":
                    return sys.version_info
            elif base == "os" and node.attr == "name":
                return "nt"
            elif base == "typing" and node.attr == "TYPE_CHECKING":
                return False
        owner = _eval_value(node.value, module_name)
        if owner is _UNKNOWN:
            return _UNKNOWN
        try:
            return getattr(owner, node.attr)
        except (AttributeError, TypeError):
            return _UNKNOWN
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        values = []
        for item in node.elts:
            value = _eval_value(item, module_name)
            if value is _UNKNOWN:
                return _UNKNOWN
            values.append(value)
        if isinstance(node, ast.Tuple):
            return tuple(values)
        if isinstance(node, ast.List):
            return values
        try:
            return set(values)
        except TypeError:
            return _UNKNOWN
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            value = _eval_value(node.operand, module_name)
            if value is _UNKNOWN:
                return _UNKNOWN
            return not bool(value)
        value = _eval_value(node.operand, module_name)
        if value is _UNKNOWN:
            return _UNKNOWN
        try:
            if isinstance(node.op, ast.USub):
                return -value
            if isinstance(node.op, ast.UAdd):
                return +value
            if isinstance(node.op, ast.Invert):
                return ~value
        except TypeError:
            return _UNKNOWN
        return _UNKNOWN
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            result = True
            unknown = False
            for item in node.values:
                value = _eval_value(item, module_name)
                if value is _UNKNOWN:
                    unknown = True
                    continue
                if not value:
                    return value
                result = value
            return _UNKNOWN if unknown else result
        if isinstance(node.op, ast.Or):
            result = False
            unknown = False
            for item in node.values:
                value = _eval_value(item, module_name)
                if value is _UNKNOWN:
                    unknown = True
                    continue
                if value:
                    return value
                result = value
            return _UNKNOWN if unknown else result
        return _UNKNOWN
    if isinstance(node, ast.Compare):
        left = _eval_value(node.left, module_name)
        if left is _UNKNOWN:
            return _UNKNOWN
        for op, comparator in zip(node.ops, node.comparators):
            right = _eval_value(comparator, module_name)
            if right is _UNKNOWN:
                return _UNKNOWN
            result = _compare_values(left, op, right)
            if result is _UNKNOWN:
                return _UNKNOWN
            if not result:
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        state = _condition_state(node.test, module_name)
        if state is None:
            return _UNKNOWN
        return _eval_value(node.body if state else node.orelse, module_name)
    if isinstance(node, ast.Call):
        if (isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "platform"):
            if not node.args and not node.keywords:
                if node.func.attr == "system":
                    return "Windows"
                if node.func.attr == "machine":
                    return "AMD64"
        if isinstance(node.func, ast.Attribute) and not node.keywords:
            owner = _eval_value(node.func.value, module_name)
            if isinstance(owner, str) and node.func.attr in (
                    "startswith", "endswith", "lower", "upper"):
                args = [_eval_value(arg, module_name) for arg in node.args]
                if any(arg is _UNKNOWN for arg in args):
                    return _UNKNOWN
                try:
                    return getattr(owner, node.func.attr)(*args)
                except TypeError:
                    return _UNKNOWN
        return _UNKNOWN
    return _UNKNOWN


def _compare_values(left, op, right):
    try:
        if isinstance(op, ast.Eq):
            return left == right
        if isinstance(op, ast.NotEq):
            return left != right
        if isinstance(op, ast.Lt):
            return left < right
        if isinstance(op, ast.LtE):
            return left <= right
        if isinstance(op, ast.Gt):
            return left > right
        if isinstance(op, ast.GtE):
            return left >= right
        if isinstance(op, ast.In):
            return left in right
        if isinstance(op, ast.NotIn):
            return left not in right
        if isinstance(op, ast.Is):
            return left is right
        if isinstance(op, ast.IsNot):
            return left is not right
    except TypeError:
        return _UNKNOWN
    return _UNKNOWN


def _condition_state(node, module_name):
    value = _eval_value(node, module_name)
    if value is _UNKNOWN:
        return None
    try:
        return bool(value)
    except Exception:
        return None


def _catches_import_error(node):
    if node is None:
        return True
    if isinstance(node, ast.Name):
        return node.id in (
            "ImportError", "ModuleNotFoundError", "Exception", "BaseException")
    if isinstance(node, ast.Attribute):
        return node.attr in (
            "ImportError", "ModuleNotFoundError", "Exception", "BaseException")
    if isinstance(node, ast.Tuple):
        return any(_catches_import_error(item) for item in node.elts)
    return False


def _scan_imports(env, path, module_name, is_package, top_level_only):
    if path.lower().endswith(".pyd"):
        return _scan_pyd_import_details(
            env, path, module_name, is_package, top_level_only)
    names = set()
    required_names = set()
    optional = set()
    try:
        with open(path, "rb") as handle:
            source = handle.read()
    except OSError:
        return names, optional
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError:
        log("  ! cannot parse %s, skipped" % path)
        return names, optional

    def add_name(name, required):
        if not name or name.startswith("."):
            return
        names.add(name)
        if required:
            required_names.add(name)
        else:
            optional.add(name)

    def add_import(node, required):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add_name(alias.name, required)
            return
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                package = module_package(module_name, is_package)
                for _ in range(node.level - 1):
                    package = package.rpartition(".")[0]
                base = (package + "." + base) if base else package
                if base:
                    add_name(base, required)
                if not node.module:
                    for alias in node.names:
                        if alias.name != "*":
                            add_name(base + "." + alias.name, required)
            elif base:
                add_name(base, required)
                for alias in node.names:
                    candidate = base + "." + alias.name
                    if env.resolve(candidate)[0] != "missing":
                        add_name(candidate, required)
            return
        if isinstance(node, ast.Call):
            func = node.func
            literal = None
            if isinstance(func, ast.Attribute) and func.attr == "import_module":
                if node.args and isinstance(node.args[0], ast.Constant):
                    literal = node.args[0].value
            elif isinstance(func, ast.Name) and func.id == "__import__":
                if node.args and isinstance(node.args[0], ast.Constant):
                    literal = node.args[0].value
            if isinstance(literal, str):
                add_name(literal, required)

    if top_level_only:
        for node in tree.body:
            add_import(node, True)
        return names, set()

    def visit_expr(node, required):
        if node is None:
            return
        if isinstance(node, ast.Lambda):
            visit_expr(node.args, required)
            visit_expr(node.body, False)
            return
        if isinstance(node, ast.Call):
            add_import(node, required)
        for child in ast.iter_child_nodes(node):
            visit_expr(child, required)

    def walk_statements(nodes, required):
        for node in nodes:
            walk_statement(node, required)

    def walk_statement(node, required):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            add_import(node, required)
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                visit_expr(decorator, required)
            visit_expr(node.args, required)
            if node.returns is not None:
                visit_expr(node.returns, required)
            walk_statements(node.body, False)
            return
        if isinstance(node, ast.ClassDef):
            for expr in node.bases:
                visit_expr(expr, required)
            for keyword in node.keywords:
                visit_expr(keyword, required)
            for decorator in node.decorator_list:
                visit_expr(decorator, required)
            walk_statements(node.body, required)
            return
        if isinstance(node, ast.If):
            visit_expr(node.test, required)
            if isinstance(node.test, ast.Constant):
                if node.test.value:
                    walk_statements(node.body, required)
                    walk_statements(node.orelse, False)
                else:
                    walk_statements(node.body, False)
                    walk_statements(node.orelse, required)
                return
            state = _condition_state(node.test, module_name)
            if state is True:
                walk_statements(node.body, required)
            elif state is False:
                walk_statements(node.orelse, required)
            else:
                walk_statements(node.body, False)
                walk_statements(node.orelse, False)
            return
        if isinstance(node, ast.Try) or node.__class__.__name__ == "TryStar":
            catches = any(_catches_import_error(handler.type)
                          for handler in node.handlers)
            if catches:
                walk_statements(node.body, False)
                for handler in node.handlers:
                    walk_statements(handler.body, False)
                walk_statements(node.orelse, False)
            else:
                walk_statements(node.body, required)
                for handler in node.handlers:
                    walk_statements(handler.body, False)
                walk_statements(node.orelse, required)
            walk_statements(node.finalbody, required)
            return
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                visit_expr(item.context_expr, required)
                if item.optional_vars is not None:
                    visit_expr(item.optional_vars, required)
            walk_statements(node.body, required)
            return
        if isinstance(node, (ast.For, ast.AsyncFor)):
            visit_expr(node.iter, required)
            walk_statements(node.body, False)
            walk_statements(node.orelse, False)
            return
        if isinstance(node, ast.While):
            visit_expr(node.test, required)
            walk_statements(node.body, False)
            walk_statements(node.orelse, False)
            return
        if node.__class__.__name__ == "Match":
            visit_expr(node.subject, required)
            for case in node.cases:
                if getattr(case, "guard", None) is not None:
                    visit_expr(case.guard, False)
                walk_statements(case.body, False)
            return
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                visit_expr(child, required)

    walk_statements(tree.body, True)
    return names, optional - required_names


def copy_tree(src, dst, skip_top=None, skip_any=None, skip_file=None):
    copy_batch(_tree_files(src, dst, skip_top, skip_any, skip_file))


def copy_tree_payload(payload, src, dst, skip_top=None, skip_any=None,
                      skip_file=None):
    if not os.path.isdir(src):
        return
    dst = dst.replace("\\", "/").strip("/")
    payload.add_batch(
        (full, posixpath.join(dst, rel) if dst else rel)
        for full, rel in _tree_entries(src, skip_top, skip_any, skip_file))


def _tree_files(src, dst, skip_top, skip_any, skip_file):
    for full, rel in _tree_entries(src, skip_top, skip_any, skip_file):
        yield full, os.path.join(dst, *rel.split("/"))


def _tree_entries(src, skip_top, skip_any, skip_file):
    skip_top = skip_top or set()
    skip_any = skip_any or {"__pycache__"}
    for root, dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = [d for d in dirs
                   if d not in skip_any and not (depth == 0 and d in skip_top)]
        for name in files:
            if name.endswith(".pyc"):
                continue
            if skip_file and skip_file(name):
                continue
            sub = name if rel == "." else posixpath.join(
                rel.replace(os.sep, "/"), name)
            yield os.path.join(root, name), sub


def _build_stdlib_zip_data(env):
    lib = env.stdlib
    archive_name = "python%s.zip" % env.version_tag
    count = 0
    try:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=6) as bundle:
            for root, dirs, files in os.walk(lib):
                rel = os.path.relpath(root, lib)
                depth = 0 if rel == "." else rel.count(os.sep) + 1
                dirs[:] = [d for d in dirs
                           if d != "__pycache__" and not (depth == 0 and d in SKIP_LIB_TOP)]
                for name in files:
                    if name.endswith((".pyc", ".pyo")):
                        continue
                    full = os.path.join(root, name)
                    arc = os.path.relpath(full, lib).replace(os.sep, "/")
                    bundle.write(full, arc)
                    count += 1
    except OSError:
        return None
    return archive_name, buffer.getvalue(), count


def build_stdlib_zip(env, payload):
    packed = _build_stdlib_zip_data(env)
    if packed is None:
        return None
    archive_name, data, count = packed
    payload.add_bytes(".runtime/" + archive_name, data)
    log("  + %s (%d files, %.1f MB)" % (archive_name, count,
                                        len(data) / 1048576.0))
    return archive_name


def split_runtime_spec(value):
    if not value:
        return []
    value = value.replace(";", ",")
    return [item.strip().strip('"') for item in value.split(",")
            if item.strip().strip('"')]


def parse_include_modules(values):
    if isinstance(values, str):
        values = [values]
    modules = []
    for value in values or ():
        for item in str(value).split(","):
            name = item.strip()
            if not name or not all(part.isidentifier()
                                   for part in name.split(".")):
                raise ValueError("invalid include module name: %s" % item)
            if name not in modules:
                modules.append(name)
    return modules


def discover_runtime_roots(env, main_script, extra_spec="", asset_sources=(),
                           include_modules=()):
    roots = set()
    errors = []
    queue = deque()
    seen_modules = set()
    seen_files = set()

    # Optional GUI functions in otherwise CLI-only dependencies can pull in all
    # of Tcl/Tk. Keep conservative discovery unless the caller opts out.
    exclude_tk = False
    extras = set()
    for item in split_runtime_spec(extra_spec):
        if item == '-tkinter':
            exclude_tk = True
            continue
        if item.lower().endswith((".pyd", ".dll")):
            raw = os.path.normpath(item)
            found = None
            if os.path.isabs(raw):
                found = raw if os.path.isfile(raw) else None
            else:
                for base in (env.runtime_prefix, env.dll_dir):
                    candidate = os.path.join(base, raw)
                    if os.path.isfile(candidate):
                        found = candidate
                        break
            if found:
                roots.add(found)
            else:
                errors.append("extra runtime file not found: " + item)
        else:
            extras.add(item)
            queue.append(item)

    for name in scan_imports(env, main_script, "__main__", False):
        queue.append(name)
    for name in include_modules:
        parts = name.split(".")
        for index in range(1, len(parts) + 1):
            queue.append(".".join(parts[:index]))

    for path, rel in asset_sources:
        identity = _asset_module_identity(rel)
        if identity is None:
            continue
        module_name, is_package = identity
        for name in scan_imports(env, path, module_name, is_package):
            queue.append(name)

    planned_dists = getattr(env, "planned_dists", None)
    while queue:
        dotted = queue.popleft()
        if not dotted or dotted in seen_modules:
            continue
        seen_modules.add(dotted)
        if exclude_tk and dotted.split('.')[0] in ('tkinter', '_tkinter'):
            if dotted in extras:
                errors.append('conflicting runtime options: -tkinter and ' + dotted)
            continue
        for extension in RUNTIME_EXTENSION_TRIGGERS.get(dotted.split(".")[0], ()):
            queue.append(extension)
        kind, path, root = env.resolve(dotted)
        if kind == "builtin":
            continue
        if kind == "missing":
            if dotted in extras:
                errors.append("extra module not found: " + dotted)
            continue
        if kind == "site" and planned_dists is not None:
            owner = env.owner_of_module(dotted, path, root)
            if owner is None or (owner.site_root, norm_dist(owner.name)) not in planned_dists:
                continue
        lower = path.lower() if path else ""
        if lower.endswith(".pyd"):
            if kind == "stdlib":
                roots.add(path)
                continue
            if path in seen_files:
                continue
            seen_files.add(path)
            is_package = _is_package_source(path)
            for name in scan_imports(env, path, dotted, is_package):
                queue.append(name)
            continue
        if not lower.endswith(".py"):
            continue
        if path in seen_files:
            continue
        seen_files.add(path)
        is_package = _is_package_source(path)
        top_level_only = kind == "stdlib"
        for name in scan_imports(env, path, dotted, is_package,
                                 top_level_only=top_level_only):
            queue.append(name)

    return roots, errors


def build_runtime_plan(env, roots):
    items = split_runtime_spec(roots) if isinstance(roots, str) else list(roots)

    candidates = {}
    for base, prefix in ((env.runtime_prefix, ""), (env.dll_dir, "DLLs")):
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            lower = name.lower()
            is_runtime = lower.endswith((".dll", ".pyd"))
            if base == env.runtime_prefix and lower in ("python.exe", "pythonw.exe"):
                is_runtime = True
            if not is_runtime:
                continue
            path = os.path.join(base, name)
            if not os.path.isfile(path):
                continue
            rel = posixpath.join(prefix, name) if prefix else name
            candidates.setdefault(lower, (path, rel))

    def locate(item):
        raw = os.path.normpath(item)
        if os.path.isabs(raw):
            found = raw if os.path.isfile(raw) else None
        else:
            found = None
            for base in (env.runtime_prefix, env.dll_dir):
                for suffix in ("", ".dll", ".pyd", ".exe"):
                    candidate = os.path.join(base, raw + suffix)
                    if os.path.isfile(candidate):
                        found = candidate
                        break
                if found:
                    break
        if not found:
            return None, "not found: " + item
        hit = candidates.get(os.path.basename(found).lower())
        if hit is None:
            return None, "not a runtime DLL/pyd: " + item
        return hit, None

    errors = []
    seeds = []
    for name in ("python.exe", "pythonw.exe", "python3.dll",
                 "python%s.dll" % env.version_tag,
                 "vcruntime140.dll", "vcruntime140_1.dll"):
        hit = candidates.get(name.lower())
        if hit is not None:
            seeds.append(hit)
    if "python%s.dll" % env.version_tag not in candidates:
        errors.append("runtime core missing: python%s.dll" % env.version_tag)
    for item in items:
        hit, error = locate(item)
        if error:
            errors.append(error)
        else:
            seeds.append(hit)
    if errors:
        return None, errors

    plan = {"files": {}, "tcl": False}
    seen = set()
    queue = list(seeds)
    while queue:
        path, rel = queue.pop(0)
        key = path.lower()
        if key in seen:
            continue
        seen.add(key)
        plan["files"][path] = rel
        if os.path.basename(path).lower() == "_tkinter.pyd":
            plan["tcl"] = True
        for dependency in pe_imports(path):
            hit = candidates.get(dependency)
            if hit is not None and hit[0].lower() not in seen:
                queue.append(hit)
    return plan, []


def copy_runtime(env, payload, need_tk, runtime_plan=None):
    payload.ensure_dir(".runtime")
    payload.ensure_dir(".runtime/DLLs")
    if runtime_plan is None:
        batch = []
        for name in sorted(os.listdir(env.runtime_prefix)):
            lower = name.lower()
            if lower in ("python.exe", "pythonw.exe") or lower.endswith(".dll"):
                source = os.path.join(env.runtime_prefix, name)
                if os.path.isfile(source):
                    batch.append((source, ".runtime/" + name))
        payload.add_batch(batch)
        copy_tree_payload(payload, os.path.join(env.runtime_prefix, "DLLs"),
                          ".runtime/DLLs")
    else:
        log("  + runtime DLL closure (%d files)" % len(runtime_plan["files"]))
        payload.add_batch((path, ".runtime/" + rel)
                          for path, rel in sorted(runtime_plan['files'].items()))
    stdlib_zip = build_stdlib_zip(env, payload)
    tcl = os.path.join(env.runtime_prefix, "tcl")
    need_tcl = need_tk or bool(runtime_plan and runtime_plan.get("tcl"))
    if need_tcl and os.path.isdir(tcl):
        copy_tree_payload(payload, tcl, ".runtime/tcl",
                          skip_top=TCL_SKIP_TOP, skip_any=TCL_SKIP_ANY,
                          skip_file=_skip_tcl_file)
    pth = ".runtime/python%s._pth" % env.version_tag
    lines = [stdlib_zip or "Lib", "DLLs", "..", "..\\site-packages", "..\\Scripts"]
    content = ("\n".join(lines) + "\n").replace("\n", "\r\n").encode("utf-8")
    try:
        payload.add_bytes(pth, content)
    except OSError:
        if not isinstance(payload, DirPayload):
            raise


def copy_business(env, payload, source):
    rel = os.path.relpath(source, env.script_dir)
    if rel.startswith(".."):
        log("  ! business module outside the script folder: %s" % source)
        return False
    if os.path.isdir(source):
        copy_tree_payload(payload, source, rel)
    else:
        payload.add_file(source, rel.replace(os.sep, "/"))
    return True


RESERVED_ASSET_TOPS = {".runtime", "site-packages", ".site-packages",
                       "Scripts", "main.py"}


def split_asset_specs(values):
    specs = []
    for value in values or []:
        for item in value.replace(";", ",").split(","):
            item = item.strip().strip('"')
            if item:
                specs.append(item)
    return specs


def _asset_tree_link_error(root, base, spec):
    for current, dirs, files in os.walk(root, followlinks=False):
        for name in list(dirs) + files:
            path = os.path.join(current, name)
            if not _is_reparse_point(path):
                continue
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if not _path_within(base, path):
                return "asset link resolves outside the script folder: %s (%s)" % (spec, rel)
            return "asset contains a link: %s (%s)" % (spec, rel)
    return None


def plan_assets(env, specs, output_dir):
    base = os.path.abspath(env.script_dir)
    output_abs = os.path.abspath(output_dir)
    plans = []
    errors = []
    seen = set()
    for spec in split_asset_specs(specs):
        raw = spec
        if not os.path.isabs(raw):
            raw = os.path.join(base, raw)
        raw = os.path.normpath(raw)
        matches = glob.glob(raw, recursive=True)
        if not matches:
            errors.append("asset not found: " + spec)
            continue
        for match in matches:
            full = os.path.abspath(match)
            try:
                rel = os.path.relpath(full, base)
            except ValueError:
                errors.append("asset is outside the script folder: " + spec)
                continue
            if rel == "." or rel == ".." or rel.startswith(".." + os.sep):
                errors.append("asset must be inside the script folder: " + spec)
                continue
            if not _path_within(base, full):
                errors.append("asset resolves outside the script folder: " + spec)
                continue
            rel_posix = rel.replace(os.sep, "/")
            top = rel_posix.split("/")[0]
            if top in RESERVED_ASSET_TOPS:
                errors.append("asset collides with a reserved core path: " + spec)
                continue
            try:
                common = os.path.commonpath([full, output_abs])
            except ValueError:
                common = ""
            if os.path.normcase(common) == os.path.normcase(output_abs):
                errors.append("asset matches the output directory: " + spec)
                continue
            if os.path.isdir(full):
                try:
                    inside = os.path.commonpath([full, output_abs])
                except ValueError:
                    inside = ""
                if os.path.normcase(inside) == os.path.normcase(full):
                    errors.append("asset contains the output directory: " + spec)
                    continue
                link_error = _asset_tree_link_error(full, base, spec)
                if link_error:
                    errors.append(link_error)
                    continue
            key = os.path.normcase(full)
            if key in seen:
                continue
            seen.add(key)
            plans.append((full, rel))
    return plans, errors


def asset_python_sources(env, specs, output_dir):
    plans, _errors = plan_assets(env, specs, output_dir)
    sources = []
    for full, rel in plans:
        rel = rel.replace(os.sep, "/")
        if os.path.isdir(full):
            for path, sub in iter_py(full):
                sources.append((path, posixpath.join(rel, sub.replace(os.sep, "/"))))
        elif full.lower().endswith(".py"):
            sources.append((full, rel))
    return sources


def _asset_module_identity(rel):
    rel = rel.replace("\\", "/")
    if not rel.lower().endswith(".py"):
        return None
    parts = rel[:-3].split("/")
    is_package = parts[-1] == "__init__"
    if is_package:
        parts = parts[:-1]
    if not parts or not all(part.isidentifier() for part in parts):
        return None
    return ".".join(parts), is_package


def asset_sources_need_tk(env, asset_sources):
    for path, rel in asset_sources:
        identity = _asset_module_identity(rel)
        if identity is None:
            continue
        module_name, is_package = identity
        for name in scan_imports(env, path, module_name, is_package):
            if _is_tk_import(name):
                return True
    return False


def asset_destination_paths(env, specs, output_dir):
    plans, _errors = plan_assets(env, specs, output_dir)
    paths = set()
    for full, rel in plans:
        rel = rel.replace(os.sep, "/")
        if os.path.isdir(full):
            for _path, sub in _tree_entries(full, None, None, None):
                paths.add(_payload_rel(posixpath.join(rel, sub)).lower())
        elif os.path.isfile(full):
            paths.add(_payload_rel(rel).lower())
    return paths


def copy_assets(env, payload, specs, output_dir):
    plans, errors = plan_assets(env, specs, output_dir)
    if errors:
        return errors

    for full, rel in plans:
        rel = rel.replace(os.sep, "/")
        if os.path.isdir(full):
            copy_tree_payload(payload, full, rel)
        else:
            payload.add_file(full, rel)
    if plans:
        log("  + assets: %d path(s)" % len(plans))
    return []


def copy_dist(env, payload, dist, strip=False, pyqt5_plan=None,
              pyside2_plan=None, pyside6_plan=None, pyqt6_plan=None,
              nicegui_plan=None, opencv_plan=None, onnxruntime_plan=None,
              scipy_plan=None, pywin32_plan=None,
              scripts=False):
    if dist.copied:
        return
    dist.copied = True
    stripped = 0
    minimal2 = bool(pyside2_plan and not pyside2_plan.get("full")
                    and is_pyside2_dist(dist))
    minimal5 = bool(pyqt5_plan and not pyqt5_plan.get("full")
                    and is_pyqt5_dist(dist))
    minimal6 = bool(pyside6_plan and not pyside6_plan.get("full")
                    and is_pyside6_dist(dist))
    minimal6p = bool(pyqt6_plan and not pyqt6_plan.get("full")
                     and is_pyqt6_dist(dist))
    minimal_nicegui = bool(nicegui_plan and not nicegui_plan.get("full")
                           and is_nicegui_dist(dist))
    minimal_opencv = bool(opencv_plan and not opencv_plan.get("full")
                          and is_opencv_dist(dist))
    minimal_onnxruntime = bool(
        onnxruntime_plan and not onnxruntime_plan.get("full")
        and is_onnxruntime_dist(dist))
    minimal_scipy = bool(scipy_plan and not scipy_plan.get("full")
                         and is_scipy_dist(dist))
    minimal_pywin32 = bool(pywin32_plan and not pywin32_plan.get("full")
                           and is_pywin32_dist(dist))
    if dist.files:
        batch = []
        for entry in dist.files:
            rel = posixpath.normpath(entry.replace("\\", "/"))
            keep = True
            if minimal5:
                keep = pyqt5_allows(rel, pyqt5_plan)
            elif minimal2:
                keep = pyside2_allows(rel, pyside2_plan)
            elif minimal6:
                keep = pyside6_allows(rel, pyside6_plan)
            elif minimal6p:
                keep = pyqt6_allows(rel, pyqt6_plan)
            elif minimal_nicegui:
                keep = nicegui_allows(rel, nicegui_plan)
            elif minimal_opencv:
                keep = opencv_allows(rel, opencv_plan)
            elif minimal_onnxruntime:
                keep = onnxruntime_allows(rel, onnxruntime_plan)
            elif minimal_scipy:
                keep = scipy_allows(rel, scipy_plan)
            elif minimal_pywin32:
                keep = pywin32_allows(rel, pywin32_plan)
            if not keep or (strip and strip_payload(rel)):
                stripped += 1
                continue
            if rel.startswith("__pycache__") or "/__pycache__/" in rel:
                continue
            source = os.path.join(dist.site_root, *rel.split("/"))
            if rel.startswith("../Scripts/") or rel.startswith("Scripts/"):
                if not scripts:
                    continue
                dest = posixpath.join("Scripts", posixpath.basename(rel))
            elif rel.startswith(".."):
                continue
            else:
                dest = posixpath.join("site-packages", *rel.split("/"))
            parent, filename = os.path.split(source)
            if os.path.normcase(filename) in env._directory(parent)[0]:
                batch.append((source, dest))
        payload.add_batch(batch)
    else:
        if strip:
            skip_dirs = STRIP_TEST_DIRS | STRIP_DEV_DIRS | {"__pycache__"}
            skip_file = lambda name: name.lower().endswith(STRIP_DEV_SUFFIXES)
        else:
            skip_dirs = {"__pycache__"}
            skip_file = None
        for top in sorted(dist.top_level):
            source = os.path.join(dist.site_root, top)
            if os.path.isdir(source):
                copy_tree_payload(payload, source,
                                  posixpath.join("site-packages", top),
                                  skip_any=skip_dirs, skip_file=skip_file)
            elif os.path.isfile(source + ".py"):
                payload.add_file(source + ".py",
                                 posixpath.join("site-packages", top + ".py"))
    if stripped:
        suffix = " (%s %d files)" % (
            "minimal" if (minimal2 or minimal5 or minimal6 or minimal6p
                          or minimal_nicegui or minimal_opencv
                          or minimal_onnxruntime
                          or minimal_scipy or minimal_pywin32)
            else "stripped", stripped)
    else:
        suffix = ""
    log("  + dist %s %s%s" % (dist.name, dist.version, suffix))


def copy_dist_closure(env, payload, dist, strip=False, scripts=False):
    queue = [dist]
    seen = set()
    copied = []
    while queue:
        item = queue.pop(0)
        key = (item.site_root, norm_dist(item.name))
        if key in seen:
            continue
        seen.add(key)
        if not item.copied:
            copy_dist(env, payload, item, strip=strip, scripts=scripts)
            copied.append(item.name)
        for requirement in item.requires:
            other = env.by_name.get(norm_dist(requirement))
            if other is not None:
                queue.append(other)
    return copied


def scan_dist_imports(env, dist):
    names = set()
    for top in dist.top_level:
        base = os.path.join(dist.site_root, top)
        init = os.path.join(base, "__init__.py")
        single = os.path.join(dist.site_root, top + ".py")
        if os.path.isfile(init):
            names |= scan_imports(env, init, top, True, top_level_only=True)
        elif os.path.isfile(single):
            names |= scan_imports(env, single, top, False, top_level_only=True)
        else:
            module = env.probe(dist.site_root, [top])
            if module is not None:
                names |= scan_imports(
                    env, module, top, _is_package_source(module),
                    top_level_only=True)
    return names


def entry_point_names(dist):
    names = set()
    text = read_text(os.path.join(dist.info_dir, "entry_points.txt"))
    section = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        if section in ("console_scripts", "gui_scripts") and "=" in line:
            names.add(line.split("=", 1)[0].strip())
    return names


def collect(env, payload, main_script, errors, dry_run=False,
            strip=False, pyqt5_minimal=False, pyside2_minimal=False,
            pyside6_minimal=False, pyqt6_minimal=False, nicegui_minimal=False,
            opencv_minimal=False, onnxruntime_minimal=False,
            scipy_minimal=False, pywin32_minimal=False, scripts=False,
            output_dir=None, include_modules=()):
    env.needs_tk = False
    business_queue = []
    dist_queue = []
    seen_business = set()
    seen_dists = set()
    used_pyqt5 = set()
    used_pyside2 = set()
    used_pyside6 = set()
    used_pyqt6 = set()
    used_nicegui = set()
    used_scipy = set()
    used_pywin32 = set()
    deferred_pyqt5 = []
    deferred_pyside2 = []
    deferred_pyside6 = []
    deferred_pyqt6 = []
    deferred_nicegui = []
    deferred_opencv = []
    deferred_onnxruntime = []
    deferred_scipy = []
    deferred_pywin32 = []
    warnings = []
    copied_scripts = set()

    def enqueue_business(dotted, path):
        if path in seen_business:
            return
        seen_business.add(path)
        business_queue.append((dotted, path))

    def enqueue_module(dotted, strict=False):
        if _is_tk_import(dotted):
            env.needs_tk = True
        kind, path, root = env.resolve(dotted)
        if kind in ("builtin", "stdlib"):
            return
        if kind == "business":
            parts = dotted.split(".")
            for index in range(1, len(parts)):
                parent = ".".join(parts[:index])
                parent_kind, parent_path, _parent_root = env.resolve(parent)
                if parent_kind == "business":
                    enqueue_business(parent, parent_path)
            enqueue_business(dotted, path)
            return
        if kind == "site":
            if dotted == "PyQt5" or dotted.startswith("PyQt5."):
                used_pyqt5.add(dotted)
            if dotted == "PySide2" or dotted.startswith("PySide2."):
                used_pyside2.add(dotted)
            if dotted == "PySide6" or dotted.startswith("PySide6."):
                used_pyside6.add(dotted)
            if dotted == "PyQt6" or dotted.startswith("PyQt6."):
                used_pyqt6.add(dotted)
            if dotted == "nicegui" or dotted.startswith("nicegui."):
                used_nicegui.add(dotted)
            if dotted == "scipy" or dotted.startswith("scipy."):
                used_scipy.add(dotted)
            owner = env.owner_of_module(dotted, path, root)
            if owner is None:
                errors.append("cannot find dist-info for %s" % dotted)
                return
            if is_pywin32_dist(owner):
                used_pywin32.add(dotted.split(".")[0])
            enqueue_dist(owner)
            return
        if strict:
            errors.append("dependency not installed: %s" % dotted)
        else:
            warnings.append("unresolved import: %s" % dotted)

    def enqueue_dist(dist):
        key = (dist.site_root, norm_dist(dist.name))
        if key in seen_dists:
            return
        seen_dists.add(key)
        dist_queue.append(dist)

    module_name = "__main__"
    entry_names, entry_optional = scan_import_details(
        env, main_script, module_name, False)
    for name in sorted(entry_names):
        enqueue_module(name, strict=name not in entry_optional)
    for name in include_modules:
        enqueue_module(name, strict=True)

    while business_queue:
        dotted, source = business_queue.pop(0)
        if not dry_run:
            if not copy_business(env, payload, source):
                continue
        if os.path.isdir(source):
            for full, rel in iter_business_sources(source):
                identity = business_source_identity(dotted, rel)
                if identity is None:
                    continue
                sub_name, is_package = identity
                for name in scan_imports(env, full, sub_name, is_package):
                    enqueue_module(name)
        else:
            is_package = _is_package_source(source)
            for name in scan_imports(env, source, dotted, is_package):
                enqueue_module(name)

    while dist_queue:
        dist = dist_queue.pop(0)
        if not dry_run:
            if pyqt5_minimal and is_pyqt5_dist(dist):
                deferred_pyqt5.append(dist)
            elif pyside2_minimal and is_pyside2_dist(dist):
                deferred_pyside2.append(dist)
            elif pyside6_minimal and is_pyside6_dist(dist):
                deferred_pyside6.append(dist)
            elif pyqt6_minimal and is_pyqt6_dist(dist):
                deferred_pyqt6.append(dist)
            elif nicegui_minimal and is_nicegui_dist(dist):
                deferred_nicegui.append(dist)
            elif opencv_minimal and is_opencv_dist(dist):
                deferred_opencv.append(dist)
            elif onnxruntime_minimal and is_onnxruntime_dist(dist):
                deferred_onnxruntime.append(dist)
            elif scipy_minimal and is_scipy_dist(dist):
                deferred_scipy.append(dist)
            elif pywin32_minimal and is_pywin32_dist(dist):
                deferred_pywin32.append(dist)
            else:
                copy_dist(env, payload, dist, strip=strip, scripts=scripts)
        for req in dist.requires:
            other = env.by_name.get(norm_dist(req))
            if other is None:
                errors.append("missing requirement %s of %s" % (req, dist.name))
            else:
                enqueue_dist(other)
        for name in scan_dist_imports(env, dist):
            kind, path, root = env.resolve(name)
            if kind == "site":
                owner = env.owner_of_module(name, path, root)
                if owner is None:
                    warnings.append("no dist owner for %s (from %s)" % (name, dist.name))
                elif not owner.copied:
                    enqueue_dist(owner)
            elif kind == "business":
                enqueue_module(name)
            elif kind == "missing":
                continue
        if scripts and not dry_run:
            for name_ in sorted(entry_point_names(dist)):
                for scripts_root in env.script_dirs():
                    for suffix in (".exe", ".py", "-script.py"):
                        source = os.path.join(scripts_root, name_ + suffix)
                        if os.path.isfile(source) and source not in copied_scripts:
                            copied_scripts.add(source)
                            payload.add_file(
                                source, posixpath.join("Scripts", os.path.basename(source)))

    if not dry_run and deferred_pyqt5:
        plan = build_pyqt5_plan(env, used_pyqt5) if pyqt5_minimal else None
        for dist in deferred_pyqt5:
            copy_dist(env, payload, dist, strip=strip, pyqt5_plan=plan,
                      scripts=scripts)

    if not dry_run and deferred_pyside2:
        plan = (build_pyside2_plan(env, used_pyside2)
                if pyside2_minimal else None)
        for dist in deferred_pyside2:
            copy_dist(env, payload, dist, strip=strip, pyside2_plan=plan,
                      scripts=scripts)

    if not dry_run and deferred_pyside6:
        plan = (build_pyside6_plan(env, used_pyside6)
                if pyside6_minimal else None)
        for dist in deferred_pyside6:
            copy_dist(env, payload, dist, strip=strip, pyside6_plan=plan,
                      scripts=scripts)

    if not dry_run and deferred_pyqt6:
        plan = (build_pyqt6_plan(env, used_pyqt6)
                if pyqt6_minimal else None)
        for dist in deferred_pyqt6:
            copy_dist(env, payload, dist, strip=strip, pyqt6_plan=plan,
                      scripts=scripts)

    if not dry_run and deferred_nicegui:
        plan = build_nicegui_plan(env) if nicegui_minimal else None
        for dist in deferred_nicegui:
            copy_dist(env, payload, dist, strip=strip, nicegui_plan=plan,
                      scripts=scripts)

    features = None
    if not dry_run and (deferred_opencv or deferred_onnxruntime):
        features = scan_business_features(env, output_dir)

    if not dry_run and deferred_opencv:
        plan = build_opencv_plan(env, features) if opencv_minimal else None
        for dist in deferred_opencv:
            copy_dist(env, payload, dist, strip=strip, opencv_plan=plan,
                      scripts=scripts)

    if not dry_run and deferred_onnxruntime:
        plan = (build_onnxruntime_plan(env, features)
                if onnxruntime_minimal else None)
        for dist in deferred_onnxruntime:
            copy_dist(env, payload, dist, strip=strip,
                      onnxruntime_plan=plan, scripts=scripts)

    if not dry_run and deferred_scipy:
        plan = build_scipy_plan(env, used_scipy) if scipy_minimal else None
        for dist in deferred_scipy:
            copy_dist(env, payload, dist, strip=strip, scipy_plan=plan,
                      scripts=scripts)

    if not dry_run and deferred_pywin32:
        plan = build_pywin32_plan(env, used_pywin32) if pywin32_minimal else None
        for dist in deferred_pywin32:
            copy_dist(env, payload, dist, strip=strip, pywin32_plan=plan,
                      scripts=scripts)

    if dry_run:
        env.planned_dists = set(seen_dists)

    return warnings


ONEFILE_MAGIC = b"PGONE001"
ONEFILE_VERSION = 1
ONEFILE_ALGORITHM_XPRESS_HUFF = 4
ONEFILE_FOOTER = struct.Struct("<8sIIQQQII")
ONEFILE_ENTRY = struct.Struct("<IBBHQQ")


class _OnefileCodec:
    def __init__(self):
        self.handle = None
        self.enabled = False
        self.algorithm = 0
        self._compress = None
        self._close = None
        self._ctypes = None
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes
        try:
            dll = ctypes.WinDLL("cabinet", use_last_error=True)
        except OSError as exc:
            raise RuntimeError("cannot load Windows compression API: %s" % exc)
        create = dll.CreateCompressor
        create.argtypes = [wintypes.DWORD, ctypes.c_void_p,
                           ctypes.POINTER(wintypes.HANDLE)]
        create.restype = wintypes.BOOL
        compress = dll.Compress
        compress.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
                             ctypes.c_void_p, ctypes.c_size_t,
                             ctypes.POINTER(ctypes.c_size_t)]
        compress.restype = wintypes.BOOL
        close = dll.CloseCompressor
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL
        handle = wintypes.HANDLE()
        if not create(ONEFILE_ALGORITHM_XPRESS_HUFF, None, ctypes.byref(handle)):
            raise RuntimeError("cannot create onefile compressor (error %d)" %
                               ctypes.get_last_error())
        self.handle = handle
        self.enabled = True
        self.algorithm = ONEFILE_ALGORITHM_XPRESS_HUFF
        self._compress = compress
        self._close = close
        self._ctypes = ctypes

    def compress(self, data):
        if not self.enabled or not data:
            return data, False
        ctypes = self._ctypes
        capacity = len(data) + len(data) // 8 + 65536
        for _ in range(8):
            out = ctypes.create_string_buffer(capacity)
            size = ctypes.c_size_t(0)
            ok = self._compress(self.handle, ctypes.c_char_p(data), len(data),
                                out, capacity, ctypes.byref(size))
            if ok:
                if size.value < len(data):
                    return out.raw[:size.value], True
                return data, False
            error = ctypes.get_last_error()
            if error == 122:
                capacity *= 2
                continue
            raise RuntimeError("onefile compression failed (error %d)" % error)
        raise RuntimeError("onefile compression failed (buffer too small)")

    def close(self):
        if self.handle is not None and self._close is not None:
            self._close(self.handle)
        self.handle = None


def _payload_rel(rel):
    rel = (rel or "").replace("\\", "/")
    parts = []
    for part in rel.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError("invalid payload path: %s" % rel)
        if ":" in part:
            raise ValueError("invalid payload path: %s" % rel)
        parts.append(part)
    return "/".join(parts)


class DirPayload:
    def __init__(self, root):
        self.root = root

    def path(self, rel):
        norm = _payload_rel(rel)
        if not norm:
            return self.root
        return os.path.join(self.root, *norm.split("/"))

    def ensure_dir(self, rel):
        ensure_dir(self.path(rel))

    def add_file(self, src, rel):
        copy_file(src, self.path(rel))

    def add_batch(self, pairs):
        copy_batch((src, self.path(rel)) for src, rel in pairs)

    def add_bytes(self, rel, data):
        target = self.path(rel)
        ensure_dir(os.path.dirname(target))
        with open(target, "wb") as handle:
            handle.write(data)

    def finish(self):
        return None

    def close(self):
        pass


class _OnefileStream:
    def __init__(self, exe_path, root_name):
        self.root_name = _payload_rel(root_name)
        if not self.root_name:
            raise ValueError("invalid onefile root name")
        self.archive_offset = os.path.getsize(exe_path)
        self.codec = _OnefileCodec()
        self.out = None
        self._dirs = set()
        self._closed = False
        self._finished = False
        self._stats = None
        self.entries = 0
        self.files = 0
        self.uncompressed = 0
        self.archive_size = 0
        try:
            self.out = open(exe_path, "ab")
            self.ensure_dir("")
        except Exception:
            self.close()
            raise

    def _archive_path(self, rel):
        return self.root_name if not rel else self.root_name + "/" + rel

    def _write_dir(self, rel):
        archive_path = self._archive_path(rel)
        raw_path = archive_path.encode("utf-8")
        if not raw_path or len(raw_path) > 32767:
            raise RuntimeError("invalid onefile entry path: %s" % archive_path)
        self.out.write(ONEFILE_ENTRY.pack(len(raw_path), 1, 0, 0, 0, 0))
        self.out.write(raw_path)
        self.entries += 1

    def ensure_dir(self, rel):
        rel = _payload_rel(rel)
        if not rel:
            if self.root_name not in self._dirs:
                self._write_dir("")
                self._dirs.add(self.root_name)
            return
        parts = rel.split("/")
        current = []
        for part in parts:
            current.append(part)
            key = "/".join(current)
            archive_key = self._archive_path(key)
            if archive_key not in self._dirs:
                self._write_dir(key)
                self._dirs.add(archive_key)

    def add_bytes(self, rel, content):
        if self._closed:
            raise RuntimeError("onefile archive is closed")
        rel = _payload_rel(rel)
        if not rel:
            raise ValueError("invalid onefile entry path")
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        self.ensure_dir(parent)
        raw_path = self._archive_path(rel).encode("utf-8")
        if not raw_path or len(raw_path) > 32767:
            raise RuntimeError("invalid onefile entry path: %s" % rel)
        original_size = len(content)
        stored, compressed = self.codec.compress(content)
        if not compressed:
            stored = content
        self.out.write(ONEFILE_ENTRY.pack(len(raw_path), 0,
                                          1 if compressed else 0, 0,
                                          original_size, len(stored)))
        self.out.write(raw_path)
        self.out.write(stored)
        self.entries += 1
        self.files += 1
        self.uncompressed += original_size

    def add_file(self, src, rel):
        with open(src, "rb") as handle:
            content = handle.read()
        self.add_bytes(rel, content)

    def finish(self):
        if self._closed:
            if self._finished:
                return dict(self._stats)
            raise RuntimeError("onefile archive is closed")
        try:
            self.archive_size = self.out.tell() - self.archive_offset
            self.out.write(ONEFILE_FOOTER.pack(
                ONEFILE_MAGIC, ONEFILE_VERSION, self.codec.algorithm,
                self.archive_offset, self.archive_size, self.uncompressed,
                self.entries, 0))
        finally:
            self.close()
        self._finished = True
        self._stats = {
            "entries": self.entries,
            "files": self.files,
            "uncompressed": self.uncompressed,
            "archive_offset": self.archive_offset,
            "archive_size": self.archive_size,
            "exe_size": self.archive_offset + self.archive_size + ONEFILE_FOOTER.size,
        }
        return dict(self._stats)

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if self.out is not None:
                self.out.close()
        finally:
            self.codec.close()


class OnefilePayload:
    def __init__(self, exe_path):
        self.stream = _OnefileStream(exe_path, "core")

    def ensure_dir(self, rel):
        self.stream.ensure_dir(rel)

    def add_file(self, src, rel):
        self.stream.add_file(src, rel)

    def add_batch(self, pairs):
        unique = {}
        for src, rel in pairs:
            unique[os.path.normcase(_payload_rel(rel))] = (src, rel)
        for src, rel in unique.values():
            self.stream.add_file(src, rel)

    def add_bytes(self, rel, content):
        self.stream.add_bytes(rel, content)

    def finish(self):
        return self.stream.finish()

    def close(self):
        self.stream.close()


def write_onefile_bundle(exe_path, data_dir):
    data_dir = os.path.normpath(data_dir)
    stream = _OnefileStream(exe_path, os.path.basename(data_dir))
    try:
        for current, dirs, names in os.walk(data_dir):
            dirs.sort()
            names.sort()
            for name in dirs:
                full = os.path.join(current, name)
                stream.ensure_dir(
                    os.path.relpath(full, data_dir).replace(os.sep, "/"))
            for name in names:
                full = os.path.join(current, name)
                stream.add_file(
                    full, os.path.relpath(full, data_dir).replace(os.sep, "/"))
        return stream.finish()
    finally:
        stream.close()


CODE_BUNDLE_MAGIC = b"PGCODE01"
CODE_BUNDLE_VERSION = 1
CODE_BUNDLE_ALGORITHM_RAW = 0
CODE_BUNDLE_ALGORITHM_XPRESS_HUFF = 4
CODE_BUNDLE_PREFIX = struct.Struct("<8sII12sQQ")
CODE_BUNDLE_TAG_SIZE = 16
CODE_INNER_MAGIC = b"PGCODEM1"
CODE_INNER_HEADER = struct.Struct("<8sII")
CODE_ENTRY_HEADER = struct.Struct("<IQ")
CODE_BUNDLE_REL = ".packgo/code.pak"

PROTECTION_NOTICE = (
    "本程序包含受技术保护措施保护的加密代码，仅在运行时解密并在内存中加载执行。未经书面授权的反编译、反汇编、解密及绕过技术保护措施均被禁止。\n"
    "上述技术措施受《著作权法》第四十九条、第五十三条及 DMCA §1201 保护。授权事宜请通过权利人公布的渠道联系。"
)
PROTECTION_NOTICE_ASCII = (
    "This program contains encrypted code protected by technical protection measures. The code is decrypted only at runtime and loaded into memory for execution. Any decompilation, disassembly, decryption, or circumvention of these technical protection measures without written authorization is prohibited.\n"
    "These technical measures are protected by Articles 49 and 53 of the Copyright Law and Section 1201 of the DMCA. For licensing inquiries, please contact the rights holder through the channels published by the rights holder."
)
PROTECTION_README_NAME = "README.txt"
PROTECTION_README_TEXT = (
    PROTECTION_NOTICE + "\n\n" + PROTECTION_NOTICE_ASCII + "\n"
)


def write_protection_readme(folder):
    ensure_dir(folder)
    target = os.path.join(folder, PROTECTION_README_NAME)
    with open(target, "wb") as handle:
        handle.write(PROTECTION_README_TEXT.encode("utf-8"))


_CNG_STATE = None


def _load_cng():
    global _CNG_STATE
    if _CNG_STATE is not None:
        return _CNG_STATE
    if os.name != "nt":
        raise RuntimeError("CNG encryption requires Windows")
    import ctypes
    from ctypes import wintypes

    class AuthInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.ULONG),
            ("dwInfoVersion", wintypes.ULONG),
            ("pbNonce", ctypes.c_void_p),
            ("cbNonce", wintypes.ULONG),
            ("pbAuthData", ctypes.c_void_p),
            ("cbAuthData", wintypes.ULONG),
            ("pbTag", ctypes.c_void_p),
            ("cbTag", wintypes.ULONG),
            ("pbMacContext", ctypes.c_void_p),
            ("cbMacContext", wintypes.ULONG),
            ("cbAAD", wintypes.ULONG),
            ("cbData", ctypes.c_ulonglong),
            ("dwFlags", wintypes.ULONG),
        ]

    try:
        dll = ctypes.WinDLL("bcrypt", use_last_error=True)
    except OSError as exc:
        raise RuntimeError("cannot load Windows CNG: %s" % exc)
    dll.BCryptOpenAlgorithmProvider.argtypes = [
        ctypes.POINTER(wintypes.HANDLE), ctypes.c_wchar_p,
        ctypes.c_wchar_p, wintypes.ULONG]
    dll.BCryptOpenAlgorithmProvider.restype = ctypes.c_long
    dll.BCryptGetProperty.argtypes = [
        wintypes.HANDLE, ctypes.c_wchar_p, ctypes.c_void_p,
        wintypes.ULONG, ctypes.POINTER(wintypes.ULONG), wintypes.ULONG]
    dll.BCryptGetProperty.restype = ctypes.c_long
    dll.BCryptSetProperty.argtypes = [
        wintypes.HANDLE, ctypes.c_wchar_p, ctypes.c_void_p,
        wintypes.ULONG, wintypes.ULONG]
    dll.BCryptSetProperty.restype = ctypes.c_long
    dll.BCryptCreateHash.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE),
        ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p,
        wintypes.ULONG, wintypes.ULONG]
    dll.BCryptCreateHash.restype = ctypes.c_long
    dll.BCryptHashData.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG]
    dll.BCryptHashData.restype = ctypes.c_long
    dll.BCryptFinishHash.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG]
    dll.BCryptFinishHash.restype = ctypes.c_long
    dll.BCryptDestroyHash.argtypes = [wintypes.HANDLE]
    dll.BCryptDestroyHash.restype = ctypes.c_long
    dll.BCryptCloseAlgorithmProvider.argtypes = [wintypes.HANDLE, wintypes.ULONG]
    dll.BCryptCloseAlgorithmProvider.restype = ctypes.c_long
    dll.BCryptGenerateSymmetricKey.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE),
        ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p,
        wintypes.ULONG, wintypes.ULONG]
    dll.BCryptGenerateSymmetricKey.restype = ctypes.c_long
    dll.BCryptEncrypt.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG,
        ctypes.POINTER(AuthInfo), ctypes.c_void_p, wintypes.ULONG,
        ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG),
        wintypes.ULONG]
    dll.BCryptEncrypt.restype = ctypes.c_long
    dll.BCryptDecrypt.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG,
        ctypes.POINTER(AuthInfo), ctypes.c_void_p, wintypes.ULONG,
        ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG),
        wintypes.ULONG]
    dll.BCryptDecrypt.restype = ctypes.c_long
    dll.BCryptDestroyKey.argtypes = [wintypes.HANDLE]
    dll.BCryptDestroyKey.restype = ctypes.c_long
    _CNG_STATE = (dll, ctypes, wintypes, AuthInfo)
    return _CNG_STATE


def _cng_check(status, what):
    if status < 0:
        raise RuntimeError("%s failed: 0x%08X" % (what, status & 0xffffffff))


def _cng_sha256(data):
    dll, ctypes, wintypes, _auth = _load_cng()
    payload = bytes(data)
    alg = wintypes.HANDLE()
    h = wintypes.HANDLE()
    _cng_check(dll.BCryptOpenAlgorithmProvider(
        ctypes.byref(alg), "SHA256", None, 0), "BCryptOpenAlgorithmProvider")
    try:
        object_length = wintypes.ULONG(0)
        result = wintypes.ULONG(0)
        _cng_check(dll.BCryptGetProperty(
            alg, "ObjectLength", ctypes.byref(object_length),
            ctypes.sizeof(object_length), ctypes.byref(result), 0),
            "BCryptGetProperty")
        if not object_length.value:
            raise RuntimeError("BCryptGetProperty returned empty hash object")
        obj = ctypes.create_string_buffer(object_length.value)
        _cng_check(dll.BCryptCreateHash(
            alg, ctypes.byref(h), obj, object_length.value, None, 0, 0),
            "BCryptCreateHash")
        if payload:
            buf = (ctypes.c_char * len(payload)).from_buffer_copy(payload)
            _cng_check(dll.BCryptHashData(h, buf, len(payload), 0),
                       "BCryptHashData")
        out = (ctypes.c_ubyte * 32)()
        _cng_check(dll.BCryptFinishHash(h, out, 32, 0), "BCryptFinishHash")
        return bytes(out)
    finally:
        if h.value:
            dll.BCryptDestroyHash(h)
        if alg.value:
            dll.BCryptCloseAlgorithmProvider(alg, 0)


def _cng_aes_gcm(key, nonce, payload, aad, tag, encrypt):
    dll, ctypes, wintypes, AuthInfo = _load_cng()
    key = bytes(key)
    nonce = bytes(nonce)
    payload = bytes(payload)
    aad = bytes(aad)
    if len(key) != 32:
        raise ValueError("AES-256 key must be 32 bytes")
    if len(nonce) != 12:
        raise ValueError("AES-GCM nonce must be 12 bytes")
    alg = wintypes.HANDLE()
    hkey = wintypes.HANDLE()
    _cng_check(dll.BCryptOpenAlgorithmProvider(
        ctypes.byref(alg), "AES", None, 0), "BCryptOpenAlgorithmProvider")
    try:
        mode = ctypes.create_unicode_buffer("ChainingModeGCM")
        _cng_check(dll.BCryptSetProperty(
            alg, "ChainingMode", mode, ctypes.sizeof(mode), 0),
            "BCryptSetProperty")
        key_buf = (ctypes.c_char * len(key)).from_buffer_copy(key)
        _cng_check(dll.BCryptGenerateSymmetricKey(
            alg, ctypes.byref(hkey), None, 0, key_buf, len(key), 0),
            "BCryptGenerateSymmetricKey")
        nonce_buf = (ctypes.c_char * len(nonce)).from_buffer_copy(nonce)
        aad_buf = ((ctypes.c_char * len(aad)).from_buffer_copy(aad)
                   if aad else None)
        data_buf = ((ctypes.c_char * len(payload)).from_buffer_copy(payload)
                    if payload else None)
        out_buf = ctypes.create_string_buffer(len(payload)) if payload else None
        if encrypt:
            tag_buf = ctypes.create_string_buffer(16)
        else:
            tag = bytes(tag)
            if len(tag) != 16:
                raise ValueError("AES-GCM tag must be 16 bytes")
            tag_buf = (ctypes.c_char * 16).from_buffer_copy(tag)
        info = AuthInfo()
        info.cbSize = ctypes.sizeof(AuthInfo)
        info.dwInfoVersion = 1
        info.pbNonce = ctypes.addressof(nonce_buf)
        info.cbNonce = len(nonce)
        if aad_buf is not None:
            info.pbAuthData = ctypes.addressof(aad_buf)
            info.cbAuthData = len(aad)
        info.pbTag = ctypes.addressof(tag_buf)
        info.cbTag = 16
        got = wintypes.ULONG(0)
        fn = dll.BCryptEncrypt if encrypt else dll.BCryptDecrypt
        _cng_check(fn(
            hkey, data_buf, len(payload), ctypes.byref(info), None, 0,
            out_buf, len(payload), ctypes.byref(got), 0),
            "BCryptEncrypt" if encrypt else "BCryptDecrypt")
        output = out_buf.raw[:got.value] if out_buf is not None else b""
        return output, bytes(tag_buf)[:16]
    finally:
        if hkey.value:
            dll.BCryptDestroyKey(hkey)
        if alg.value:
            dll.BCryptCloseAlgorithmProvider(alg, 0)


def _cng_aes_gcm_encrypt(key, nonce, plaintext, aad):
    return _cng_aes_gcm(key, nonce, plaintext, aad, None, True)


def _cng_aes_gcm_decrypt(key, nonce, ciphertext, aad, tag):
    output, _tag = _cng_aes_gcm(key, nonce, ciphertext, aad, tag, False)
    return output


def _cabinet_decompress(algorithm, data, expected_size):
    if os.name != "nt":
        raise RuntimeError("XPRESS decompression requires Windows")
    import ctypes
    from ctypes import wintypes
    dll = ctypes.WinDLL("cabinet", use_last_error=True)
    create = dll.CreateDecompressor
    create.argtypes = [wintypes.DWORD, ctypes.c_void_p,
                       ctypes.POINTER(wintypes.HANDLE)]
    create.restype = wintypes.BOOL
    decompress = dll.Decompress
    decompress.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
                           ctypes.c_void_p, ctypes.c_size_t,
                           ctypes.POINTER(ctypes.c_size_t)]
    decompress.restype = wintypes.BOOL
    close = dll.CloseDecompressor
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    handle = wintypes.HANDLE()
    if not create(algorithm, None, ctypes.byref(handle)):
        raise OSError("CreateDecompressor failed: %d" % ctypes.get_last_error())
    try:
        if expected_size == 0:
            return b""
        out = ctypes.create_string_buffer(expected_size)
        src = ((ctypes.c_char * len(data)).from_buffer_copy(data)
               if data else None)
        size = ctypes.c_size_t(0)
        if not decompress(handle, src, len(data), out, expected_size,
                          ctypes.byref(size)):
            raise OSError("Decompress failed: %d" % ctypes.get_last_error())
        if size.value != expected_size:
            raise ValueError("unexpected decompressed size")
        return out.raw[:size.value]
    finally:
        close(handle)


def _serialize_code_entries(entries):
    normalized = {}
    for rel, data in entries.items():
        norm = _payload_rel(rel)
        if not norm:
            raise ValueError("invalid code bundle path: %s" % rel)
        normalized[os.path.normcase(norm)] = (norm, bytes(data))
    items = sorted(normalized.values(), key=lambda item: item[0])
    parts = [CODE_INNER_HEADER.pack(CODE_INNER_MAGIC, 1, len(items))]
    for rel, data in items:
        raw = rel.encode("utf-8")
        if len(raw) > 32767:
            raise ValueError("code bundle path too long: %s" % rel)
        parts.append(CODE_ENTRY_HEADER.pack(len(raw), len(data)))
        parts.append(raw)
        parts.append(data)
    return b"".join(parts)


def _parse_code_entries(blob):
    if len(blob) < CODE_INNER_HEADER.size:
        raise ValueError("code bundle payload is truncated")
    magic, version, count = CODE_INNER_HEADER.unpack_from(blob, 0)
    if magic != CODE_INNER_MAGIC or version != 1:
        raise ValueError("invalid code bundle payload header")
    pos = CODE_INNER_HEADER.size
    files = {}
    seen = set()
    for _ in range(count):
        if pos + CODE_ENTRY_HEADER.size > len(blob):
            raise ValueError("code bundle entry header is truncated")
        path_length, data_length = CODE_ENTRY_HEADER.unpack_from(blob, pos)
        pos += CODE_ENTRY_HEADER.size
        if path_length == 0 or path_length > 32767 or pos + path_length > len(blob):
            raise ValueError("invalid code bundle entry path length")
        rel = blob[pos:pos + path_length].decode("utf-8")
        pos += path_length
        if not rel or rel != _payload_rel(rel):
            raise ValueError("invalid code bundle entry path")
        if data_length > len(blob) - pos:
            raise ValueError("code bundle entry data is truncated")
        data = blob[pos:pos + data_length]
        pos += data_length
        key = os.path.normcase(rel)
        if key in seen:
            raise ValueError("duplicate code bundle entry: %s" % rel)
        seen.add(key)
        files[rel] = data
    if pos != len(blob):
        raise ValueError("code bundle payload has trailing bytes")
    return files


def build_code_bundle(entries, key=None, nonce=None):
    inner = _serialize_code_entries(entries)
    codec = _OnefileCodec()
    try:
        stored, compressed = codec.compress(inner)
    finally:
        codec.close()
    if compressed:
        algorithm = CODE_BUNDLE_ALGORITHM_XPRESS_HUFF
        plain = stored
    else:
        algorithm = CODE_BUNDLE_ALGORITHM_RAW
        plain = inner
    if key is None:
        key = _cng_sha256(PROTECTION_NOTICE.encode("utf-8"))
    key = bytes(key)
    if len(key) != 32:
        raise ValueError("AES-256 key must be 32 bytes")
    if nonce is None:
        nonce = os.urandom(12)
    nonce = bytes(nonce)
    if len(nonce) != 12:
        raise ValueError("AES-GCM nonce must be 12 bytes")
    prefix = CODE_BUNDLE_PREFIX.pack(
        CODE_BUNDLE_MAGIC, CODE_BUNDLE_VERSION, algorithm, nonce,
        len(plain), len(inner))
    ciphertext, tag = _cng_aes_gcm_encrypt(key, nonce, plain, prefix)
    return prefix + tag + ciphertext


def decode_code_bundle(data, key=None):
    data = bytes(data)
    header_size = CODE_BUNDLE_PREFIX.size
    if len(data) < header_size + CODE_BUNDLE_TAG_SIZE:
        raise ValueError("code bundle is truncated")
    prefix = data[:header_size]
    magic, version, algorithm, nonce, compressed_size, plain_size = \
        CODE_BUNDLE_PREFIX.unpack(prefix)
    if magic != CODE_BUNDLE_MAGIC or version != CODE_BUNDLE_VERSION:
        raise ValueError("invalid code bundle header")
    if len(data) != header_size + CODE_BUNDLE_TAG_SIZE + compressed_size:
        raise ValueError("invalid code bundle size")
    if key is None:
        key = _cng_sha256(PROTECTION_NOTICE.encode("utf-8"))
    tag = data[header_size:header_size + CODE_BUNDLE_TAG_SIZE]
    ciphertext = data[header_size + CODE_BUNDLE_TAG_SIZE:]
    plain = _cng_aes_gcm_decrypt(key, nonce, ciphertext, prefix, tag)
    if len(plain) != compressed_size:
        raise ValueError("decrypted code bundle size mismatch")
    if algorithm == CODE_BUNDLE_ALGORITHM_XPRESS_HUFF:
        inner = _cabinet_decompress(algorithm, plain, plain_size)
    elif algorithm == CODE_BUNDLE_ALGORITHM_RAW:
        if len(plain) != plain_size:
            raise ValueError("code bundle payload size mismatch")
        inner = plain
    else:
        raise ValueError("unsupported code bundle algorithm: %d" % algorithm)
    return _parse_code_entries(inner)


class EncryptedPayload:
    def __init__(self, backend, excluded=None):
        self.backend = backend
        self._code = {}
        self._finalized = False
        self._excluded = {
            _payload_rel(rel).lower() for rel in (excluded or ())
            if _payload_rel(rel)
        }

    def path(self, rel):
        return self.backend.path(rel)

    def ensure_dir(self, rel):
        self.backend.ensure_dir(rel)

    def _is_code(self, rel):
        lower = rel.lower()
        return (lower.endswith(".py")
                and not lower.startswith(("scripts/", "site-packages/",
                                          ".site-packages/", ".runtime/",
                                          ".packgo/"))
                and lower not in self._excluded)

    def _store_code(self, rel, data):
        norm = _payload_rel(rel)
        if not norm:
            raise ValueError("invalid code path: %s" % rel)
        self._code[norm.lower()] = (norm, bytes(data))

    def add_file(self, src, rel):
        norm = _payload_rel(rel)
        if self._is_code(norm):
            with open(src, "rb") as handle:
                data = handle.read()
            self._store_code(norm, data)
        else:
            self.backend.add_file(src, norm)

    def add_batch(self, pairs):
        unique = {}
        for src, rel in pairs:
            norm = _payload_rel(rel)
            unique[os.path.normcase(norm)] = (src, norm)
        passthrough = []
        for src, rel in unique.values():
            if self._is_code(rel):
                with open(src, "rb") as handle:
                    data = handle.read()
                self._store_code(rel, data)
            else:
                passthrough.append((src, rel))
        if passthrough:
            self.backend.add_batch(passthrough)

    def add_bytes(self, rel, content):
        norm = _payload_rel(rel)
        if self._is_code(norm):
            self._store_code(norm, content)
        else:
            self.backend.add_bytes(norm, content)

    def finish(self):
        if not self._finalized:
            entries = {rel: data for rel, data in self._code.values()}
            blob = build_code_bundle(entries)
            self.backend.add_bytes(CODE_BUNDLE_REL, blob)
            self._finalized = True
        return self.backend.finish()

    def close(self):
        self.backend.close()


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="packgo",
        description="Package a Python script into a PackGo project.")
    parser.add_argument("script", help="entry .py file")
    parser.add_argument("--packgo-launcher", default=None,
                        help=argparse.SUPPRESS)
    parser.add_argument("--packgo-helper", default=None,
                        help=argparse.SUPPRESS)
    parser.add_argument("--out", default=None,
                        help="output folder (default: <script_dir>/<name>)")
    parser.add_argument("--name", default=None,
                        help="project name (default: script stem)")
    parser.add_argument("--icon", default=None, metavar="PATH",
                        help="icon for the generated exe (.ico, .png, .jpg, "
                             ".bmp, .tga or .gif); no icon when omitted")
    parser.add_argument("--version-info", default=None, metavar="PATH",
                        help="fill PE VERSIONINFO from a JSON file")
    parser.add_argument("--force", action="store_true",
                        help="overwrite an existing output folder")
    parser.add_argument("--onefile", action="store_true",
                        help="pack core into a compressed archive appended to "
                             "the exe; extracts to a temp folder at startup "
                             "and deletes it on exit")
    parser.add_argument("--encrypt", action="store_true",
                        help="compress and AES-256 encrypt packaged Python "
                             "code into core/.packgo/code.pak")
    parser.add_argument("--strip", action="store_true",
                        help="drop .dist-info, test/dev folders, PDB symbols, "
                             "import libraries and C headers")
    parser.add_argument("--pyqt5-minimal", action="store_true",
                        help="copy only the PyQt5/Qt5 files the imports need")
    parser.add_argument("--pyside2-minimal", action="store_true",
                        help="copy only the PySide2/Qt5 files the imports need")
    parser.add_argument("--pyside6-minimal", action="store_true",
                        help="copy only the PySide6/Qt6 files the imports need")
    parser.add_argument("--pyqt6-minimal", action="store_true",
                        help="copy only the PyQt6/Qt6 files the imports need")
    parser.add_argument("--nicegui-minimal", action="store_true",
                        help="drop unused optional NiceGUI element bundles")
    parser.add_argument("--opencv-minimal", action="store_true",
                        help="drop OpenCV's FFmpeg backend and cv2/data when "
                             "the business sources do not use video or data")
    parser.add_argument("--onnxruntime-minimal", action="store_true",
                        help="keep only the ONNX Runtime provider DLLs the "
                             "business sources can select")
    parser.add_argument("--scipy-minimal", action="store_true",
                        help="keep only the SciPy subpackages reached from "
                             "the imported modules")
    parser.add_argument("--pywin32-minimal", action="store_true",
                        help="drop win32com/pythonwin unless imported")
    parser.add_argument("--flet-client", action="store_true",
                        help="bundle the Flet desktop client from its default "
                             "~/.flet/client cache; run the app once first")
    parser.add_argument("--runtime-dlls", nargs="?", const="", default=None,
                        metavar="MODULES",
                        help="trim .runtime to the extension modules actually "
                             "imported; optional comma-separated extra module "
                             "names (ssl,sqlite3) for dynamic imports")
    parser.add_argument("--assets", action="append", default=[], metavar="PATH",
                        help="copy a file, directory or glob relative to the "
                             "script directory into core; repeatable and "
                             "comma-separated lists are accepted")
    parser.add_argument("--include-module", action="append", default=[],
                        metavar="MODULE",
                        help="treat MODULE as an unconditional import of the "
                             "entry script; import names such as pkg.sub are "
                             "accepted; repeatable or comma-separated")
    parser.add_argument("--analyse-pyd", action="store_true",
                        help="analyse direct .pyd dependencies when no sibling "
                             ".py or .pyi is available")
    parser.add_argument("--scripts", action="store_true",
                        help="copy pip console/gui entry points into "
                             "core/Scripts; the launcher rewrites their "
                             "interpreter shebang at startup. Off by default")
    parser.add_argument("--require-admin", action="store_true",
                        help="relaunch the generated exe elevated through "
                             "UAC when it is not running as administrator")
    parser.add_argument("--single-instance", action="store_true",
                        help="allow only one running instance of the "
                             "generated exe")
    parser.add_argument("--anti-vm", action="store_true",
                        help="show an error and exit when the generated exe "
                             "is started in a virtual machine")
    args = parser.parse_args(argv)

    try:
        include_modules = parse_include_modules(args.include_module)
    except ValueError as exc:
        log("error: " + str(exc))
        return 2

    if not os.path.isfile(args.script):
        log("error: script not found: %s" % args.script)
        return 2
    launcher = args.packgo_launcher
    if not launcher:
        log("error: internal launcher path is missing")
        return 2
    launcher = os.path.abspath(launcher)
    if not os.path.isfile(launcher):
        log("error: PackGo.exe not found: %s" % launcher)
        return 2
    helper = args.packgo_helper
    if not helper:
        log("error: internal helper path is missing")
        return 2
    helper = os.path.abspath(helper)
    if not os.path.isfile(helper):
        log("error: packgo_pack.exe not found: %s" % helper)
        return 2
    icon_path = os.path.abspath(args.icon) if args.icon else None
    if icon_path is not None and not os.path.isfile(icon_path):
        log("error: icon not found: %s" % icon_path)
        return 2
    version_info_path = (os.path.abspath(args.version_info)
                         if args.version_info else None)
    version_info = None
    if version_info_path is not None:
        if not os.path.isfile(version_info_path):
            log("error: version info not found: %s" % version_info_path)
            return 2
        try:
            version_info = _load_version_info(version_info_path)
        except (OSError, ValueError, UnicodeError) as exc:
            log("error: invalid version info: %s" % exc)
            return 2

    script = os.path.abspath(args.script)
    stem = os.path.splitext(os.path.basename(script))[0]
    name = args.name or stem
    out_dir = os.path.abspath(args.out or os.path.join(os.path.dirname(script), name))
    if os.path.isdir(out_dir):
        if not args.force:
            log("error: output already exists: %s (use --force)" % out_dir)
            return 2
        refusal = force_delete_refusal(out_dir, script)
        if refusal:
            log("error: " + refusal)
            return 2
        preview_existing_output(out_dir)
        shutil.rmtree(out_dir)
    site_dirs = []
    candidates = list(site.getsitepackages()) + [site.getusersitepackages()]
    for path in candidates:
        if os.path.isdir(path) and path not in site_dirs:
            site_dirs.append(path)

    env = Environment(script, site_dirs, launcher, helper=helper,
                      analyse_pyd=args.analyse_pyd)
    log("python  : %s (%s)" % (sys.executable, sys.version.split()[0]))
    log("script  : %s" % script)
    log("output  : %s" % out_dir)
    log("site    : %s" % ", ".join(site_dirs))
    log("scripts : %s" % ("yes" if args.scripts else "no (use --scripts to include entry points)"))
    log("onefile : %s" % ("yes" if args.onefile else "no"))
    log("encrypt : %s" % ("yes" if args.encrypt else "no"))
    log("anti-vm : %s" % ("yes" if args.anti_vm else "no"))

    log("- check dependencies")
    errors = []
    collect(env, None, script, errors, dry_run=True,
            strip=args.strip, pyqt5_minimal=args.pyqt5_minimal,
            pyside2_minimal=args.pyside2_minimal,
            pyside6_minimal=args.pyside6_minimal,
            pyqt6_minimal=args.pyqt6_minimal,
            nicegui_minimal=args.nicegui_minimal,
            opencv_minimal=args.opencv_minimal,
            onnxruntime_minimal=args.onnxruntime_minimal,
            scipy_minimal=args.scipy_minimal,
            pywin32_minimal=args.pywin32_minimal,
            scripts=args.scripts, output_dir=out_dir,
            include_modules=include_modules)
    if errors:
        for item in errors:
            log("  ! " + item)
        return discard_output(
            out_dir, 3, "dependency check failed; install the packages for "
                        "this interpreter or pass --python <python.exe>")

    payload = None
    code_payload = None
    onefile_stats = None
    data_dir = None if args.onefile else os.path.join(out_dir, "core")
    exe_path = os.path.join(out_dir, name + ".exe")
    asset_sources = asset_python_sources(env, args.assets, out_dir)
    need_tk = env.needs_tk or asset_sources_need_tk(env, asset_sources)
    excluded_assets = (asset_destination_paths(env, args.assets, out_dir)
                       if args.encrypt and args.assets else set())

    def abort(code, message):
        if payload is not None:
            payload.close()
        return discard_output(out_dir, code, message)

    def prepare_launcher():
        ensure_dir(out_dir)
        copy_file(launcher, exe_path)
        try:
            _apply_icon(exe_path, icon_path, helper)
            if icon_path is not None:
                log("  + icon: %s" % icon_path)
            if version_info is not None:
                _apply_version_info(exe_path, version_info, helper)
                log("  + version-info: %s" % version_info_path)
            if args.require_admin:
                _set_marker(exe_path, helper, "require-admin")
                log("  + require-admin: enabled")
            if args.single_instance:
                _set_marker(exe_path, helper, "single-instance")
                log("  + single-instance: enabled")
            if args.anti_vm:
                _set_marker(exe_path, helper, "anti-vm")
                log("  + anti-vm: enabled")
            if args.encrypt:
                _set_marker(exe_path, helper, "encrypted")
                log("  + encrypted: enabled")
        except (OSError, ValueError, RuntimeError) as exc:
            log("  ! " + str(exc))
            return False
        return True

    try:
        if args.onefile:
            log("- launcher")
            if not prepare_launcher():
                return abort(2, "launcher update failed")
            payload = OnefilePayload(exe_path)
            payload.ensure_dir("")
            payload.ensure_dir("site-packages")
            if args.scripts:
                payload.ensure_dir("Scripts")
            code_payload = (EncryptedPayload(payload, excluded_assets)
                            if args.encrypt else payload)

        log("- runtime")
        runtime_plan = None
        if args.runtime_dlls is not None:
            extra = args.runtime_dlls or ""
            if args.encrypt:
                extra = (extra + ",ctypes") if extra else "ctypes"
            if '-tkinter' in split_runtime_spec(extra) and (need_tk or any(
                    os.path.basename(item).lower() == '_tkinter.pyd' for item in split_runtime_spec(extra))):
                return abort(2, 'cannot exclude explicitly requested tkinter')
            roots, runtime_errors = discover_runtime_roots(
                env, script, extra, asset_sources,
                include_modules=include_modules)
            if runtime_errors:
                for item in runtime_errors:
                    log("  ! " + item)
                return abort(2, "runtime module discovery failed")
            names = ", ".join(sorted(os.path.basename(p) for p in roots)) or "(core only)"
            log("  + runtime modules: " + names)
            runtime_plan, plan_errors = build_runtime_plan(env, roots)
            if plan_errors:
                for item in plan_errors:
                    log("  ! " + item)
                return abort(2, "runtime DLL closure failed")
        if not args.onefile:
            ensure_dir(data_dir)
            if args.scripts:
                ensure_dir(os.path.join(data_dir, "Scripts"))
            ensure_dir(os.path.join(data_dir, "site-packages"))
            payload = DirPayload(data_dir)
        code_payload = (EncryptedPayload(payload, excluded_assets)
                        if args.encrypt else payload)
        copy_runtime(env, payload, need_tk, runtime_plan=runtime_plan)

        log("- business + third-party")
        errors = []
        warnings = collect(env, code_payload, script, errors,
                           strip=args.strip, pyqt5_minimal=args.pyqt5_minimal,
                           pyside2_minimal=args.pyside2_minimal,
                           pyside6_minimal=args.pyside6_minimal,
                           pyqt6_minimal=args.pyqt6_minimal,
                           nicegui_minimal=args.nicegui_minimal,
                           opencv_minimal=args.opencv_minimal,
                           onnxruntime_minimal=args.onnxruntime_minimal,
                           scipy_minimal=args.scipy_minimal,
                           pywin32_minimal=args.pywin32_minimal,
                           scripts=args.scripts, output_dir=out_dir,
                           include_modules=include_modules)

        flet_dist = env.by_name.get("flet")
        flet_desktop = env.by_name.get("flet-desktop")
        if (flet_dist is not None and flet_dist.copied
                and flet_desktop is not None and not flet_desktop.copied):
            copied = copy_dist_closure(env, code_payload, flet_desktop,
                                       strip=args.strip, scripts=args.scripts)
            if copied:
                log("  + flet desktop support: %s" % ", ".join(copied))

        if args.flet_client:
            if flet_desktop is None:
                log("  ! --flet-client: flet-desktop is not installed for this interpreter")
                return abort(
                    3, "Flet desktop package is missing; install flet[desktop]")
            if not flet_desktop.copied:
                copied = copy_dist_closure(env, code_payload, flet_desktop,
                                           strip=args.strip, scripts=args.scripts)
                if copied:
                    log("  + flet desktop support: %s" % ", ".join(copied))
            try:
                bundle_flet_client(env, code_payload, flet_desktop)
            except (OSError, ValueError, zipfile.BadZipFile) as exc:
                log("  ! " + str(exc))
                return abort(2, "Flet client bundle failed")

        log("- assets")
        asset_errors = copy_assets(env, payload, args.assets, out_dir)
        if asset_errors:
            for item in asset_errors:
                log("  ! " + item)
            return abort(2, "asset copy failed")

        log("- entry script")
        code_payload.add_file(script, "main.py")

        if not args.onefile:
            try:
                code_payload.finish()
            except (OSError, ValueError, RuntimeError) as exc:
                log("  ! " + str(exc))
                return abort(2, "code bundle failed")
            if args.encrypt:
                try:
                    write_protection_readme(os.path.join(data_dir, ".packgo"))
                except OSError as exc:
                    log("  ! " + str(exc))
                    return abort(2, "protection notice failed")
                log("  + protection notice: core\\.packgo\\README.txt")
            log("- launcher")
            if not prepare_launcher():
                return abort(2, "launcher update failed")

        if args.onefile:
            log("- onefile")
            try:
                onefile_stats = code_payload.finish()
            except (OSError, ValueError, RuntimeError) as exc:
                log("  ! " + str(exc))
                return abort(2, "onefile bundle failed")
            if args.encrypt:
                try:
                    write_protection_readme(
                        os.path.join(out_dir, "core", ".packgo"))
                except OSError as exc:
                    log("  ! " + str(exc))
                    return abort(2, "protection notice failed")
                log("  + protection notice: core\\.packgo\\README.txt")
            log("  + archive: %d files, %.1f MB -> %.1f MB compressed" % (
                onefile_stats["files"],
                onefile_stats["uncompressed"] / 1048576.0,
                onefile_stats["archive_size"] / 1048576.0))
        if payload is not None:
            payload.close()
            payload = None
    except BaseException:
        current = payload
        payload = None
        if current is not None:
            try:
                current.close()
            except Exception as exc:
                log("  ! close failed: %s" % exc)
        cleanup_output(out_dir)
        raise

    try:
        for warning in warnings:
            log("  ! " + warning)

        if onefile_stats is not None:
            log("done: %s (1 file, %.1f MB; %d payload files, %.1f MB unpacked)" % (
                exe_path, os.path.getsize(exe_path) / 1048576.0,
                onefile_stats["files"], onefile_stats["uncompressed"] / 1048576.0))
            return 0

        count, total = output_stats(out_dir)
        log("done: %s (%d files, %.1f MB)" % (out_dir, count, total / 1048576.0))
        return 0
    except BaseException:
        cleanup_output(out_dir)
        raise


if __name__ == "__main__":
    sys.exit(main())
