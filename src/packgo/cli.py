# cli.py - packgo 命令行入口：无参数时打开 GUI，否则转发参数给 packgo_pack.exe。

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import List, Optional


def _packer_path() -> Path:
    override = os.environ.get("PACKGO_PACKER")
    if override:
        return Path(override).expanduser()
    return Path(__file__).resolve().parent / "bin" / "packgo_pack.exe"


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    packer = _packer_path()

    if not packer.is_file():
        print(
            "packgo: packer binary not found: %s\n"
            "Build it with CMake or reinstall the wheel." % packer,
            file=sys.stderr,
        )
        return 2

    if os.name != "nt":
        print("packgo: this package currently supports Windows x64 only.",
              file=sys.stderr)
        return 2

    if not args:
        try:
            from .gui import main as gui_main
        except ImportError as exc:
            print("packgo: tkinter is required to launch the GUI: %s" % exc,
                  file=sys.stderr)
            return 2
        return gui_main(packer)

    return subprocess.call([str(packer), *args])


if __name__ == "__main__":
    raise SystemExit(main())
