# setup.py - wheel 构建钩子：把编译好的 PackGo.exe 与 packgo_pack.exe 复制进 packgo/bin。

from __future__ import annotations

import os
import shutil
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py


BINARIES = ("PackGo.exe", "packgo_pack.exe")


def _find_bin_dir(root: Path) -> Path:
    override = os.environ.get("PACKGO_BIN_DIR")
    if override:
        return Path(override).expanduser()
    candidates = [root / "build" / "x64" / "bin", root / "build" / "bin"]
    build_root = root / "build"
    if build_root.is_dir():
        candidates.extend(sorted(build_root.glob("*/bin")))
    for candidate in candidates:
        if all((candidate / name).is_file() for name in BINARIES):
            return candidate
    return candidates[0]


class BuildPy(build_py):
    def run(self) -> None:
        super().run()
        source = _find_bin_dir(Path(__file__).resolve().parent)
        missing = [name for name in BINARIES if not (source / name).is_file()]
        if missing:
            raise RuntimeError(
                "missing built binaries in %s: %s (run build.bat x64 first)"
                % (source, ", ".join(missing))
            )
        target = Path(self.build_lib) / "packgo" / "bin"
        target.mkdir(parents=True, exist_ok=True)
        for name in BINARIES:
            shutil.copy2(source / name, target / name)


setup(cmdclass={"build_py": BuildPy})
