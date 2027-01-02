# gui.py - PackGo 图形界面：填写打包信息并调用 packgo_pack.exe。

from __future__ import annotations

import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
from tkinter import filedialog, font as tkfont, messagebox
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from . import __version__

BG = "#f3f5f9"
CARD = "#ffffff"
BORDER = "#d9dee8"
TEXT = "#1f2937"
MUTED = "#6b7280"
ACCENT = "#2563eb"
ACCENT_ACTIVE = "#1d4ed8"
SUCCESS = "#15803d"
ERROR = "#dc2626"
WARNING = "#b45309"
LOG_BG = "#111827"
LOG_FG = "#e5e7eb"

OPTIONS = (
    ("onefile", "--onefile", "单文件打包"),
    ("encrypt", "--encrypt", "加密代码"),
    ("force", "--force", "覆盖已有输出"),
    ("require_admin", "--require-admin", "管理员权限"),
    ("single_instance", "--single-instance", "仅允许单实例"),
    ("anti_vm", "--anti-vm", "反虚拟机检测"),
    ("runtime_dlls", "--runtime-dlls", "精简运行库"),
    ("strip", "--strip", "裁剪体积"),
    ("scripts", "--scripts", "复制 Scripts 入口"),
)


def build_command(packer, options):
    command = [
        str(packer),
        str(options["script"]),
        "--out", str(options["out"]),
        "--name", str(options["name"]),
    ]
    if options.get("python"):
        command.extend(["--python", str(options["python"])])
    if options.get("icon"):
        command.extend(["--icon", str(options["icon"])])
    if options.get("version_info"):
        command.extend(["--version-info", str(options["version_info"])])
    for module in options.get("include_modules") or ():
        command.extend(["--include-module", str(module)])
    for key, flag, _label in OPTIONS:
        if options.get(key):
            command.append(flag)
    return command


