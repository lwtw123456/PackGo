# PackGo

[![PackGo application matrix](https://github.com/lwtw123456/PackGo/actions/workflows/matrix.yml/badge.svg)](https://github.com/lwtw123456/PackGo/actions/workflows/matrix.yml)

面向 Windows x64 的 Python 桌面程序打包器：从完整的 Python 安装中复制解释器、标准库与第三方依赖，生成一个带启动器的独立目录；目标机器无需安装 Python，运行生成的 exe 即可启动 `core\main.py`。

## 裁剪后的体积与打包速度

**Ghost-Downloader-3 仅开启 `--pyside6-minimal`：142.0 MiB，4.52 秒。** 叠加运行时 DLL 裁剪可进一步减少体积，但需要更多时间分析依赖。下表列出本轮通过检查的最小配置，耗时为本轮正式测量值。

| 项目 | 裁剪参数 | 裁剪后 | 体积减幅 | 耗时 | 完整包 / 耗时 |
|---|---|---:|---:|---:|---:|
| [Ghost-Downloader-3 4.7.3](https://github.com/XiaoYouChR/Ghost-Downloader-3/tree/ac5047e553b9839f15816072f0ba463286b96642)（Qt 下载器） | `--pyside6-minimal --runtime-dlls=unicodedata` | **135.8 MiB** | 81.1% | 6.26 秒 | 719.5 MiB / 7.77 秒 |
| [Umi-OCR 2.1.5](https://github.com/hiroi-sora/Umi-OCR/tree/83173efc4f4453b41223ea96d63d44534bf0505c/UmiOCR-data) | `--pyside2-minimal --runtime-dlls` | **141.0 MiB** | 66.3% | 5.85 秒 | 418.5 MiB / 5.47 秒 |
| [LabelImg 1.8.6](https://pypi.org/project/labelImg/1.8.6/)（Qt 图像标注） | `--pyqt5-minimal --runtime-dlls` | **48.6 MiB** | 71.9% | 2.43 秒 | 172.9 MiB / 4.65 秒 |
| [img2pdf 0.6.1](https://pypi.org/project/img2pdf/0.6.1/)（图片转 PDF） | `--runtime-dlls=-tkinter`（仅 CLI） | **40.5 MiB** | 23.2% | 2.38 秒 | 52.7 MiB / 1.95 秒 |
| [HTTPie 3.2.4](https://pypi.org/project/httpie/3.2.4/)（HTTP 命令行客户端） | `--runtime-dlls` | **31.5 MiB** | 15.8% | 4.64 秒 | 37.4 MiB / 3.41 秒 |

优先速度时，Ghost-Downloader-3 只开 `--pyside6-minimal` 是 142.0 MiB、4.52 秒；Umi-OCR 只开 `--pyside2-minimal` 是 151.9 MiB、3.99 秒；LabelImg 只开 `--pyqt5-minimal` 是 60.8 MiB、2.04 秒。

2026-12-30，Windows 11、Ryzen 5 5600、16 GB 内存、NVMe SSD，CPython 3.10.22 / 3.13.16 x64，PackGo 1.4.0 Release x64。每组预热 1 次后正式测量 1 次。

[全部配置和复现步骤](docs/BENCHMARK.md) · [逐轮原始数据](docs/benchmark-optimized.csv) · [测速脚本](tools/benchmark_packaging.py)

## 与 PyInstaller / Nuitka 对比

2026-12-30 清缓存后以 Ghost-Downloader-3 v4.7.3 单次打包对比，全部结果均通过 `Ghost Downloader` 主窗口验证，Nuitka 的 13 个 FeaturePack 均加载成功。

| 打包器 | 配置 | 体积 | 打包耗时 | 文件数 |
|---|---|---:|---:|---:|
| PackGo 1.4.0 | `--runtime-dlls=unicodedata --pyside6-minimal` | **135.8 MiB** | 6.05 秒 | 1664 |
| PackGo 1.4.0 | `--pyside6-minimal` | 142.0 MiB | 4.53 秒 | 1687 |
| PyInstaller 6.22.3 | `--onedir --windowed --contents-directory .` | 633.1 MiB | 119.79 秒 | 3280 |
| Nuitka 4.4.4 | `scripts/deploy.py`（`--standalone --plugin-enable=pyside6`） | 151.4 MiB | 1676.83 秒 | 213 |

PackGo `trim` 相比 PyInstaller 打包快 19.8 倍、体积小 78.6%，相比 Nuitka 打包快 277.0 倍、体积小 10.3%；仅 `--pyside6-minimal` 相比 PyInstaller 打包快 26.5 倍、体积小 77.6%，相比 Nuitka 打包快 370.5 倍、体积小 6.2%。原始数据见 [竞品对比 CSV](docs/benchmark-competitors.csv)。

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
| `--python PATH` | 运行时与依赖来源的 Python 解释器、安装目录或虚拟环境目录（venv/uv；可直接传 `.venv` 或 `.venv\Scripts\python.exe`）。默认依次用 `PACKGO_PYTHON`、PATH 上的 `python`、`.py` 文件关联的解释器。虚拟环境只需提供第三方依赖，解释器运行时与标准库自动取自其基础 Python 安装 |
| `--out DIR` | 输出目录，默认是脚本同目录下的 `<脚本名>\` |
| `--name NAME` | 项目名和 exe 名，默认脚本文件名 |
| `--icon PATH` | exe 图标；支持 `.ico` 及 PNG/JPEG/BMP/TGA/GIF，不传则不带图标 |
| `--require-admin` | 未以管理员运行时经 UAC 提权重启，并传递原参数 |
| `--single-instance` | 同一可执行文件只允许运行一个实例，重复启动时新进程立即退出 |
| `--anti-vm` | 启动时调用 `IsVirtualMachineDetected()` 检测虚拟机（CPUID 厂商标识，Hyper-V 视为正常环境），命中后弹窗提示并退出 |
| `--force` | 覆盖已存在的输出目录 |
| `--onefile` | 把 `core` 压缩归档到 exe 末尾，只输出单个 `<name>.exe`；启动时解压到 `%TEMP%\PackGo-*`，退出后自动清理，支持 `--single-instance` 与 `multiprocessing` spawn |
| `--encrypt` | 把打包的 Python 代码压缩并 AES-256 加密为 `core\.packgo\code.pak`，运行时由启动器派生密钥并在内存中加载；支持 onedir 与 `--onefile` |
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

加 `--encrypt` 时，业务代码的 Python 模块被写入 `core\.packgo\code.pak`（整体压缩后做 AES-256-GCM 加密，密钥为编译期保护提示文本的 SHA-256）。运行时由 C++ 启动器通过 Windows CNG 派生密钥、完成 AES-256-GCM 解密与解压，再通过进程内内存缓冲区交给 Python bootstrap；bootstrap 读取后立即通知启动器清零释放缓冲区，并将各模块直接编译为 code object，只保留 code object 不再持有明文源码，明文不落盘，bootstrap 中不包含加解密实现；`site-packages\`、`.runtime\`、`Scripts\` 与 `--assets` 中显式指定的文件/目录保持明文，不写入 `code.pak`；即使这些路径同时被静态 import 分析收集，也会直接从代码包中排除，由 `--assets` 按原样复制到 `core`。启动器每 2 秒调用 `IsDebuggerDetected()` 检查调试器，检测到调试器时向 stderr、stdout 和 OutputDebugString 输出保护提示并停止检查。`--runtime-dlls` 与 `--encrypt` 同用时自动保留 `ctypes`。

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
