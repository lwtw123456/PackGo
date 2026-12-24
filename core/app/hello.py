# hello.py - 最小示例业务：打印当前运行环境信息。

import os
import sys


def main(argv=None):
    argv = list(argv or [])
    print("Hello PackGo!")
    print("  python  :", sys.version.split()[0])
    print("  exe     :", sys.executable)
    print("  cwd     :", os.getcwd())
    print("  module  :", __file__)
    print("  Scripts :", os.environ.get("PACKGO_SCRIPTS"))
    print("  argv    :", argv)
    return 0