def decode_output(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return data.decode("mbcs", "replace")
        except LookupError:
            return data.decode("utf-8", "replace")


class PackGoApp(tk.Tk):
    def __init__(self, packer):
        super().__init__()
        self.packer = Path(packer)
        self._process = None
        self._queue = queue.Queue()
        self._cancel_requested = False
        self._closing = False
        self._after_id = None
        self._last_output = None

        self.title("PackGo 打包工具")
        self.configure(bg=BG)
        self.minsize(840, 680)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._init_style()
        self._init_vars()
        self._build_ui()
        self._center_window()
        self.bind("<Control-Return>", lambda _event: self._start())
        self._after_id = self.after(60, self._poll_queue)

    def _init_style(self):
        families = set(tkfont.families(self))
        self._font = "Microsoft YaHei UI"
        if self._font not in families:
            self._font = "Segoe UI" if "Segoe UI" in families else "TkDefaultFont"
        self._mono = "Consolas" if "Consolas" in families else "Courier New"
        self._family = self._font

        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure(".", background=BG, foreground=TEXT,
                        font=(self._font, 10))
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background=CARD)
        style.configure("Card.TLabelframe", background=CARD, bordercolor=BORDER,
                        lightcolor=BORDER, darkcolor=BORDER, borderwidth=1,
                        relief="solid")
        style.configure("Card.TLabelframe.Label", background=CARD, foreground=TEXT,
                        font=(self._font, 10, "bold"))
        style.configure("Card.TLabel", background=CARD, foreground=TEXT)
        style.configure("Muted.TLabel", background=CARD, foreground=MUTED,
                        font=(self._font, 9))
        style.configure("TEntry", padding=(6, 5), fieldbackground="#ffffff",
                        bordercolor=BORDER, lightcolor=BORDER,
                        darkcolor=BORDER)
        style.map("TEntry",
                  bordercolor=[("focus", ACCENT)],
                  lightcolor=[("focus", ACCENT)],
                  darkcolor=[("focus", ACCENT)])
        style.configure("TButton", padding=(12, 6), background="#ffffff",
                        foreground=TEXT, bordercolor=BORDER,
                        lightcolor=BORDER, darkcolor=BORDER)
        style.map("TButton",
                  background=[("active", "#eef2f7"), ("disabled", "#f3f4f6")],
                  foreground=[("disabled", MUTED)])
        style.configure("Accent.TButton", background=ACCENT,
                        foreground="#ffffff", bordercolor=ACCENT,
                        lightcolor=ACCENT, darkcolor=ACCENT,
                        font=(self._font, 10, "bold"), padding=(20, 8))
        style.map("Accent.TButton",
                  background=[("active", ACCENT_ACTIVE), ("disabled", "#9db8ef")],
                  bordercolor=[("active", ACCENT_ACTIVE), ("disabled", "#9db8ef")],
                  lightcolor=[("active", ACCENT_ACTIVE), ("disabled", "#9db8ef")],
                  darkcolor=[("active", ACCENT_ACTIVE), ("disabled", "#9db8ef")],
                  foreground=[("disabled", "#ffffff")])
        style.configure("Card.TCheckbutton", background=CARD, foreground=TEXT)
        style.map("Card.TCheckbutton",
                  background=[("active", CARD)],
                  foreground=[("disabled", MUTED)])

    def _init_vars(self):
        self.script_var = tk.StringVar()
        self.output_var = tk.StringVar()
        self.name_var = tk.StringVar()
        self.include_var = tk.StringVar()
        self.python_var = tk.StringVar(value=sys.executable)
        self.icon_var = tk.StringVar()
        self.version_var = tk.StringVar()
        self.option_vars = {
            key: tk.BooleanVar(value=False) for key, _flag, _label in OPTIONS
        }
        self.status_var = tk.StringVar(value="就绪")

    def _build_ui(self):
        container = ttk.Frame(self, style="TFrame", padding=(18, 14, 18, 14))
        container.pack(fill="both", expand=True)
        container.columnconfigure(0, weight=1)
        container.rowconfigure(4, weight=1)

        header = tk.Frame(container, bg=BG)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        tk.Label(header, text="PackGo", font=(self._family, 20, "bold"),
                 bg=BG, fg=TEXT).pack(side="left")
        tk.Label(header, text="Python 桌面应用打包工具", font=(self._family, 10),
                 bg=BG, fg=MUTED).pack(side="left", padx=(10, 0), pady=(8, 0))
        tk.Label(header, text="v" + __version__, font=(self._family, 10),
                 bg=BG, fg=MUTED).pack(side="right", pady=(8, 0))

        project = ttk.LabelFrame(container, text="项目", style="Card.TLabelframe",
                                 padding=(14, 10, 14, 12))
        project.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        project.columnconfigure(1, weight=1)
        self.script_entry = self._add_path_row(
            project, 0, "入口脚本", self.script_var, self._browse_script)
        self._add_path_row(project, 1, "输出目录", self.output_var,
                           self._browse_output)
        ttk.Label(project, text="应用名称", style="Card.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=5)
        ttk.Entry(project, textvariable=self.name_var).grid(
            row=2, column=1, columnspan=2, sticky="ew", pady=5)
        ttk.Label(project, text="补充模块", style="Card.TLabel").grid(
            row=3, column=0, sticky="w", padx=(0, 10), pady=5)
        ttk.Entry(project, textvariable=self.include_var).grid(
            row=3, column=1, columnspan=2, sticky="ew", pady=5)
        ttk.Label(
            project, text="可选，填写 import 名，多个用逗号分隔（如 pkg.sub）",
            style="Muted.TLabel").grid(
                row=4, column=1, columnspan=2, sticky="w")

        middle = ttk.Frame(container, style="TFrame")
        middle.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        middle.columnconfigure(0, weight=1, uniform="middle")
        middle.columnconfigure(1, weight=1, uniform="middle")

        environment = ttk.LabelFrame(
            middle, text="Python 环境", style="Card.TLabelframe",
            padding=(14, 10, 14, 12))
        environment.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        environment.columnconfigure(1, weight=1)
        self._add_path_row(environment, 0, "解释器", self.python_var,
                           self._browse_python)
        ttk.Label(
            environment,
            text="默认使用当前 Python，也可填写 python.exe 或虚拟环境目录",
            style="Muted.TLabel", wraplength=360, justify="left").grid(
                row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))

        appearance = ttk.LabelFrame(
            middle, text="外观与版本", style="Card.TLabelframe",
            padding=(14, 10, 14, 12))
        appearance.grid(row=0, column=1, sticky="nsew", padx=(5, 0))
        appearance.columnconfigure(1, weight=1)
        self._add_path_row(appearance, 0, "图标", self.icon_var,
                           self._browse_icon)
        self._add_path_row(appearance, 1, "版本信息", self.version_var,
                           self._browse_version)
        ttk.Label(
            appearance, text="均可留空；版本信息为 JSON 文件",
            style="Muted.TLabel").grid(
                row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))

        options = ttk.LabelFrame(container, text="打包选项",
                                 style="Card.TLabelframe",
                                 padding=(14, 10, 14, 12))
        options.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        for column in range(3):
            options.columnconfigure(column, weight=1, uniform="option")
        for index, (key, _flag, label) in enumerate(OPTIONS):
            ttk.Checkbutton(options, text=label, variable=self.option_vars[key],
                            style="Card.TCheckbutton").grid(
                                row=index // 3, column=index % 3,
                                sticky="w", padx=(0, 12), pady=4)

        log_frame = ttk.LabelFrame(container, text="打包日志",
                                   style="Card.TLabelframe",
                                   padding=(12, 6, 12, 10))
        log_frame.grid(row=4, column=0, sticky="nsew")
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(1, weight=1)
        log_tools = ttk.Frame(log_frame, style="Card.TFrame")
        log_tools.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        self.open_button = ttk.Button(log_tools, text="打开输出目录",
                                      command=self._open_output, state="disabled")
        self.open_button.pack(side="right")
        ttk.Button(log_tools, text="清空日志", command=self._clear_log).pack(
            side="right", padx=(0, 8))
        self.log_text = ScrolledText(
            log_frame, height=12, wrap="word", state="disabled",
            bg=LOG_BG, fg=LOG_FG, insertbackground="#ffffff",
            relief="flat", borderwidth=0, highlightthickness=1,
            highlightbackground="#1f2937", font=(self._mono, 9),
            padx=10, pady=8)
        self.log_text.grid(row=1, column=0, sticky="nsew")

        actions = ttk.Frame(container, style="TFrame")
        actions.grid(row=5, column=0, sticky="ew", pady=(10, 0))
        self._status_label = tk.Label(
            actions, textvariable=self.status_var, bg=BG, fg=MUTED,
            font=(self._family, 10))
        self._status_label.pack(side="left")
        self.stop_button = ttk.Button(actions, text="停止", command=self._stop,
                                      state="disabled")
        self.stop_button.pack(side="right", padx=(8, 0))
        self.start_button = ttk.Button(
            actions, text="开始打包", style="Accent.TButton",
            command=self._start)
        self.start_button.pack(side="right")
        self.script_entry.focus_set()

    def _add_path_row(self, parent, row, label, variable, browse):
        ttk.Label(parent, text=label, style="Card.TLabel").grid(
            row=row, column=0, sticky="w", padx=(0, 10), pady=5)
        entry = ttk.Entry(parent, textvariable=variable)
        entry.grid(row=row, column=1, sticky="ew", pady=5)
        ttk.Button(parent, text="浏览...", command=browse).grid(
            row=row, column=2, sticky="e", padx=(8, 0), pady=5)
        return entry

    def _center_window(self):
        self.update_idletasks()
        screen_width = self.winfo_screenwidth()
        screen_height = self.winfo_screenheight()
        width = min(960, max(840, screen_width - 80))
        height = min(900, max(720, screen_height - 100))
        x = max(0, (screen_width - width) // 2)
        y = max(0, (screen_height - height) // 3)
        self.geometry("%dx%d+%d+%d" % (width, height, x, y))

    def _browse_script(self):
        path = filedialog.askopenfilename(
            parent=self, title="选择入口脚本",
            filetypes=[("Python 脚本", "*.py"), ("所有文件", "*.*")])
        if not path:
            return
        self.script_var.set(path)
        stem = Path(path).stem
        self.name_var.set(stem)
        self.output_var.set(str(Path(path).parent / stem))

    def _browse_output(self):
        current = self.output_var.get().strip()
        if current:
            initial = str(Path(current).expanduser().parent)
        else:
            script = self.script_var.get().strip()
            initial = str(Path(script).expanduser().parent) if script else None
        path = filedialog.askdirectory(
            parent=self, title="选择输出目录", initialdir=initial,
            mustexist=False)
        if path:
            self.output_var.set(path)

    def _browse_python(self):
        current = self.python_var.get().strip()
        initial = None
        if current:
            candidate = Path(current).expanduser()
            initial = str(candidate if candidate.is_dir() else candidate.parent)
        path = filedialog.askopenfilename(
            parent=self, title="选择 Python 解释器", initialdir=initial,
            filetypes=[("Python", "python*.exe"), ("可执行文件", "*.exe"),
                       ("所有文件", "*.*")])
        if path:
            self.python_var.set(path)

    def _browse_icon(self):
        path = filedialog.askopenfilename(
            parent=self, title="选择图标",
            filetypes=[("图标与图片", "*.ico *.png *.jpg *.jpeg *.bmp *.tga *.gif"),
                       ("所有文件", "*.*")])
        if path:
            self.icon_var.set(path)

    def _browse_version(self):
        path = filedialog.askopenfilename(
            parent=self, title="选择版本信息 JSON",
            filetypes=[("JSON 文件", "*.json"), ("所有文件", "*.*")])
        if path:
            self.version_var.set(path)

    def _collect_options(self):
        script_text = self.script_var.get().strip()
        if not script_text:
            raise ValueError("请选择入口脚本。")
        script = Path(script_text).expanduser()
        if not script.is_file():
            raise ValueError("入口脚本不存在：\n%s" % script)
        script = script.resolve()
        name = self.name_var.get().strip() or script.stem
        if any(char in name for char in '<>:"/\\|?*') or name in (".", ".."):
            raise ValueError("应用名称包含非法字符。")
        output_text = self.output_var.get().strip()
        output = (Path(output_text).expanduser() if output_text
                  else script.parent / name).resolve()
        if output.exists() and not output.is_dir():
            raise ValueError("输出路径已存在且不是目录：\n%s" % output)
        python_text = self.python_var.get().strip()
        python_path = ""
        if python_text:
            candidate = Path(python_text).expanduser()
            if not candidate.exists():
                raise ValueError("Python 解释器或目录不存在：\n%s" % candidate)
            python_path = str(candidate.resolve())
        icon_text = self.icon_var.get().strip()
        icon_path = ""
        if icon_text:
            candidate = Path(icon_text).expanduser()
            if not candidate.is_file():
                raise ValueError("图标文件不存在：\n%s" % candidate)
            icon_path = str(candidate.resolve())
        version_text = self.version_var.get().strip()
        version_path = ""
        if version_text:
            candidate = Path(version_text).expanduser()
            if not candidate.is_file():
                raise ValueError("版本信息文件不存在：\n%s" % candidate)
            version_path = str(candidate.resolve())
        include_modules = []
        for module_name in self.include_var.get().replace(",", " ").split():
            if not all(part.isidentifier() for part in module_name.split(".")):
                raise ValueError("补充模块名无效：%s" % module_name)
            if module_name not in include_modules:
                include_modules.append(module_name)
        force = bool(self.option_vars["force"].get())
        if output.exists() and not force:
            if not messagebox.askyesno(
                    "输出目录已存在",
                    "输出目录已存在：\n%s\n\n是否覆盖？" % output, parent=self):
                return None
            force = True
        options = {
            "script": str(script),
            "out": str(output),
            "name": name,
            "python": python_path,
            "icon": icon_path,
            "version_info": version_path,
            "include_modules": include_modules,
            "force": force,
        }
        for key, _flag, _label in OPTIONS:
            options[key] = bool(self.option_vars[key].get())
        options["force"] = force
        return options

    def _start(self):
        if self._process is not None:
            return
        try:
            options = self._collect_options()
        except (ValueError, OSError) as exc:
            messagebox.showwarning("无法开始", str(exc), parent=self)
            return
        if options is None:
            return
        command = build_command(self.packer, options)
        self._last_output = options["out"]
        self._clear_log()
        self._append_log("$ " + subprocess.list2cmdline(command) + "\n\n")
        self._set_status("正在打包...", ACCENT)
        self._set_running(True)
        self._cancel_requested = False
        try:
            self._process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            self._process = None
            self._set_running(False)
            self._set_status("启动失败", ERROR)
            self._append_log("[错误] 无法启动打包器：%s\n" % exc)
            messagebox.showerror("PackGo", "无法启动打包器：\n%s" % exc,
                                 parent=self)
            return
        threading.Thread(target=self._read_process,
                         args=(self._process,), daemon=True).start()

    def _read_process(self, process):
        stream = process.stdout
        try:
            for line in iter(stream.readline, b""):
                self._queue.put(("log", decode_output(line)))
        finally:
            try:
                stream.close()
            except OSError:
                pass
        self._queue.put(("done", process.wait()))

    def _poll_queue(self):
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                else:
                    self._finish(payload)
        except queue.Empty:
            pass
        if not self._closing:
            self._after_id = self.after(60, self._poll_queue)

    def _finish(self, code):
        self._process = None
        self._set_running(False)
        if self._cancel_requested:
            self._set_status("已停止", WARNING)
            self._append_log("\n[已停止] 打包进程已终止，输出目录可能不完整。\n")
            return
        if code == 0:
            self._set_status("打包完成", SUCCESS)
            self._append_log("\n[完成] 打包成功，输出目录：%s\n" % self._last_output)
            self.open_button.configure(state="normal")
            messagebox.showinfo(
                "PackGo", "打包完成。\n\n输出目录：\n%s" % self._last_output,
                parent=self)
        else:
            self._set_status("打包失败（退出码 %d）" % code, ERROR)
            self._append_log("\n[失败] 打包失败，退出码 %d\n" % code)
            messagebox.showerror(
                "PackGo", "打包失败，退出码 %d。\n请查看日志了解详情。" % code,
                parent=self)

    def _stop(self):
        if self._process is None or self._process.poll() is not None:
            return
        self._cancel_requested = True
        self._set_status("正在停止...", WARNING)
        self.stop_button.configure(state="disabled")
        self._terminate_process()

    def _terminate_process(self):
        process = self._process
        if process is None or process.poll() is not None:
            return
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.SubprocessError):
                try:
                    process.kill()
                except OSError:
                    pass
        else:
            process.terminate()

    def _set_running(self, running):
        self.start_button.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")
        if running:
            self.open_button.configure(state="disabled")

    def _set_status(self, text, color):
        self.status_var.set(text)
        self._status_label.configure(fg=color)

    def _append_log(self, text):
        if self._closing:
            return
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _open_output(self):
        if not self._last_output:
            return
        output = Path(self._last_output)
        if not output.is_dir():
            messagebox.showinfo("PackGo", "输出目录不存在：\n%s" % output,
                                parent=self)
            return
        if os.name == "nt":
            try:
                os.startfile(str(output))
            except OSError as exc:
                messagebox.showwarning(
                    "PackGo", "无法打开输出目录：\n%s\n\n%s" % (output, exc),
                    parent=self)
        else:
            messagebox.showinfo("PackGo", "输出目录：\n%s" % output,
                                parent=self)

    def _on_close(self):
        if self._process is not None and self._process.poll() is None:
            if not messagebox.askokcancel(
                    "退出", "打包仍在进行，确定要停止并退出吗？", parent=self):
                return
            self._cancel_requested = True
            self._terminate_process()
        self._closing = True
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except tk.TclError:
                pass
        self.destroy()


def main(packer=None):
    if packer is None:
        packer = Path(__file__).resolve().parent / "bin" / "packgo_pack.exe"
    try:
        app = PackGoApp(packer)
    except tk.TclError as exc:
        print("packgo: cannot start GUI: %s" % exc, file=sys.stderr)
        return 2
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
