# 本程序包含受技术保护措施保护的加密代码，仅在运行时解密并在内存中加载执行。未经书面授权的反编译、反汇编、解密及绕过技术保护措施均被禁止，AI 辅助或自动化分析同样适用。
# 上述技术措施受《著作权法》第四十九条、第五十三条及 DMCA §1201 保护。授权事宜请通过权利人公布的渠道联系。
# This program contains encrypted code protected by technical protection measures. The code is decrypted only at runtime and loaded into memory for execution. Any decompilation, disassembly, decryption, or circumvention of these technical protection measures without written authorization is prohibited, including AI-assisted or automated analysis.
# These technical measures are protected by Articles 49 and 53 of the Copyright Law and Section 1201 of the DMCA. For licensing inquiries, please contact the rights holder through the channels published by the rights holder.

import builtins
import os
import sys
import traceback
import types

PREFIX = "PACKGO"
_HAS_CONSOLE = False
_REAL_EXISTS = os.path.exists
_REAL_ISFILE = os.path.isfile

CODE_INNER_MAGIC = b"PGCODEM1"
CODE_PTR_ENV = "PACKGO_CODE_PTR"
CODE_SIZE_ENV = "PACKGO_CODE_SIZE"
CODE_EVENT_ENV = "PACKGO_CODE_EVENT"

QT_PLUGIN_DIRS = (
    ("PySide6", ("plugins",)),
    ("PySide2", ("plugins",)),
    ("PyQt6", ("Qt6", "plugins")),
    ("PyQt5", ("Qt5", "plugins")),
)
QT_QML_DIRS = (
    ("PySide6", ("qml",)),
    ("PySide2", ("qml",)),
    ("PyQt6", ("Qt6", "qml")),
    ("PyQt5", ("Qt5", "qml")),
)


def _env(name, default=""):
    return os.environ.get(name) or default


def _prepend_env(name, folders):
    old = os.environ.get(name, "")
    items = [folder for folder in folders if folder]
    if old:
        items.append(old)
    if items:
        os.environ[name] = os.pathsep.join(items)


def _messagebox(text, title="PackGo"):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(text), str(title), 0)
    except Exception:
        pass


def _fail(text):
    try:
        sys.stderr.write(str(text).rstrip() + "\n")
        sys.stderr.flush()
    except Exception:
        pass
    if not _HAS_CONSOLE:
        _messagebox(text, "PackGo - startup failed")
    return 1


def _connect_stdio():
    global _HAS_CONSOLE
    if sys.stdout is not None and sys.stderr is not None:
        _HAS_CONSOLE = True
        return
    try:
        fd = os.open("CONOUT$", os.O_RDWR | os.O_BINARY)
        stream = os.fdopen(fd, "w", errors="replace", line_buffering=True)
        sys.stdout = stream
        sys.stderr = stream
        _HAS_CONSOLE = True
    except Exception:
        try:
            stream = open(os.devnull, "w")
            sys.stdout = stream
            sys.stderr = stream
        except Exception:
            pass
    if sys.stdin is None:
        try:
            fd = os.open("CONIN$", os.O_RDWR | os.O_BINARY)
            sys.stdin = os.fdopen(fd, "r", errors="replace")
        except Exception:
            pass


def _prepare_paths(data, runtime, scripts):
    if os.path.isdir(data):
        sys.path.insert(0, data)
    site_packages = os.path.join(data, "site-packages")
    if os.path.isdir(site_packages):
        sys.path.append(site_packages)
    pywin32_dirs = (
        os.path.join(site_packages, "win32"),
        os.path.join(site_packages, "win32", "lib"),
        os.path.join(site_packages, "pythonwin"),
    )
    for folder in pywin32_dirs:
        if os.path.isdir(folder):
            sys.path.append(folder)
    for name in ("Lib", "DLLs"):
        folder = os.path.join(runtime, name)
        if os.path.isdir(folder):
            sys.path.append(folder)
    if os.path.isdir(scripts):
        sys.path.append(scripts)
    if hasattr(os, "add_dll_directory"):
        dll_dirs = [runtime, os.path.join(runtime, "DLLs"),
                    os.path.join(site_packages, "pywin32_system32")]
        for folder in dll_dirs:
            if os.path.isdir(folder):
                try:
                    os.add_dll_directory(folder)
                except OSError:
                    pass


