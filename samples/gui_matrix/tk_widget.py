import os

from qt_widget import options, passed


def main():
    args = options()
    try:
        import tkinter as tk
    except ModuleNotFoundError as exc:
        if exc.name not in ('tkinter', '_tkinter') or os.environ.get('PACKGO_DATA'):
            raise
        print('SKIP tkinter: %s' % exc)
        return 77
    root = tk.Tk()
    try:
        if args.headless:
            root.withdraw()
        label = tk.Label(root, text='PackGo: tkinter')
        label.pack()

        def tick():
            label.configure(text='ready')
            root.quit()

        root.after(0 if args.headless else 750, tick)
        root.mainloop()
        if label.cget('text') != 'ready':
            raise RuntimeError('Tk timer callback did not complete')
        print('PASS tkinter: Tk', tk.TkVersion)
    finally:
        root.destroy()
    return passed(args, 'tkinter')


if __name__ == '__main__':
    raise SystemExit(main())
