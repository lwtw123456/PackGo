# packgo_entry.py - embedded bootstrap: prepares the runtime, then runs the
# business script as __main__ and forwards its exit code. ASCII-only.

import builtins
import os
import sys
import traceback
import types

PREFIX = "PACKGO"
_HAS_CONSOLE = False
_REAL_EXISTS = os.path.exists
_REAL_ISFILE = os.path.isfile

CODE_BUNDLE_MAGIC = b"PGCODE01"
CODE_BUNDLE_VERSION = 1
CODE_BUNDLE_ALGORITHM_RAW = 0
CODE_BUNDLE_ALGORITHM_XPRESS_HUFF = 4
CODE_BUNDLE_HEADER_SIZE = 44
CODE_BUNDLE_TAG_SIZE = 16
CODE_INNER_MAGIC = b"PGCODEM1"
CODE_BUNDLE_REL = os.path.join(".packgo", "code.pak")
CODE_KEY_ENV = "PACKGO_CODE_KEY"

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


def _cng_decrypt_gcm(key, nonce, ciphertext, aad, tag):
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

    dll = ctypes.WinDLL("bcrypt", use_last_error=True)
    dll.BCryptOpenAlgorithmProvider.argtypes = [
        ctypes.POINTER(wintypes.HANDLE), ctypes.c_wchar_p,
        ctypes.c_wchar_p, wintypes.ULONG]
    dll.BCryptOpenAlgorithmProvider.restype = ctypes.c_long
    dll.BCryptSetProperty.argtypes = [
        wintypes.HANDLE, ctypes.c_wchar_p, ctypes.c_void_p,
        wintypes.ULONG, wintypes.ULONG]
    dll.BCryptSetProperty.restype = ctypes.c_long
    dll.BCryptGenerateSymmetricKey.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE),
        ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p,
        wintypes.ULONG, wintypes.ULONG]
    dll.BCryptGenerateSymmetricKey.restype = ctypes.c_long
    dll.BCryptDecrypt.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.ULONG,
        ctypes.POINTER(AuthInfo), ctypes.c_void_p, wintypes.ULONG,
        ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG),
        wintypes.ULONG]
    dll.BCryptDecrypt.restype = ctypes.c_long
    dll.BCryptDestroyKey.argtypes = [wintypes.HANDLE]
    dll.BCryptDestroyKey.restype = ctypes.c_long
    dll.BCryptCloseAlgorithmProvider.argtypes = [wintypes.HANDLE, wintypes.ULONG]
    dll.BCryptCloseAlgorithmProvider.restype = ctypes.c_long

    if len(key) != 32:
        raise ValueError("invalid code bundle key length")
    if len(nonce) != 12:
        raise ValueError("invalid code bundle nonce length")
    if len(tag) != 16:
        raise ValueError("invalid code bundle tag length")
    alg = wintypes.HANDLE()
    hkey = wintypes.HANDLE()
    status = dll.BCryptOpenAlgorithmProvider(
        ctypes.byref(alg), "AES", None, 0)
    if status < 0:
        raise OSError("BCryptOpenAlgorithmProvider failed: 0x%08X" %
                      (status & 0xffffffff))
    try:
        mode = ctypes.create_unicode_buffer("ChainingModeGCM")
        status = dll.BCryptSetProperty(
            alg, "ChainingMode", mode, ctypes.sizeof(mode), 0)
        if status < 0:
            raise OSError("BCryptSetProperty failed: 0x%08X" %
                          (status & 0xffffffff))
        key_buf = (ctypes.c_char * len(key)).from_buffer_copy(key)
        status = dll.BCryptGenerateSymmetricKey(
            alg, ctypes.byref(hkey), None, 0, key_buf, len(key), 0)
        if status < 0:
            raise OSError("BCryptGenerateSymmetricKey failed: 0x%08X" %
                          (status & 0xffffffff))
        nonce_buf = (ctypes.c_char * len(nonce)).from_buffer_copy(nonce)
        aad_buf = ((ctypes.c_char * len(aad)).from_buffer_copy(aad)
                   if aad else None)
        data_buf = ((ctypes.c_char * len(ciphertext)).from_buffer_copy(ciphertext)
                    if ciphertext else None)
        out_buf = (ctypes.create_string_buffer(len(ciphertext))
                   if ciphertext else None)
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
        status = dll.BCryptDecrypt(
            hkey, data_buf, len(ciphertext), ctypes.byref(info), None, 0,
            out_buf, len(ciphertext), ctypes.byref(got), 0)
        if status < 0:
            raise OSError("code bundle authentication failed: 0x%08X" %
                          (status & 0xffffffff))
        if got.value != len(ciphertext):
            raise OSError("code bundle decrypt size mismatch")
        return out_buf.raw[:got.value] if out_buf is not None else b""
    finally:
        if hkey.value:
            dll.BCryptDestroyKey(hkey)
        if alg.value:
            dll.BCryptCloseAlgorithmProvider(alg, 0)