def _prepare_environ(runtime, scripts):
    folders = [scripts, runtime, os.path.join(runtime, "DLLs")]
    _prepend_env("PATH", [folder for folder in folders if os.path.isdir(folder)])


def _prepare_qt(data):
    site_packages = os.path.join(data, "site-packages")
    plugins = [os.path.join(site_packages, pkg, *parts)
               for pkg, parts in QT_PLUGIN_DIRS]
    qml_dirs = [os.path.join(site_packages, pkg, *parts)
                for pkg, parts in QT_QML_DIRS]
    plugins = [folder for folder in plugins if os.path.isdir(folder)]
    qml_dirs = [folder for folder in qml_dirs if os.path.isdir(folder)]
    if plugins:
        _prepend_env("QT_PLUGIN_PATH", plugins)
    if qml_dirs:
        _prepend_env("QML2_IMPORT_PATH", qml_dirs)
        _prepend_env("QML_IMPORT_PATH", qml_dirs)


def _publish_env():
    for key, value in os.environ.items():
        if key != PREFIX and not key.startswith(PREFIX + "_"):
            continue
        if not hasattr(sys, key):
            setattr(sys, key, value)


def _u32(data, offset):
    return int.from_bytes(data[offset:offset + 4], "little")


def _u64(data, offset):
    return int.from_bytes(data[offset:offset + 8], "little")


def _signal_code_buffer(event_name):
    if not event_name:
        return
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenEventW.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.OpenEventW.restype = wintypes.HANDLE
        kernel32.SetEvent.argtypes = [wintypes.HANDLE]
        kernel32.SetEvent.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenEventW(0x0002, False, event_name)
        if not handle:
            return
        try:
            kernel32.SetEvent(handle)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        pass


def _parse_code_bundle(inner, data_dir):
    if len(inner) < 16 or inner[:8] != CODE_INNER_MAGIC:
        raise ValueError("invalid code bundle payload header")
    if _u32(inner, 8) != 1:
        raise ValueError("unsupported code bundle payload version")
    count = _u32(inner, 12)
    pos = 16
    files = {}
    seen = set()
    for _ in range(count):
        if pos + 12 > len(inner):
            raise ValueError("code bundle entry header is truncated")
        path_length = _u32(inner, pos)
        data_length = _u64(inner, pos + 4)
        pos += 12
        if path_length == 0 or path_length > 32767 or pos + path_length > len(inner):
            raise ValueError("invalid code bundle entry path length")
        try:
            rel = inner[pos:pos + path_length].decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("invalid code bundle entry path encoding")
        pos += path_length
        if rel.startswith("/") or "\\" in rel or ":" in rel:
            raise ValueError("invalid code bundle entry path")
        parts = rel.split("/")
        if any(not part or part in (".", "..") for part in parts):
            raise ValueError("invalid code bundle entry path")
        if data_length > len(inner) - pos:
            raise ValueError("code bundle entry data is truncated")
        data = inner[pos:pos + data_length]
        pos += data_length
        key = rel.lower()
        if key in seen:
            raise ValueError("duplicate code bundle entry: " + rel)
        seen.add(key)
        origin = os.path.join(data_dir, *rel.split("/"))
        try:
            files[rel] = compile(data, origin, "exec", dont_inherit=True)
        except SyntaxError as exc:
            raise ValueError("invalid code bundle module %s: %s" % (rel, exc))
        del data
    if pos != len(inner):
        raise ValueError("code bundle payload has trailing bytes")
    return files


def _read_code_bundle():
    ptr_text = os.environ.pop(CODE_PTR_ENV, "")
    size_text = os.environ.pop(CODE_SIZE_ENV, "")
    event_name = os.environ.pop(CODE_EVENT_ENV, "")
    try:
        if not ptr_text or not size_text:
            raise ValueError("missing decrypted code bundle")
        try:
            size = int(size_text)
            pointer = int(ptr_text)
        except ValueError:
            raise ValueError("invalid decrypted code bundle")
        if size < 0 or pointer <= 0:
            raise ValueError("invalid decrypted code bundle")
        if size == 0:
            return b""
        import ctypes
        return ctypes.string_at(pointer, size)
    finally:
        _signal_code_buffer(event_name)


