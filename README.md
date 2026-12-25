# PackGo

**快**——本机实测约 **3 秒**完成一次打包。

面向 Windows x64 的 Python 桌面程序打包器：从完整的 Python 安装中复制解释器、标准库与第三方依赖，生成一个带启动器的独立目录；目标机器无需安装 Python，运行生成的 exe 即可启动 `core\main.py`。

## 安装

### pip（推荐）

```powershell
pip install packgo
packgo --version
```

仅支持 Windows x64（wheel 平台标签 `win_amd64`），要求 Python 3.8+。也提供 `packgo` 控制台命令与 `python -m packgo`。

### 从源码构建

需要 CMake 3.15+、Visual Studio C++ 工具链和 Python 3：

```powershell
.\build.bat x64
```

产物：`build\x64\bin\PackGo.exe`（启动器）和 `packgo_pack.exe`（打包器）。`packgo_pack.exe` 以同目录的 `PackGo.exe` 作为启动器模板，两个文件必须放在一起。

## 用法

```powershell
packgo <script.py> [options]
```

| 参数 | 说明 |
| --- | --- |
| `--python PATH` | 运行时来源的 Python 解释器或安装目录；默认依次用 `PACKGO_PYTHON`、PATH 上的 `python`、`.py` 文件关联的解释器。须指向完整安装（含 `python3.dll`、`DLLs`、`Lib`），venv/uv 根目录不行 |
| `--out DIR` | 输出目录，默认是脚本同目录下的 `<脚本名>\` |
| `--name NAME` | 项目名和 exe 名，默认脚本文件名 |
| `--icon PATH` | exe 图标；支持 `.ico` 及 PNG/JPEG/BMP/TGA/GIF，不传则不带图标 |
| `--require-admin` | 未以管理员运行时经 UAC 提权重启，并传递原参数 |
| `--single-instance` | 同一可执行文件只允许运行一个实例，重复启动时新进程立即退出 |
| `--force` | 覆盖已存在的输出目录 |
| `-v` / `--verbose` | 输出最终选中的解释器 |
| `--help` / `--version` | 帮助 / 版本 |

**资源与入口**

| 参数 | 说明 |
| --- | --- |
| `--assets PATH[,PATH...]` | 把文件、目录或 glob 复制进 `core`（相对脚本目录） |
| `--scripts` | 把 pip 的 console/gui 入口复制到 `core\Scripts` |
| `--flet-client` | 从 `~/.flet/client` 缓存打包 Flet 桌面客户端 |

**裁剪**

| 参数 | 说明 |
| --- | --- |
| `--runtime-dlls [MODULES]` | 按 import 图裁剪 `.runtime` 中的扩展模块；可追加逗号分隔的模块名（如 `ssl,sqlite3`） |
| `--strip` | 删除 `.dist-info`、测试/开发目录、头文件、`.pdb`、`.lib`、`.exp` |
| `--pyqt5-minimal` / `--pyside2-minimal` / `--pyside6-minimal` / `--pyqt6-minimal` | 只保留实际 import 到的 Qt 模块、DLL 和插件 |
| `--nicegui-minimal` / `--opencv-minimal` / `--onnxruntime-minimal` / `--scipy-minimal` / `--pywin32-minimal` | 按 import 闭包删掉用不到的组件 |

`--strip` 删掉 `.dist-info` 后，`importlib.metadata.version()` 一类的元数据查询会失效。`*-minimal` 系列和 `--runtime-dlls` 依赖对 `.py` 的静态 import 分析，动态导入或运行时拼接路径加载的模块需要通过 `--assets` 或 `--runtime-dlls MODULES` 显式补充。

## 输出

```text
<out>\
├─ <name>.exe
└─ core\
   ├─ main.py
   ├─ Scripts\          仅 --scripts 时生成
   ├─ .runtime\         解释器、运行时 DLL、标准库
   └─ site-packages\    第三方库
```

`<name>.exe` 是启动器副本，`core` 是内容目录，入口脚本复制为 `core\main.py`。

## 工作原理

- **启动器 `PackGo.exe`**：内嵌 `bootstrap/packgo_entry.py`。启动时检查部署目录、修正 `Scripts` 入口的解释器路径、补齐 `python*._pth`，按标记资源决定是否提权与检查单实例互斥体，加载 `core\.runtime\python3.dll`，以隔离模式通过 `Py_Main` 运行 `core\main.py`。
- **打包器 `packgo_pack.exe`**：内嵌 `packer/packgo_pack.py`。从入口脚本起用 `ast` 静态解析 import，复制业务代码、第三方库和运行时，按需裁剪并写入 exe 图标。
- **`packgo` 命令**：`src\packgo\cli.py`，把参数转发给 `packgo_pack.exe`。

## 从源码打 wheel

```powershell
python -m pip wheel . --no-deps --no-build-isolation -w dist
```

`setup.py` 的 `build_py` 钩子会把 `build\x64\bin` 下编译好的两个 exe 复制进 wheel 的 `packgo\bin\`。

## 目录

```text
PackGo\
├─ bootstrap\packgo_entry.py   启动逻辑（嵌入 PackGo.exe）
├─ core\                       示例内容目录：main.py、app\hello.py
├─ packer\                     打包核心、C++ 外壳、图标写入、CMake 嵌入脚本
├─ src\packgo\                 Python 包与 CLI
├─ tools\                      嵌入 bootstrap / 复制 Scripts 入口的脚本
├─ third_party\stb_image.h     图片解码（public domain）
├─ CMakeLists.txt / build.bat / pyproject.toml / setup.py / MANIFEST.in
└─ LICENSE / README.md
```

## 许可

MIT License，详见 [LICENSE](LICENSE)。
