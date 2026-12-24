# PackGo

PackGo 是一个面向 Windows x64 的 Python 桌面程序打包器。它从完整的 Python 安装中复制解释器、标准库和第三方依赖，生成一个带启动器的独立目录；目标机器无需安装 Python，运行生成的 exe 即可启动 `core\main.py`。

## 工作方式

- **启动器 `PackGo.exe`**：内嵌 `bootstrap/packgo_entry.py`。启动时检查部署目录、修正 `Scripts` 入口的解释器路径、补齐 `python*._pth`，加载 `core\.runtime\python3.dll`，通过 `Py_Main` 以隔离模式执行内嵌启动逻辑，再运行 `core\main.py`。
- **打包器 `packgo_pack.exe`**：内嵌 `packer/packgo_pack.py`。从入口脚本开始用 `ast` 静态解析 import，复制业务代码、第三方库和运行时，按需执行裁剪，并负责写入 exe 图标。
- **`packgo` 命令**：`src\packgo\cli.py` 将参数转发给 `packgo_pack.exe`。

## 从源码构建

需要 CMake 3.15+、Visual Studio 的 C++ 工具链，以及一个 Python 3 解释器（CMake 配置时调用它生成嵌入头文件）。

```powershell
.\build.bat x64
```

等价命令：

```powershell
cmake -S . -B build\x64 -A x64
cmake --build build\x64 --config Release
```

构建产物：

```text
build\x64\bin\PackGo.exe        启动器
build\x64\bin\packgo_pack.exe   打包器
```

`packgo_pack.exe` 使用同目录下的 `PackGo.exe` 作为启动器模板，两个文件必须放在一起。

## 用法

构建完成后可直接调用 `build\x64\bin\packgo_pack.exe`；在仓库根目录执行 `pip install .` 安装后可使用 `packgo` 命令，二者参数一致。

```text
packgo <script.py> [options]
```

### 基本参数

| 参数 | 说明 |
| --- | --- |
| `--python PATH` | 作为运行时来源的 Python 解释器或安装目录；未指定时依次使用环境变量 `PACKGO_PYTHON`、PATH 上的 `python`、`.py` 文件关联的解释器 |
| `--out DIR` | 输出目录，默认是脚本同目录下的 `<脚本名>\` |
| `--name NAME` | 项目名和 exe 名，默认取脚本文件名 |
| `--icon PATH` | 给生成的 exe 写入图标；支持 `.ico` 及 PNG、JPEG、BMP、TGA、GIF 等图片，不传则不带图标 |
| `--require-admin` | 生成的 exe 启动时若未以管理员身份运行，则通过 UAC 以管理员身份重新启动自身，并将原命令行参数传给新进程 |
| `--force` | 覆盖已存在的输出目录 |
| `-v`, `--verbose` | 输出最终选中的解释器 |
| `--help` | 显示帮助 |
| `--version` | 显示版本 |

`--python` 必须指向完整 Python 安装，其中要包含 `python3.dll`、`DLLs` 和 `Lib`；venv/uv 环境的根目录通常没有这些运行时文件。

### 资源与入口

| 参数 | 说明 |
| --- | --- |
| `--assets PATH[,PATH...]` | 把文件、目录或 glob 复制进 `core`，路径相对于脚本目录；可重复使用，也可用逗号分隔多个路径 |
| `--scripts` | 把 pip 的 console/gui 入口复制到 `core\Scripts`，启动器会在启动时修正解释器路径 |
| `--flet-client` | 从 `~/.flet/client` 缓存打包 Flet 桌面客户端，避免首次运行下载 |

### 裁剪

| 参数 | 说明 |
| --- | --- |
| `--runtime-dlls [MODULES]` | 按 import 图裁剪 `.runtime` 中的扩展模块；可追加逗号分隔的模块名（如 `ssl,sqlite3`）以保留动态导入的模块 |
| `--strip` | 删除 `.dist-info`、测试/开发目录、头文件、`.pdb`、`.lib`、`.exp` |
| `--pyqt5-minimal` | 只保留 PyQt5 实际 import 到的模块、Qt DLL 和插件 |
| `--pyside2-minimal` | 只保留 PySide2 实际 import 到的模块、Qt DLL 和插件 |
| `--pyside6-minimal` | 只保留 PySide6 实际 import 到的模块、Qt DLL 和插件 |
| `--pyqt6-minimal` | 只保留 PyQt6 实际 import 到的模块、Qt DLL 和插件 |
| `--nicegui-minimal` | 删除未使用的 NiceGUI 可选组件包 |
| `--opencv-minimal` | 删除未使用的 OpenCV FFmpeg 后端和 `cv2/data` |
| `--onnxruntime-minimal` | 只保留业务代码可选的 ONNX Runtime provider DLL |
| `--scipy-minimal` | 只保留 import 闭包到达的 SciPy 子包 |
| `--pywin32-minimal` | 未被 import 时删除 `win32com`、`win32comext`、`pythonwin` |

`--strip` 删除 `.dist-info` 后，`importlib.metadata.version()` 一类的元数据查询会失效。
`*-minimal` 系列和 `--runtime-dlls` 依据业务 `.py` 的静态 import 分析，动态导入或运行时拼接路径加载的模块需要通过 `--assets` 或 `--runtime-dlls MODULES` 显式补充。

### 图标

- `.ico` 文件按原样写入；其他图片由 `stb_image.h` 解码，生成 16、24、32、48、64、128、256 像素的 32 位图标项。
- `--icon` 路径按当前工作目录解析；图标不存在或无法解析时，本次输出会被丢弃并返回非零退出码。
- 不传 `--icon` 时，产物不写入图标资源。

## 输出目录

```text
<out>\
├─ <name>.exe
└─ core\
   ├─ main.py
   ├─ ...              业务模块与 --assets 复制的资源
   ├─ Scripts\         仅传 --scripts 时生成
   ├─ .runtime\        解释器、运行时 DLL、标准库
   └─ site-packages\   第三方库