def _load_code_bundle(data_dir):
    raw = _read_code_bundle()
    try:
        return _parse_code_bundle(raw, data_dir)
    finally:
        del raw


class _BundleResourcePath(object):
    def __init__(self, finder, rel=""):
        self.finder = finder
        self.rel = rel.strip("/")

    @property
    def name(self):
        if not self.rel:
            return os.path.basename(self.finder.data_dir)
        return self.rel.rsplit("/", 1)[-1]

    def _actual(self):
        if not self.rel:
            return self.finder.data_dir
        return os.path.join(self.finder.data_dir, *self.rel.split("/"))

    def _virtual_exists(self):
        if not self.rel:
            return False
        return self.finder._lookup(self.rel) is not None

    def is_file(self):
        return self._virtual_exists() or os.path.isfile(self._actual())

    def is_dir(self):
        if not self.rel:
            return True
        return self.finder._has_dir(self.rel) or os.path.isdir(self._actual())

    def _join(self, parts):
        rel = self.rel
        for raw in parts:
            part = str(raw).replace("\\", "/").strip("/")
            if not part:
                continue
            for piece in part.split("/"):
                if piece in ("", "."):
                    continue
                if piece == "..":
                    raise ValueError("invalid resource path")
                rel = (rel + "/" + piece) if rel else piece
        return _BundleResourcePath(self.finder, rel)

    def joinpath(self, *descendants):
        return self._join(descendants)

    __truediv__ = joinpath

    def iterdir(self):
        if not self.is_dir():
            raise FileNotFoundError(self.rel)
        children = {}
        for name, _ispkg in self.finder._list_dir_names(self.rel):
            children[name.lower()] = name
        actual = self._actual()
        if os.path.isdir(actual):
            try:
                for name in os.listdir(actual):
                    lower = name.lower()
                    if lower not in children:
                        children[lower] = name
            except OSError:
                pass
        for lower in sorted(children):
            yield _BundleResourcePath(self.finder,
                                      (self.rel + "/" if self.rel else "") +
                                      children[lower])

    def open(self, mode="r", *args, **kwargs):
        if self._virtual_exists():
            raise OSError("source is not available for encrypted code")
        return open(self._actual(), mode, *args, **kwargs)

    def read_bytes(self):
        if self._virtual_exists():
            raise OSError("source is not available for encrypted code")
        with open(self._actual(), "rb") as handle:
            return handle.read()

    def read_text(self, encoding=None, errors=None):
        if self._virtual_exists():
            raise OSError("source is not available for encrypted code")
        with open(self._actual(), "r", encoding=encoding, errors=errors) as handle:
            return handle.read()

    def __repr__(self):
        return "<BundleResourcePath %s>" % self.rel


class _BundleResourceReader(object):
    def __init__(self, finder, rel):
        self.finder = finder
        self.rel = rel

    def files(self):
        return _BundleResourcePath(self.finder, self.rel)

    def open_resource(self, resource):
        return self.files().joinpath(resource).open("rb")

    def resource_path(self, resource):
        path = self.files().joinpath(resource)
        actual = path._actual() if hasattr(path, "_actual") else None
        if actual is not None and _REAL_ISFILE(actual):
            return actual
        raise FileNotFoundError(resource)

    def is_resource(self, name):
        try:
            return self.files().joinpath(name).is_file()
        except Exception:
            return False

    def contents(self):
        try:
            return [item.name for item in self.files().iterdir()]
        except Exception:
            return []


