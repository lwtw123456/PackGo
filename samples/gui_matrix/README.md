# GUI 冒烟测试

在仓库根目录执行（PowerShell）：

```powershell
python samples/gui_matrix/gui_probe.py --headless
python samples/gui_matrix/gui_probe.py
```

探测脚本用当前解释器依次启动五个独立进程，避免混用不同 Qt 版本。每个进程限时 30 秒。默认显示约 750 毫秒的窗口，定时器更新标签并退出，确认事件循环有响应。`--headless` 对 Qt 使用 `offscreen` 插件，对 Tk 隐藏窗口（仍需可用的图形会话）。

| 依赖 | 独立入口（相对本目录） | 对应裁剪选项 |
| --- | --- | --- |
| PySide6 | `gui_pyside6.py` | `--pyside6-minimal` |
| PyQt6 | `gui_pyqt6.py` | `--pyqt6-minimal` |
| PySide2 | `gui_pyside2.py` | `--pyside2-minimal` |
| PyQt5 | `gui_pyqt5.py` | `--pyqt5-minimal` |
| tkinter | `tk_widget.py` | 无 |

只检测当前环境，不自动安装依赖。源码入口缺包时打印 `SKIP` 并返回 77。探测脚本允许跳过；有超时或执行错误才返回 1，所以退出码 0 不代表五项均通过。已安装但 DLL、依赖或插件损坏时应检查错误输出。PackGo 启动器设置 `PACKGO_DATA` 后，缺包也视为失败。

## 打包验证

只打包单项入口，不要打包探测脚本。每个入口静态导入一种绑定，供 PackGo 分析。例：当前解释器为已安装 PyQt5 的完整 Windows x64 Python。

```powershell
$py = python -c 'import sys; print(sys.executable)'
$report = Join-Path $env:TEMP (New-Guid).ToString()
packgo samples/gui_matrix/gui_pyqt5.py --python $py --out build/gui-qt5 --name QtProbe --pyqt5-minimal
$p = Start-Process .\build\gui-qt5\QtProbe.exe -ArgumentList "--report `"$report`"" -Wait -PassThru
$p.ExitCode
Get-Content $report
```

独立入口均可传 `--report 绝对路径`。应使用全新路径，同时检查退出码为 0 且生成了 `{"PyQt5": "pass"}`（键为表中依赖名）。只在成功时写报告。裁剪可能不包含 `offscreen`，验证 Windows 平台插件时请不要传 `--headless`。去掉裁剪选项并换一个输出目录即可比较完整打包结果。
