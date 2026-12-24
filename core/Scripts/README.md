# core/Scripts

存放 pip 生成的命令行入口（`*.exe` / `*.py`）和其他命令行工具。
打包时只有显式传入 `--scripts` 才会填充这个目录；默认不创建、不复制。

启动器会把该目录放在 `PATH` 最前面，业务代码可以直接调用：

```python
import subprocess
subprocess.run(["some-cli", "--version"], check=True)
```

pip 入口中写死的解释器路径会在主程序启动时自动改写为当前部署的 `.runtime\python.exe`。直接把入口文件复制进来即可；部署目录搬家后，先启动一次主程序完成修正。文件只读或被占用时会跳过，等待下次启动。

批量导入已有环境：

```bat
python tools\import_scripts.py --src "%APPDATA%\Python\Python315\Scripts" --app D:\MyApp
```
