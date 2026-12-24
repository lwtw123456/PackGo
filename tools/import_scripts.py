# import_scripts.py - 把 pip 环境的 Scripts 入口文件复制进 PackGo 的 core/Scripts。

import argparse
import configparser
import shutil
import sys
from pathlib import Path


def collect_entry_points(site_dir):
    entries = []
    for meta in sorted(site_dir.glob("*.dist-info/entry_points.txt")):
        package = meta.parent.name.split("-")[0]
        parser = configparser.ConfigParser(delimiters=("=",))
        parser.optionxform = str
        try:
            parser.read(meta, encoding="utf-8")
        except Exception as exc:
            print("跳过 %s：%s" % (meta, exc))
            continue
        for section in ("console_scripts", "gui_scripts"):
            if not parser.has_section(section):
                continue
            for name in parser[section]:
                entries.append((name.strip(), package))
    return entries


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--src", required=True,
                        help="pip 生成的 Scripts 目录（安装机上的）")
    parser.add_argument("--app", default=None,
                        help="内容目录，默认是本仓库的 core")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印会拷什么，不写文件")
    args = parser.parse_args(argv)

    src = Path(args.src).expanduser()
    app = Path(args.app).expanduser() if args.app else Path(__file__).resolve().parent.parent / "core"
    if not src.is_dir():
        print("找不到源目录：%s" % src)
        return 2
    if not app.is_dir():
        print("找不到内容目录：%s" % app)
        return 2

    site = app / "site-packages"
    if not site.is_dir():
        print("内容目录里没有 site-packages：%s" % site)
        return 2

    target = app / "Scripts"
    entries = collect_entry_points(site)
    if not entries:
        print("没有在 %s 里找到 entry_points.txt" % site)
        return 1

    copied, missing, skipped = 0, [], 0
    names = sorted(set(name for name, _ in entries))
    for name in names:
        found = []
        for suffix in (".exe", ".py"):
            candidate = src / (name + suffix)
            if candidate.is_file():
                found.append(candidate)
        if not found:
            missing.append(name)
            continue
        for candidate in found:
            destination = target / candidate.name
            if destination.exists():
                skipped += 1
                print("已存在，跳过：%s" % destination.name)
                continue
            print(("将拷贝：%s" if args.dry_run else "拷贝：%s") % destination.name)
            if not args.dry_run:
                target.mkdir(parents=True, exist_ok=True)
                shutil.copy2(candidate, destination)
            copied += 1

    print("\n入口 %d 个：拷贝 %d，已存在 %d，源目录缺文件 %d"
          % (len(names), copied, skipped, len(missing)))
    if missing:
        print("源目录里没有对应文件：%s" % ", ".join(missing))
    if not args.dry_run and copied:
        print("下一步：启动一次 PackGo.exe，路径会在启动时被校正")
    return 0


if __name__ == "__main__":
    sys.exit(main())
