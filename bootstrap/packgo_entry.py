# packgo_entry.py - embedded bootstrap: prepares the runtime, then runs the
# business script as __main__ and forwards its exit code. ASCII-only.

import builtins
import os
import sys
import traceback
import types

PREFIX = "PACKGO"
_HAS_CONSOLE = False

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


def _load_spawn_main(script):
    current = sys.modules.get("__main__")
    if getattr(current, "__file__", None) == script:
        return current
    if not os.path.isfile(script):
        return None
    import runpy
    module = types.ModuleType("__mp_main__")
    content = runpy.run_path(script, run_name="__mp_main__")
    module.__dict__.update(content)
    sys.modules["__main__"] = sys.modules["__mp_main__"] = module
    return module


def _run_script(script):
    sys.argv = [script] + sys.argv[2:]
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


def _run_spawn_child(script):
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
        loaded_main = _load_spawn_main(script)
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
    if not script or not os.path.isfile(script):
        return _fail("Cannot find the entry script:\n%s" % script)
    _prepare_paths(data, runtime, scripts)
    _prepare_environ(runtime, scripts)
    _prepare_qt(data)
    _publish_env()

    def MessageBox(msg, info="Message"):
        _messagebox(msg, info)
        return 0

    os.MessageBox = MessageBox
    if _run_spawn_child(script):
        return 0
    _run_script(script)
    return 0


if __name__ == "__main__":
    try:
        _exit_code = _bootstrap()
    except SystemExit:
        raise
    except BaseException:
        _exit_code = _fail(traceback.format_exc())
    sys.exit(_exit_code)
