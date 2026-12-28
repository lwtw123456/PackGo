from qt_widget import run


def load():
    from PyQt6 import QtCore, QtWidgets
    return QtCore, QtWidgets


if __name__ == '__main__':
    raise SystemExit(run('PyQt6', load))
