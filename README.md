# PackGo

[![PackGo application matrix](https://github.com/lwtw123456/PackGo/actions/workflows/matrix.yml/badge.svg)](https://github.com/lwtw123456/PackGo/actions/workflows/matrix.yml)

面向 Windows x64 的 Python 桌面程序打包器：从完整的 Python 安装中复制解释器、标准库与第三方依赖，生成一个带启动器的独立目录；目标机器无需安装 Python，运行生成的 exe 即可启动 `core\main.py`。

## 裁剪后的体积与打包速度

**Umi-OCR 仅开启 `--pyside2-minimal`：151.8 MiB，3.97 秒。** 叠加运行时裁剪与 `--strip` 可进一步减少体积，但需要更多时间分析依赖。下表列出本轮通过检查的最小配置，耗时为打包中位数。

| 项目 | 裁剪参数 | 裁剪后 | 体积减幅 | 耗时 | 完整包 / 耗时 |
|---|---|---:|---:|---:|---:|
| [Umi-OCR 2.1.5](https://github.com/hiroi-sora/Umi-OCR/tree/83173efc4f4453b41223ea96d63d44534bf0505c/UmiOCR-data) | `--pyside2-minimal --strip --runtime-dlls` | **132.0 MiB** | 68.4% | 5.47 秒 | 418.4 MiB / 5.62 秒 |
| [LabelImg 1.8.6](https://pypi.org/project/labelImg/1.8.6/)（Qt 图像标注） | `--pyqt5-minimal --strip --runtime-dlls` | **48.5 MiB** | 71.9% | 2.18 秒 | 172.8 MiB / 4.47 秒 |
| [img2pdf 0.6.1](https://pypi.org/project/img2pdf/0.6.1/)（图片转 PDF） | `--strip --runtime-dlls=-tkinter`（仅 CLI） | **40.1 MiB** | 23.8% | 2.38 秒 | 52.7 MiB / 1.92 秒 |
| [HTTPie 3.2.4](https://pypi.org/project/httpie/3.2.4/)（HTTP 命令行客户端） | `--strip --runtime-dlls` | **30.7 MiB** | 17.7% | 4.58 秒 | 37.3 MiB / 3.21 秒 |

优先速度时，LabelImg 只开 `--pyqt5-minimal` 是 60.8 MiB、1.95 秒；img2pdf 只开 `--strip` 是 52.4 MiB、1.83 秒。

2026-12-29，Windows 11、Ryzen 5 5600、16 GB 内存、NVMe SSD，CPython 3.10.22 x64，PackGo 1.2.1 Release x64。每组预热 1 次，再串行测 5 次，报告中位数。

[全部配置和复现步骤](docs/BENCHMARK.md) · [逐轮原始数据](docs/benchmark-optimized.csv) · [测速脚本](tools/benchmark_packaging.py)

## 与 PyInstaller / Nuitka 对比

| 打包器 | 配置 | 体积 | 打包耗时 | 文件数 |
|---|---|---:|---:|---:|
| PackGo 1.2.1 | `--strip --runtime-dlls --pyside2-minimal` | **132.0 MiB** | 5.39 秒 | 1299 |
| PackGo 1.2.1 | `--pyside2-minimal` | 151.8 MiB | **3.84 秒** | 1556 |
| PackGo 1.2.1 | 完整包 | 418.4 MiB | 5.44 秒 | 3301 |
| PyInstaller 6.22.3 | `--onedir --windowed` | 294.6 MiB | 85.70 秒 | 2517 |
| Nuitka 4.4.4 | `--standalone --enable-plugin=pyside2 --windows-console-mode=disable` | 336.5 MiB | 2235.82 秒 | 2279 |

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
| `--onefile` | 把 `core` 压缩归档到 exe 末尾，只输出单个 `<name>.exe`；启动时解压到 `%TEMP%\PackGo-*`，退出后自动清理，支持 `--single-instance` 与 `multiprocessing` spawn |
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
| `--runtime-dlls [MODULES]` | 按 import 图裁剪 `.runtime` 中的扩展模块；可追加逗号分隔的模块名（如 `ssl,sqlite3`）；使用 `--runtime-dlls=-tkinter` 显式排除第三方可选 Tk 依赖，入口直接导入 Tk 时拒绝排除 |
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

加 `--onefile` 时输出目录只有 `<name>.exe`：运行所需内容以压缩归档附在 exe 末尾，启动时解压到 `%TEMP%\PackGo-*` 后运行，应用退出后清理临时目录。单文件模式下 `sys._MEIPASS` 指向解压后的 `core`，`sys.frozen` 为 `True`。

`multiprocessing` 的 spawn 工作进程复用当前解压目录。通过 `sys.executable` 独立重启同一单文件应用时，新实例使用自己的解压目录，启动器会在解压前离开继承的旧实例目录，避免阻塞旧实例清理。Python 应用的工作目录仍是各自的 `core`。若启动其他长期运行的外部程序，请显式指定解压目录之外的 `cwd`，以免占用临时目录。

## 工作原理

- **启动器 `PackGo.exe`**：内嵌 `bootstrap/packgo_entry.py`。启动时检查部署目录、修正 `Scripts` 入口的解释器路径、补齐 `python*._pth`，按标记资源决定是否提权与检查单实例互斥体，加载 `core\.runtime\python3.dll`，以隔离模式通过 `Py_Main` 运行 `core\main.py`。单文件模式下先解压归档到临时目录并拉起应用子进程，子进程退出后清理临时目录。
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
├─ tools\                      嵌入 bootstrap、基准与矩阵测试脚本
├─ tests\                      unittest 单元测试
├─ samples\                    矩阵测试样例（frameworks / gui_matrix / matrix_app）
├─ docs\                       基准与测试矩阵文档及原始数据
├─ .github\workflows\          Windows 矩阵 CI
├─ third_party\stb_image.h     图片解码（public domain）
├─ CMakeLists.txt / build.bat / pyproject.toml / setup.py / MANIFEST.in
└─ LICENSE / README.md
```

## 回归测试

源码级单元测试：`python -m unittest discover -s tests -v`。

在 Windows x64 完成 `build.bat x64` 后，运行 `python tools/run_packaged_matrix.py --apps core`，实际打包并运行 Python 3.8–3.15 的完整包和裁剪包。`python tools/install_frameworks.py` 按版本安装十个框架的测试依赖，`python tools/run_packaged_matrix.py --apps frameworks` 运行对应的独立 exe。Qt 依赖、单实例与多进程回归、报告格式和 CI 见[测试矩阵](docs/TEST_MATRIX.md)。

## 许可

MIT License，详见 [LICENSE](LICENSE)。
