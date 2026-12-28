from qt_widget import run


def load():
    from PySide2 import QtCore, QtWidgets
    return QtCore, QtWidgets


if __name__ == '__main__':
    raise SystemExit(run('PySide2', load))
