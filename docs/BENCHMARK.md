# Windows x64 打包速度基准

测量的是本机 PackGo 生成独立目录的时间，不是应用启动时间、下载时间或功能执行速度。原始结果见 [优化后 CSV](benchmark-optimized.csv) 与 [优化前 CSV](benchmark-results.csv)，脚本见 [benchmark_packaging.py](../tools/benchmark_packaging.py)。

## 负载与验证

| 项目 | 输入 | 每次打包后单独验证 |
|---|---|---|
| [Umi-OCR](https://github.com/hiroi-sora/Umi-OCR/tree/83173efc4f4453b41223ea96d63d44534bf0505c/UmiOCR-data) | `UmiOCR-data/main.py`，附带 `qt_res,i18n,about.json,py_src` | 检查主 QML、日志模块和元数据存在，并确认该进程显示 `Umi-OCR v2.1.5` 主窗口 |
| [Ghost-Downloader-3](https://github.com/XiaoYouChR/Ghost-Downloader-3/tree/ac5047e553b9839f15816072f0ba463286b96642) v4.7.3 | `Ghost-Downloader-3.py`，附带 `app,features`，Python 3.13 | 检查资源、功能包和 `_sysio` 扩展存在，并确认该进程显示 `Ghost Downloader` 主窗口；Nuitka 额外确认全部 13 个 FeaturePack 加载成功 |
| [LabelImg 1.8.6](https://pypi.org/project/labelImg/1.8.6/) | `labelImg.labelImg:main` | 确认该进程显示标注主窗口 |
| [img2pdf 0.6.1](https://pypi.org/project/img2pdf/0.6.1/) | `img2pdf:main` | 用生成的 exe 将 100×100 PNG 转成 PDF，检查退出码和 PDF 文件头 |
| [HTTPie 3.2.4](https://pypi.org/project/httpie/3.2.4/) | `httpie.__main__:main` | 用 `--offline` 构建 GET 请求，检查退出码和请求行；在临时 `HTTPIE_CONFIG_DIR` 中设置 `disable_update_warnings: true`，避免后台更新检查 |

后三者中的 LabelImg、img2pdf、HTTPie 用薄入口调用发行包声明的入口函数。LabelImg 入口在所有配置中显式导入 `PyQt5.QtCore`、`QtGui` 和 `QtWidgets`，否则静态扫描看不到第三方包内部的 Qt 依赖，会回退为完整包。Umi-OCR 的动态路径会产生静态导入警告，因此显式复制整个 `py_src` 及资源目录。

Ghost-Downloader-3 的 `app` 目录是没有 `__init__.py` 的命名空间包，`features` 由 `manifest.toml` 动态加载，因此基准显式复制整个 `app`、`features` 目录；暂存入口脚本只在给 PackGo 打包时插入不可达的静态导入提示（`PySide6.QtXml`、`aioftp`、`libtorrent`、`qrcode`），Nuitka 使用未修改的入口，避免上游 `scripts/deploy.py` 误把这些提示当成主程序依赖而漏加 `--include-module`。Ghost 使用 Python 3.13，依赖快照见 [Ghost 依赖](benchmark-ghost-requirements.txt)。`qfluentwidgets` 懒加载的 `unicodedata` 不在静态图内，Ghost 的 `--runtime-dlls` 配置显式使用 `--runtime-dlls=unicodedata`。`--strip` 会移除 `aioftp` 的 `.dist-info`，使 Ghost 启动时 `ftp_pack` 报告缺少包元数据，虽然主窗口仍可显示并通过验证；因此 `trim` 的 Ghost 数据只反映主窗口可用性，不保证所有功能包完整可用。

三个 GUI 仅验证主窗口可见，间隔一秒再次确认后结束测试进程；没有执行识别、保存标注、下载等完整操作。请在独立的交互式 Windows 会话中运行，先关闭已有的 Umi-OCR、Ghost Downloader 和 LabelImg 实例。

HTTPie 3.2.4 的 `--offline` 不禁止自动检查更新。基准每次使用新配置目录，没有更新缓存，默认会再启动 `fetch_updates --daemon`。在单文件模式下，这会产生第二次解压，并因继承原工作目录而延后首次解压目录的清理。上述配置只用于测试，不改变打包应用或用户配置。旧版未禁用更新的命令耗时与新结果不可直接比较。

## 单文件回归

沿用下方的 x64 构建及依赖环境。在仓库根目录执行（基准进程使用已安装 Pillow、psutil 的 Python 3.10）：

```powershell
python tools/run_matrix.py --out matrix-results/onefile-unit
python tools/run_packaged_matrix.py --onefile
$env:PYTHONUSERBASE = (Resolve-Path build/bench/deps).Path
py -V:Astral/CPython3.10.22 tools/benchmark_packaging.py --onefile --runs 1
```

第一条运行已安装解释器的回归测试，含 16 实例同步启动、spawn 复用与文件占用。第二条在各版本上打包运行现有核心、GUI 和框架样例，检查输出仅有一个 EXE、运行报告和解压目录清理；缺失的 Qt 绑定默认跳过，`--require-gui` 可改为失败。第三步的解释器选择器按本机安装调整，基准默认输出至 `matrix-results/onefile-speed`，第 0 轮为预热。

单文件基准的 `seconds` 仍为打包耗时。`window_seconds` 从启动到首次观测到主窗口（约 150 ms 轮询），`cli_seconds` 从启动到命令退出，`cleanup_seconds` 为验证返回后额外等待临时目录消失的时间。`peak_tree_rss` 为约每 50 ms 采样的启动器及其子进程工作集之和的最大值（字节），共享页可能重复计数，短时峰值可能漏采。GUI 只结束测试应用子进程，保留启动器执行清理。跑性能对比时不要并行运行其他矩阵。

## 方法

- 2026-12-30，Windows 11 专业版 10.0.26300，AMD Ryzen 5 5600（6 核 12 线程），16 GB 内存，Colorful CN600 1TB PRO NVMe。源文件和输出均在 C 盘。非 Ghost 项目使用 CPython 3.10.22 x64，Ghost-Downloader-3 使用 CPython 3.13.16 x64，Visual Studio 2022 Release x64，PackGo 1.4.0 Release x64。矩阵测量未清空系统文件缓存；竞品对比在运行前清空了 `%LOCALAPPDATA%\pyinstaller` 与 `%LOCALAPPDATA%\Nuitka`。
- 本轮矩阵为 1 轮预热 + 1 轮正式测量（`--runs 1`），每次使用新的临时目录；各项目先跑 `trim` 再跑 `full`，随后测适用的 `qt`、`strip`、`runtime` 和 `cli-no-tk`。历史 2026-12-29 数据为 5 轮中位数、PackGo 1.2.1，不与本轮单轮数据混用。
- 用 `time.perf_counter()` 计量从创建 `packgo_pack.exe` 进程前到该进程退出后的墙钟时间，含解释器启动、依赖分析、文件复制与生成启动器。排除下载、环境准备、编译 PackGo、生成薄入口、统计体积、运行验证和清理。打包和验证任何一步失败都会停止该次基准，不剔除慢样本。
- 体积为应用首次启动前所有文件的字节数之和，1 MiB = 1,048,576 字节。表内耗时为本轮正式轮数据；减幅按原始字节数计算，不能据此推断冷缓存耗时或其他机器上的表现。

| `--profiles` | 打包器参数 |
|---|---|
| `full` | 默认完整包 |
| `trim` | `--strip --runtime-dlls`，Umi-OCR 另加 `--pyside2-minimal`，Ghost-Downloader-3 另加 `--pyside6-minimal --runtime-dlls=unicodedata`，LabelImg 另加 `--pyqt5-minimal` |
| `strip` | 仅 `--strip` |
| `runtime` | 仅 `--runtime-dlls` |
| `qt` | 仅对应 Qt 的 `--*-minimal`，跳过非 Qt 项目 |
| `cli-no-tk` | 仅对 img2pdf 的命令行入口使用 `--strip --runtime-dlls=-tkinter`，检查不含 Tk 扩展及 Tcl 资源 |

测速脚本检查 Qt 裁剪计划、运行时 DLL 闭包日志，以及 `--strip` 后是否仍有 `.dist-info` 文件。Umi-OCR 使用 Qt 5 动态加载的 ANGLE 渲染库；裁剪时保留这些 DLL，渲染警告弹窗不算主窗口。`--strip` 会移除发行元数据，不能从单项启动检查推断所有插件、版本查询等功能均正常。

## 对照结果

每格依次为 **MiB / 打包秒数 / 文件数**。单项裁剪指 GUI 只开 `qt`，命令行只开 `strip`。

| 项目 | 单项裁剪 | 组合裁剪 `trim` | 完整包 `full` |
|---|---:|---:|---:|
| Umi-OCR | 151.9 / 4.16 / 1556 | 132.1 / 5.82 / 1299 | 418.5 / 6.60 / 3301 |
| Ghost-Downloader-3 | 142.0 / 4.60 / 1687 | 133.2 / 5.60 / 1131 | 719.5 / 8.82 / 5265 |
| LabelImg | 60.8 / 2.04 / 275 | 48.6 / 2.37 / 224 | 172.9 / 4.65 / 2787 |
| img2pdf | 52.4 / 1.93 / 408 | 50.3 / 3.36 / 1648 | 52.7 / 1.95 / 459 |
| HTTPie | 36.7 / 3.05 / 1509 | 30.8 / 4.99 / 1486 | 37.4 / 3.41 / 1745 |

Ghost-Downloader-3 的组合裁剪 `trim` 为 139,630,739 字节 / 1131 文件，`full` 为 754,428,929 字节 / 5265 文件，仅 `--pyside6-minimal` 为 148,920,842 字节 / 1687 文件。其 `trim` 的 `--strip` 会使 `ftp_pack` 缺少 `aioftp` 元数据，详见上文说明。

img2pdf 的 `gui()` 函数内部导入 Tk。常规 `trim` 保留这个可选功能，因此包含 Tcl/Tk 资源。仅发布 CLI 时，额外的 `cli-no-tk` 测得 **40.2 MiB / 2.47 秒 / 374 文件**，不计入同参数加速对照。不要对实际需要 Tk 的项目使用此选项。

## 与 PyInstaller / Nuitka 对比

2026-12-30 清缓存后重跑，同一台机器与同一份 Ghost-Downloader-3 v4.7.3 源码和 Python 3.13.16 依赖，完整单次打包（无预热）对照。运行前已删除 `%LOCALAPPDATA%\pyinstaller` 与 `%LOCALAPPDATA%\Nuitka` 缓存。体积为首次启动前产物总字节数，所有结果均通过 `Ghost Downloader` 主窗口验证；Nuitka 的 13 个 FeaturePack 全部加载成功。原始数据见 [竞品对比 CSV](benchmark-competitors.csv)，脚本见 [benchmark_competitors.py](../tools/benchmark_competitors.py)。

| 打包器 | 配置 | 体积 | 打包耗时 | 文件数 |
|---|---|---:|---:|---:|
| PackGo 1.4.0 | `--strip --runtime-dlls=unicodedata --pyside6-minimal` | **133.2 MiB** | 5.46 秒 | 1131 |
| PackGo 1.4.0 | 仅 `--pyside6-minimal` | 142.0 MiB | 4.53 秒 | 1687 |
| PyInstaller 6.22.3 | `--onedir --windowed --contents-directory .` | 633.1 MiB | 119.79 秒 | 3280 |
| Nuitka 4.4.4 | `scripts/deploy.py`（`--standalone --plugin-enable=pyside6`） | 151.4 MiB | 1676.83 秒 | 213 |

PackGo `trim` 相比 PyInstaller 打包快 21.9 倍、体积小 79.0%，相比 Nuitka 打包快 307.2 倍、体积小 12.0%。仅 `--pyside6-minimal` 的包相比 PyInstaller 打包快 26.5 倍、体积小 77.6%，相比 Nuitka 打包快 370.5 倍、体积小 6.2%，但比 `trim` 大 6.7%。Nuitka 4.4.4 在清空缓存后需要约 28.0 分钟，脚本已将单次超时设为 7200 秒；重复测量时可用 `--packers` 只选单个打包器，或用 `--warmup` 增加预热轮。

## 复现（仓库根目录，PowerShell）

需要 Git、uv、CMake 和 MSVC。依赖清单是本次测量使用的独立环境快照，不代表每个项目都需要其中的全部包。个别包可能需要本地编译。

```powershell
.\build.bat x64
uv python install 3.10.22 3.13.16
$py = uv python find 3.10.22
$py313 = uv python find 3.13.16
$env:PYTHONUSERBASE = Join-Path $PWD 'build/bench/deps'
uv pip install --python $py --target "$env:PYTHONUSERBASE/Python310/site-packages" -r docs/benchmark-requirements.txt
git clone --no-checkout --filter=blob:none https://github.com/hiroi-sora/Umi-OCR.git build/bench/source
git -C build/bench/source checkout 83173efc4f4453b41223ea96d63d44534bf0505c -- UmiOCR-data
git clone --branch v4.7.3 --depth 1 https://github.com/XiaoYouChR/Ghost-Downloader-3.git build/bench/source/Ghost-Downloader-3
uv pip install --python $py313 --target "$env:PYTHONUSERBASE/Python313/site-packages" -r docs/benchmark-ghost-requirements.txt
uv pip install --python $py313 --target "$env:PYTHONUSERBASE/Python313/site-packages" psutil==7.2.2 pillow==12.3.0
& $py313 build/bench/source/Ghost-Downloader-3/scripts/build_sysio.py
& $py tools/benchmark_packaging.py --runs 1 --profiles trim full qt strip runtime cli-no-tk --out matrix-results/matrix-20261230
uv pip install --python $py313 --target build/bench/tools/pyinstaller "pyinstaller==6.22.3"
uv pip install --python $py313 --target build/bench/tools/nuitka "nuitka==4.4.4"
Remove-Item -Recurse -Force "$env:LOCALAPPDATA\pyinstaller", "$env:LOCALAPPDATA\Nuitka" -ErrorAction SilentlyContinue
& $py313 tools/benchmark_competitors.py --runs 1 --out matrix-results/competitors
```

对比脚本默认包含 `packgo-trim`、`packgo-qt`、`pyinstaller`、`nuitka`，其中 `packgo-qt` 仅传 `--pyside6-minimal`。脚本会为 Ghost-Downloader-3 查找 Python 3.13，也可用 `--ghost-python` 显式指定；`--ghost` 可指向已有源码目录。可传 `--projects Ghost-Downloader-3` 或 `--packers nuitka` 只跑所需部分。报告目录包含逐轮 `timings.csv` 和打包日志，重复执行请另选 `--out`。CSV 中 `round_zero_is_warmup` 为轮次编号。脚本只清理自己创建的临时输出。依赖与源码留在 `build/bench`，不写入系统 Python。