class _CodeBundleLoader(object):
    def __init__(self, finder, fullname, origin, code, is_package, rel):
        self.finder = finder
        self.fullname = fullname
        self.origin = origin
        self.code = code
        self.is_package_flag = is_package
        self.rel = rel

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        exec(self.code, module.__dict__)

    def get_filename(self, fullname):
        return self.origin

    def get_code(self, fullname):
        return self.code

    def get_source(self, fullname):
        return None

    def is_package(self, fullname):
        return self.is_package_flag

    def get_data(self, path):
        rel = self.finder._rel_path(path)
        if rel is not None and self.finder._lookup(rel) is not None:
            raise OSError("source is not available for encrypted code")
        with open(path, "rb") as handle:
            return handle.read()

    def get_resource_reader(self, fullname):
        if not self.is_package_flag:
            return None
        parent = self.rel.rsplit("/", 1)[0] if "/" in self.rel else ""
        return _BundleResourceReader(self.finder, parent)


class _CodeBundleFinder(object):
    def __init__(self, data_dir, files):
        self.data_dir = os.path.abspath(data_dir)
        self.files = dict(files)
        self._files_ci = {}
        self._dirs_ci = set()
        for rel, code in self.files.items():
            self._files_ci[rel.lower()] = (rel, code)
            parts = rel.split("/")[:-1]
            current = []
            for part in parts:
                current.append(part)
                self._dirs_ci.add("/".join(current).lower())

    def _rel_path(self, path):
        if not path:
            path = os.getcwd()
        try:
            rel = os.path.relpath(os.path.abspath(path), self.data_dir)
        except (OSError, ValueError):
            return None
        if rel == ".":
            return ""
        if rel == ".." or rel.startswith(".." + os.sep) or os.path.isabs(rel):
            return None
        return rel.replace(os.sep, "/")

    def _lookup(self, rel):
        return self._files_ci.get(rel.lower())

    def _virtual_exists(self, path):
        if isinstance(path, int):
            return False
        try:
            raw = os.fspath(path)
        except TypeError:
            return False
        if isinstance(raw, bytes):
            try:
                raw = os.fsdecode(raw)
            except Exception:
                return False
        rel = self._rel_path(raw)
        if not rel:
            return False
        return self._lookup(rel) is not None

    def _has_dir(self, rel):
        if not rel:
            return True
        return rel.lower() in self._dirs_ci

    def _list_dir_names(self, prefix_rel):
        prefix_l = (prefix_rel + "/").lower() if prefix_rel else ""
        result = {}
        for rel in self.files:
            rel_l = rel.lower()
            if prefix_l and not rel_l.startswith(prefix_l):
                continue
            rest = rel[len(prefix_l):]
            if not rest:
                continue
            if "/" in rest:
                name = rest.split("/", 1)[0]
                if not name or name == "__pycache__":
                    continue
                result[name.lower()] = (name, True)
            else:
                if not rest.lower().endswith(".py"):
                    continue
                name = rest[:-3]
                if not name or name in ("__init__", "__pycache__"):
                    continue
                current = result.get(name.lower())
                if current is not None and current[1]:
                    continue
                result[name.lower()] = (name, False)
        return list(result.values())

    def _extension_present(self, entry_dir, tail):
        try:
            from importlib.machinery import EXTENSION_SUFFIXES
        except Exception:
            return False
        for suffix in EXTENSION_SUFFIXES:
            if _REAL_ISFILE(os.path.join(entry_dir, tail + suffix)):
                return True
        return False

    def find_spec(self, fullname, path=None, target=None):
        tail = fullname.rsplit(".", 1)[-1]
        paths = sys.path if path is None else path
        if isinstance(paths, str):
            paths = [paths]
        from importlib.machinery import ModuleSpec
        for entry in list(paths):
            if not isinstance(entry, str):
                continue
            entry_dir = os.path.abspath(entry or os.getcwd())
            prefix = self._rel_path(entry_dir)
            if prefix is None:
                continue
            if self._extension_present(entry_dir, tail):
                return None
            physical = os.path.join(entry_dir, tail + ".py")
            physical_pkg = os.path.join(entry_dir, tail, "__init__.py")
            if _REAL_ISFILE(physical) or _REAL_ISFILE(physical_pkg):
                return None
            base = (prefix + "/" + tail) if prefix else tail
            hit = self._lookup(base + "/__init__.py")
            is_package = hit is not None
            origin = os.path.join(entry_dir, tail, "__init__.py")
            if hit is None:
                hit = self._lookup(base + ".py")
                origin = os.path.join(entry_dir, tail + ".py")
            if hit is None:
                continue
            rel_actual, code = hit
            loader = _CodeBundleLoader(self, fullname, origin, code,
                                       is_package, rel_actual)
            spec = ModuleSpec(fullname, loader, origin=origin,
                              is_package=is_package)
            spec.has_location = True
            if is_package:
                spec.submodule_search_locations = [os.path.join(entry_dir, tail)]
            return spec
        return None


