# cli.py - packgo 命令行入口：定位 packgo_pack.exe 并转发参数。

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

    return subprocess.call([str(packer), *args])


if __name__ == "__main__":
    raise SystemExit(main())
