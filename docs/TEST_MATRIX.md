# PackGo 应用矩阵（Windows x64）

在仓库根目录运行。`tools/run_matrix.py` 是源码单测；`tools/run_packaged_matrix.py` 才会用本地编译的打包器生成并运行 exe。解释器按当前 Python、Windows `py -0p` 和 PATH 发现，包括 Astral 注册的 CPython。缺解释器算失败。每次运行请指定不同的 `--out`，否则覆盖该目录的汇总报告。

```powershell
.\build.bat x64
python tools/run_matrix.py --out matrix-results/unit
python tools/run_packaged_matrix.py --apps core --out matrix-results/core
python tools/run_packaged_matrix.py --apps dashboard --out matrix-results/dashboard
# 检查普通重复启动和两种 spawn 命令行
python tools/run_packaged_matrix.py --apps single --out matrix-results/single
```

`core` 用同一份 [main.py](../samples/matrix_app/main.py) 分别测试默认打包和 `--strip --runtime-dlls`。每个包都要求下列场景实际返回正确结果：

- Tk 创建控件、执行定时回调并检查标签；创建失败不算通过。
- 两个线程在屏障处同步，锁保护线程 ID 集合；线程池核对返回值。asyncio 用线程池并发计算，验证任务取消，再通过进程池返回结果。
- `Process` 传播指定的非零退出码，`JoinableQueue` 与单向 `Pipe` 传递数据，`Manager` 代理、`Event`、`Value`、`Array` 与 `SharedMemory` 均跨进程验证。
- `Pool` 的 apply、map、starmap 及其异步版本，imap、imap_unordered；`ProcessPoolExecutor` 的 map、submit、异常回传和失败后的复用。
- 核对 worker PID、启动方式、exe 和工作目录。Windows 只支持 spawn，fork 和 forkserver 必须记录 skip。CI 另用 Linux **源码**验证三种方法，不把它算作 PackGo exe 通过。

可单跑源码定位问题，例如 `python samples/matrix_app/main.py --mode pool`。`single` 仅用于打包：同一 exe 普通二次启动必须被拦截，但 `spawn` 子进程必须经 Pipe 返回自己的 PID，不能只看退出码。默认及 CI 均检查此用例，包括普通启动、无效标记与句柄、标准和 frozen 两种 spawn 参数。

## Qt Widgets

安装工具需要 uv，仅向 `build/gui/PythonXY/site-packages` 安装 wheel，不修改系统环境。PySide6 使用 Essentials。PySide2 只在 3.8–3.10 安装。可给安装和运行命令都追加 `--version 3.10` 只选一个版本。

```powershell
python tools/install_matrix_gui.py
python tools/run_packaged_matrix.py --apps PyQt5 PyQt6 PySide6 --require-gui --out matrix-results/qt
python tools/run_packaged_matrix.py --version 3.8 3.9 3.10 --apps PySide2 --require-gui --out matrix-results/qt2
```

每个绑定使用[独立静态入口](../samples/gui_matrix/README.md)，打开原生窗口，定时修改文本并自动退出。默认分别传入无裁剪参数和相应的 `--*-minimal`，也可用 `--profiles minimal` 单跑。缺绑定默认 skip，`--require-gui` 将其记为失败；打包或运行失败始终记为失败。默认无参数运行包含 core、dashboard、single、四种 Qt 绑定和下列十个框架，必须先运行两个依赖安装工具。[dashboard](../samples/matrix_app/dashboard.py) 是组合业务样例：Tk 主线程显示发票金额，后台线程运行 asyncio，spawn 进程池计算各行金额，主线程定时取结果并验证界面合计为 12.74。

## 十框架矩阵

```powershell
python tools/install_frameworks.py
python tools/run_packaged_matrix.py --apps frameworks --out matrix-results/frameworks
# 单独复测，例如：
python tools/run_packaged_matrix.py --version 3.8 3.15 --apps scipy flet --out matrix-results/retest
```

依赖由 uv 按版本放在 `build/frameworks/PythonXY/site-packages`。`install.json` 与同目录的安装日志用于区分未安装、无兼容 wheel 和安装错误。缺兼容 wheel 记录 skip；未执行安装或安装出错算失败。3.15 当前缺 onnxruntime 的 cp315 wheel，不在代码中硬编码跳过。安装命令也支持 `--version` 与 `--apps` 指定子集。

| 样例 | 验证 | 配置 |
|---|---|---|
| nicegui | 输入框值变更触发标签更新，不启动浏览器 | full + minimal |
| flet | 勾选框注册的回调更新控件树，模拟客户端事件，不启动 Flutter 客户端 | full |
| pywin32 | Win32 自动复位事件、等待状态与句柄释放 | full + minimal |
| django、flask | 进程内测试客户端的路由、JSON 响应与 404/405 | full |
| fastapi | ASGI 请求成功与参数校验 422 | full |
| numpy | LAPACK 解线性方程并验证残差 | full |
| opencv | 绘图、PNG 往返和几何校验 | full + minimal |
| onnxruntime | 内嵌 ReLU 模型，CPU 推理与数组校验 | full + minimal |
| scipy | Cholesky 分解、求解与特殊函数 | full + minimal |

独立入口见 [samples/frameworks](../samples/frameworks)。只有提供专用裁剪开关的框架才有 minimal 配置。

## 判定与日志

可用 `python tools/summarize_matrix.py matrix-results/core matrix-results/frameworks matrix-results/retest --out matrix-results/summary.csv` 汇总已有目录。按传入顺序合并，相同 Python 小版本、应用和配置采用最后一次结果，原始日志不变。

每次打包使用新临时目录。运行时移除 Python、PackGo、Tcl 和 Qt 相关环境变量，PATH 只留 Windows 和 System32。打包限时 180 秒、exe 限时 90 秒，超时终止进程树。必须同时满足退出码为零、生成新的 JSON 且逐项匹配预期。`--out` 中的 `results.json` 记录版本、配置、耗时和结果，逐包 `.log` 记录打包命令和输出。`minimal` 还会检查日志中的裁剪计划标记，避免无提示回退为完整包。GitHub Actions 配置见 [matrix.yml](../.github/workflows/matrix.yml)。