def _hook_pkgutil(finder):
    try:
        import pkgutil
    except Exception:
        return
    original = pkgutil.iter_modules
    if getattr(original, "_packgo_bundle", False):
        return

    def iter_modules(path=None, prefix=""):
        seen = set()
        for info in original(path, prefix):
            seen.add((info.name.lower(), bool(info.ispkg)))
            yield info
        paths = sys.path if path is None else path
        if isinstance(paths, str):
            paths = [paths]
        for entry in list(paths):
            if not isinstance(entry, str):
                continue
            try:
                entry_dir = os.path.abspath(entry or os.getcwd())
            except OSError:
                continue
            rel = finder._rel_path(entry_dir)
            if rel is None:
                continue
            for name, ispkg in finder._list_dir_names(rel):
                full = prefix + name
                key = (full.lower(), bool(ispkg))
                if key in seen:
                    continue
                seen.add(key)
                yield pkgutil.ModuleInfo(finder, full, ispkg)

    iter_modules._packgo_bundle = True
    pkgutil.iter_modules = iter_modules


def _patch_code_file_access(finder):
    if getattr(os.path.exists, "_packgo_bundle", False):
        return
    import builtins
    original_exists = _REAL_EXISTS
    original_isfile = _REAL_ISFILE
    original_open = builtins.open

    def exists(path):
        try:
            if original_exists(path):
                return True
        except (OSError, ValueError, TypeError):
            return False
        return finder._virtual_exists(path)

    def isfile(path):
        try:
            if original_isfile(path):
                return True
        except (OSError, ValueError, TypeError):
            return False
        return finder._virtual_exists(path)

    class BundleOpen(object):
        _packgo_bundle = True

        def __call__(self, file, mode="r", buffering=-1, encoding=None,
                     errors=None, newline=None, closefd=True, opener=None):
            if isinstance(mode, str) and not any(ch in mode for ch in "wax+"):
                try:
                    return original_open(file, mode=mode, buffering=buffering,
                                         encoding=encoding, errors=errors,
                                         newline=newline, closefd=closefd,
                                         opener=opener)
                except FileNotFoundError:
                    if finder._virtual_exists(file):
                        raise OSError(
                            "source is not available for encrypted code")
                    raise
            return original_open(file, mode=mode, buffering=buffering,
                                 encoding=encoding, errors=errors,
                                 newline=newline, closefd=closefd,
                                 opener=opener)

    exists._packgo_bundle = True
    isfile._packgo_bundle = True
    bundle_open = BundleOpen()
    os.path.exists = exists
    os.path.isfile = isfile
    builtins.open = bundle_open
    try:
        import io
        io.open = bundle_open
    except Exception:
        pass


def _install_code_bundle(data_dir, files):
    finder = _CodeBundleFinder(data_dir, files)
    try:
        from importlib.machinery import PathFinder
        for index, item in enumerate(sys.meta_path):
            if item is PathFinder:
                sys.meta_path.insert(index, finder)
                break
        else:
            sys.meta_path.append(finder)
    except Exception:
        sys.meta_path.insert(0, finder)
    _patch_code_file_access(finder)
    _hook_pkgutil(finder)
    return finder


def _new_script_module(name, filename):
    module = types.ModuleType(name)
    module.__file__ = filename
    module.__package__ = None
    module.__spec__ = None
    module.__loader__ = None
    module.__cached__ = None
    module.__builtins__ = builtins
    return module


def _read_script_code(script):
    with open(script, "rb") as handle:
        return compile(handle.read(), script, "exec")