def _xpress_decompress(data, expected_size):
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
    if not create(CODE_BUNDLE_ALGORITHM_XPRESS_HUFF, None,
                  ctypes.byref(handle)):
        raise OSError("CreateDecompressor failed: %d" %
                      ctypes.get_last_error())
    try:
        if expected_size == 0:
            return b""
        out = ctypes.create_string_buffer(expected_size)
        src = ((ctypes.c_char * len(data)).from_buffer_copy(data)
               if data else None)
        size = ctypes.c_size_t(0)
        if not decompress(handle, src, len(data), out, expected_size,
                          ctypes.byref(size)):
            raise OSError("Decompress failed: %d" %
                          ctypes.get_last_error())
        if size.value != expected_size:
            raise OSError("unexpected code bundle decompressed size")
        return out.raw[:size.value]
    finally:
        close(handle)


def _parse_code_bundle(inner):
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
        files[rel] = data
    if pos != len(inner):
        raise ValueError("code bundle payload has trailing bytes")
    return files


def _load_code_bundle(path):
    with open(path, "rb") as handle:
        raw = handle.read()
    if len(raw) < CODE_BUNDLE_HEADER_SIZE + CODE_BUNDLE_TAG_SIZE:
        raise ValueError("encrypted code bundle is truncated")
    if raw[:8] != CODE_BUNDLE_MAGIC or _u32(raw, 8) != CODE_BUNDLE_VERSION:
        raise ValueError("invalid encrypted code bundle header")
    algorithm = _u32(raw, 12)
    nonce = raw[16:28]
    compressed_size = _u64(raw, 28)
    plain_size = _u64(raw, 36)
    if len(raw) != (CODE_BUNDLE_HEADER_SIZE + CODE_BUNDLE_TAG_SIZE +
                    compressed_size):
        raise ValueError("invalid encrypted code bundle size")
    key_hex = os.environ.pop(CODE_KEY_ENV, "")
    if not key_hex:
        raise ValueError("missing encrypted code bundle key")
    try:
        key = bytes.fromhex(key_hex)
    except ValueError:
        raise ValueError("invalid encrypted code bundle key")
    tag = raw[CODE_BUNDLE_HEADER_SIZE:
              CODE_BUNDLE_HEADER_SIZE + CODE_BUNDLE_TAG_SIZE]
    ciphertext = raw[CODE_BUNDLE_HEADER_SIZE + CODE_BUNDLE_TAG_SIZE:]
    plain = _cng_decrypt_gcm(key, nonce, ciphertext, raw[:CODE_BUNDLE_HEADER_SIZE],
                             tag)
    if len(plain) != compressed_size:
        raise ValueError("decrypted code bundle size mismatch")
    if algorithm == CODE_BUNDLE_ALGORITHM_XPRESS_HUFF:
        if plain_size > (1 << 31):
            raise ValueError("code bundle is too large")
        inner = _xpress_decompress(plain, plain_size)
    elif algorithm == CODE_BUNDLE_ALGORITHM_RAW:
        if len(plain) != plain_size:
            raise ValueError("code bundle payload size mismatch")
        inner = plain
    else:
        raise ValueError("unsupported code bundle algorithm")
    return _parse_code_bundle(inner)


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

    def _virtual(self):
        hit = self.finder._lookup(self.rel) if self.rel else None
        return hit[1] if hit is not None else None

    def is_file(self):
        return self._virtual() is not None or os.path.isfile(self._actual())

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
        data = self._virtual()
        if data is not None:
            if any(item in mode for item in "wa+"):
                raise OSError("encrypted code resources are read-only")
            if "b" in mode:
                import io
                return io.BytesIO(data)
            import io
            encoding = kwargs.pop("encoding", None) or "utf-8"
            errors = kwargs.pop("errors", None) or "strict"
            newline = kwargs.pop("newline", None)
            return io.TextIOWrapper(io.BytesIO(data), encoding=encoding,
                                    errors=errors, newline=newline)
        return open(self._actual(), mode, *args, **kwargs)

    def read_bytes(self):
        data = self._virtual()
        if data is not None:
            return data
        with open(self._actual(), "rb") as handle:
            return handle.read()

    def read_text(self, encoding=None, errors=None):
        data = self._virtual()
        if data is not None:
            return data.decode(encoding or "utf-8", errors or "strict")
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
    def __init__(self, finder, fullname, origin, raw, is_package, rel):
        self.finder = finder
        self.fullname = fullname
        self.origin = origin
        self.raw = raw
        self.is_package_flag = is_package
        self.rel = rel
        self._compiled = None

    def create_module(self, spec):
        return None

    def _code(self):
        if self._compiled is None:
            self._compiled = compile(self.raw, self.origin, "exec",
                                     dont_inherit=True)
        return self._compiled

    def exec_module(self, module):
        exec(self._code(), module.__dict__)

    def get_filename(self, fullname):
        return self.origin

    def get_code(self, fullname):
        return self._code()

    def get_source(self, fullname):
        try:
            import importlib.util
            return importlib.util.decode_source(self.raw)
        except Exception:
            return self.raw.decode("utf-8", "replace")

    def is_package(self, fullname):
        return self.is_package_flag

    def get_data(self, path):
        rel = self.finder._rel_path(path)
        if rel is not None:
            hit = self.finder._lookup(rel)
            if hit is not None:
                return hit[1]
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
        for rel, data in self.files.items():
            self._files_ci[rel.lower()] = (rel, data)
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

    def _virtual_data(self, path):
        if isinstance(path, int):
            return None
        try:
            raw = os.fspath(path)
        except TypeError:
            return None
        if isinstance(raw, bytes):
            try:
                raw = os.fsdecode(raw)
            except Exception:
                return None
        rel = self._rel_path(raw)
        if not rel:
            return None
        hit = self._lookup(rel)
        return hit[1] if hit is not None else None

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
            rel_actual, raw = hit
            loader = _CodeBundleLoader(self, fullname, origin, raw,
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
        return finder._virtual_data(path) is not None

    def isfile(path):
        try:
            if original_isfile(path):
                return True
        except (OSError, ValueError, TypeError):
            return False
        return finder._virtual_data(path) is not None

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
                    data = finder._virtual_data(file)
                    if data is not None and opener is None:
                        import io
                        raw = io.BytesIO(data)
                        if "b" in mode:
                            return raw
                        kwargs = {}
                        if encoding is not None:
                            kwargs["encoding"] = encoding
                        if errors is not None:
                            kwargs["errors"] = errors
                        if newline is not None:
                            kwargs["newline"] = newline
                        return io.TextIOWrapper(raw, **kwargs)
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


def _load_spawn_main(script, code_files=None):
    current = sys.modules.get("__main__")
    if getattr(current, "__file__", None) == script:
        return current
    if code_files is not None:
        raw = code_files.get("main.py")
        if raw is None:
            return None
        module = types.ModuleType("__mp_main__")
        module.__file__ = script
        module.__package__ = None
        module.__spec__ = None
        module.__loader__ = None
        module.__cached__ = None
        module.__builtins__ = builtins
        exec(compile(raw, script, "exec", dont_inherit=True), module.__dict__)
        sys.modules["__main__"] = sys.modules["__mp_main__"] = module
        return module
    if not os.path.isfile(script):
        return None
    import runpy
    module = types.ModuleType("__mp_main__")
    content = runpy.run_path(script, run_name="__mp_main__")
    module.__dict__.update(content)
    sys.modules["__main__"] = sys.modules["__mp_main__"] = module
    return module


def _run_script(script, code_files=None):
    sys.argv = [script] + sys.argv[2:]
    if code_files is not None:
        raw = code_files.get("main.py")
        if raw is None:
            raise RuntimeError("Cannot find main.py in the code bundle")
        code = compile(raw, script, "exec")
    else:
        with open(script, "rb") as handle:
            code = compile(handle.read(), script, "exec")
    module = types.ModuleType("__main__")
    module.__file__ = script
    module.__package__ = None
    module.__spec__ = None
    module.__loader__ = None
    module.__cached__ = None
    module.__builtins__ = builtins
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
        module = types.ModuleType("__main__")
        module.__file__ = "<multiprocessing spawn>"
        module.__package__ = None
        module.__spec__ = None
        module.__loader__ = None
        module.__cached__ = None
        module.__builtins__ = builtins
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
    bundle_path = os.path.join(data, CODE_BUNDLE_REL)
    if os.path.isfile(bundle_path):
        try:
            code_files = _load_code_bundle(bundle_path)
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
