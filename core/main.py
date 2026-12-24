# main.py - 示例业务入口，调用 app.hello.main 并返回其退出码。

import sys

from app.hello import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