def _load_spawn_main(script, code_files=None):
    current = sys.modules.get("__main__")
    if getattr(current, "__file__", None) == script:
        return current
    if code_files is not None:
        code = code_files.get("main.py")
        if code is None:
            return None
        module = _new_script_module("__mp_main__", script)
        exec(code, module.__dict__)
        sys.modules["__main__"] = sys.modules["__mp_main__"] = module
        return module
    if not os.path.isfile(script):
        return None
    import runpy
    content = runpy.run_path(script, run_name="__mp_main__")
    module = _new_script_module("__mp_main__", script)
    module.__dict__.update(content)
    sys.modules["__main__"] = sys.modules["__mp_main__"] = module
    return module


def _run_script(script, code_files=None):
    sys.argv = [script] + sys.argv[2:]
    if code_files is not None:
        code = code_files.get("main.py")
        if code is None:
            raise RuntimeError("Cannot find main.py in the code bundle")
    else:
        code = _read_script_code(script)
    module = _new_script_module("__main__", script)
    sys.modules["__main__"] = module
    exec(code, module.__dict__)


def _run_spawn_child(script, code_files=None):
    try:
        marker = sys.argv.index("--multiprocessing-fork", 2)
    except ValueError:
        return False
    code_index = None
    loaded_main = None
    for index in range(marker - 1, 1, -1):
        if sys.argv[index] == "-c" and index + 1 < marker:
            code_index = index + 1
            break
    if code_index is None:
        names = []
        for token in sys.argv[marker + 1:]:
            key, _sep, value = token.partition("=")
            if key in ("parent_pid", "pipe_handle"):
                names.append("%s=%d" % (key, int(value)))
        if len(names) < 2:
            return False
        loaded_main = _load_spawn_main(script, code_files)
        child_code = ("from multiprocessing.spawn import spawn_main; "
                      "spawn_main(%s)" % ", ".join(names))
    else:
        child_code = sys.argv[code_index]
    sys.argv = ["-c"] + sys.argv[marker:]
    if loaded_main is not None:
        module = loaded_main
    else:
        module = _new_script_module("__main__", "<multiprocessing spawn>")
        sys.modules["__main__"] = module
    exec(compile(child_code, "<multiprocessing spawn>", "exec"), module.__dict__)
    return True


def _bootstrap():
    script = sys.argv[1] if len(sys.argv) > 1 else _env("PACKGO_SCRIPT")
    _connect_stdio()
    data = _env("PACKGO_DATA")
    runtime = _env("PACKGO_RUNTIME")
    scripts = _env("PACKGO_SCRIPTS")
    if not data or not os.path.isdir(data):
        return _fail("Cannot find the data directory:\n%s" % data)
    if _env("PACKGO_ONEFILE_DIR"):
        sys._MEIPASS = data
        sys.frozen = True
    try:
        os.chdir(data)
    except OSError as exc:
        return _fail("Cannot switch to the data directory:\n%s\n%s" % (data, exc))
    if not script:
        script = os.path.join(data, "main.py")
    _prepare_paths(data, runtime, scripts)
    _prepare_environ(runtime, scripts)
    _prepare_qt(data)
    code_files = None
    if os.environ.get(CODE_PTR_ENV):
        try:
            code_files = _load_code_bundle(data)
        except Exception as exc:
            return _fail("Cannot load encrypted code bundle:\n%s" % exc)
        if "main.py" not in code_files:
            return _fail("Cannot find the entry script in the encrypted code bundle:\n%s" % script)
    elif not script or not os.path.isfile(script):
        return _fail("Cannot find the entry script:\n%s" % script)
    _publish_env()
    if code_files is not None:
        sys.frozen = True
        _install_code_bundle(data, code_files)

    def MessageBox(msg, info="Message"):
        _messagebox(msg, info)
        return 0

    os.MessageBox = MessageBox
    if _run_spawn_child(script, code_files):
        return 0
    _run_script(script, code_files)
    return 0


if __name__ == "__main__":
    try:
        _exit_code = _bootstrap()
    except SystemExit:
        raise
    except BaseException:
        _exit_code = _fail(traceback.format_exc())
    sys.exit(_exit_code)
