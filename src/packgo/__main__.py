# __main__.py - 支持以 python -m packgo 调用命令行入口。

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
