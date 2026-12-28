from qt_widget import run


def load():
    from PyQt5 import QtCore, QtWidgets
    return QtCore, QtWidgets


if __name__ == '__main__':
    raise SystemExit(run('PyQt5', load))