```

`<name>.exe` 是启动器副本，`core` 是内容目录，入口脚本复制为 `core\main.py`。

## 打包 wheel

先完成 Release 构建并确认 `build\x64\bin` 下有两个 exe，再执行：

```powershell
python -m pip wheel . --no-deps --no-build-isolation -w dist
```

构建时 `setup.py` 的 `build_py` 钩子会把两个 exe 复制进 wheel 的 `packgo\bin\`；找不到编译产物时会直接报错。产物为 `dist\packgo-<版本>-py3-none-win_amd64.whl`，`setup.cfg` 固定了 `win_amd64` 平台标签。

## 项目结构

```text
PackGo\
├─ bootstrap\packgo_entry.py  启动逻辑，编译时嵌入 PackGo.exe
├─ core\                      内容目录示例：main.py、app\hello.py
├─ packer\
│  ├─ packgo_pack.py          打包核心，编译时嵌入 packgo_pack.exe
│  ├─ packgo_pack.cpp         打包器 C++ 外壳
│  ├─ packgo_icon.cpp/.h      图标资源写入与图片转换
│  ├─ embed_pack.cmake        把 packgo_pack.py 转成 C++ 头文件
│  └─ embed_chunks.cmake      分块生成字符串常量
├─ src\packgo\                Python 包和 CLI
│  ├─ cli.py                  转发参数给 packgo_pack.exe
│  ├─ __init__.py             版本号
│  └─ __main__.py             python -m packgo
├─ third_party\stb_image.h    PNG/JPEG/BMP 等图片解码
├─ tools\
│  ├─ embed_bootstrap.py      嵌入 bootstrap 源码
│  └─ import_scripts.py       把 pip 环境的 Scripts 入口复制进 core\Scripts
├─ CMakeLists.txt
├─ build.bat
├─ pyproject.toml
├─ setup.cfg
├─ setup.py                   wheel 构建钩子：把编译产物复制进包内
├─ MANIFEST.in
├─ LICENSE
└─ README.md
```

## 许可

MIT License，详见 [LICENSE](LICENSE)。