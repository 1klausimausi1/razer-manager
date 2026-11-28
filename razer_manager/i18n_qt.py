# SPDX-License-Identifier: GPL-3.0-or-later
"""Qt-Bausteine, die ihre angezeigten Texte über i18n.tr() übersetzen.

Die Oberfläche importiert ihre Widgets von hier statt direkt aus PyQt6 – so wird jeder Text
übersetzt, ohne jede einzelne Stelle im Programm anzufassen.
"""
from PyQt6 import QtGui as _G
from PyQt6 import QtWidgets as _W

from .i18n import tr

# unverändert durchgereicht
QApplication = _W.QApplication
QButtonGroup = _W.QButtonGroup
QDialogButtonBox = _W.QDialogButtonBox
QGridLayout = _W.QGridLayout
QHBoxLayout = _W.QHBoxLayout
QVBoxLayout = _W.QVBoxLayout
QListWidget = _W.QListWidget
QSlider = _W.QSlider
QStackedWidget = _W.QStackedWidget
QWidget = _W.QWidget
QTableWidgetItem = _W.QTableWidgetItem
QHeaderView = _W.QHeaderView
QAbstractItemView = _W.QAbstractItemView
QScrollArea = _W.QScrollArea
QProgressBar = _W.QProgressBar

# Tooltips aller Widgets übersetzen
_orig_tooltip = _W.QWidget.setToolTip
_W.QWidget.setToolTip = lambda self, text: _orig_tooltip(self, tr(text))


def _t(args):
    """Ersten Text-Parameter übersetzen."""
    return tuple(tr(a) if i == 0 and isinstance(a, str) else a for i, a in enumerate(args))


class QLabel(_W.QLabel):
    def __init__(self, *a, **k):
        super().__init__(*_t(a), **k)

    def setText(self, text):
        super().setText(tr(text))


class QPushButton(_W.QPushButton):
    def __init__(self, *a, **k):
        super().__init__(*_t(a), **k)

    def setText(self, text):
        super().setText(tr(text))


class QCheckBox(_W.QCheckBox):
    def __init__(self, *a, **k):
        super().__init__(*_t(a), **k)

    def setText(self, text):
        super().setText(tr(text))


class QRadioButton(_W.QRadioButton):
    def __init__(self, *a, **k):
        super().__init__(*_t(a), **k)

    def setText(self, text):
        super().setText(tr(text))


class QGroupBox(_W.QGroupBox):
    def __init__(self, *a, **k):
        super().__init__(*_t(a), **k)

    def setTitle(self, text):
        super().setTitle(tr(text))


class QComboBox(_W.QComboBox):
    def addItem(self, *a):
        if a and isinstance(a[0], str):
            a = (tr(a[0]),) + a[1:]
        elif len(a) > 1 and isinstance(a[1], str):
            a = (a[0], tr(a[1])) + a[2:]
        super().addItem(*a)

    def addItems(self, texts):
        super().addItems([tr(t) for t in texts])

    def insertItem(self, index, text, *a):
        super().insertItem(index, tr(text), *a)

    def setItemText(self, index, text):
        super().setItemText(index, tr(text))


class QTabWidget(_W.QTabWidget):
    def addTab(self, widget, *a):
        a = tuple(tr(x) if isinstance(x, str) else x for x in a)
        return super().addTab(widget, *a)

    def setTabText(self, index, text):
        super().setTabText(index, tr(text))


class QTableWidget(_W.QTableWidget):
    def setHorizontalHeaderLabels(self, labels):
        super().setHorizontalHeaderLabels([tr(x) for x in labels])


class QLineEdit(_W.QLineEdit):
    def setPlaceholderText(self, text):
        super().setPlaceholderText(tr(text))


class QPlainTextEdit(_W.QPlainTextEdit):
    def setPlaceholderText(self, text):
        super().setPlaceholderText(tr(text))


class QSpinBox(_W.QSpinBox):
    def setSuffix(self, text):
        super().setSuffix(tr(text))

    def setPrefix(self, text):
        super().setPrefix(tr(text))

    def setSpecialValueText(self, text):
        super().setSpecialValueText(tr(text))


class QListWidgetItem(_W.QListWidgetItem):
    def __init__(self, *a, **k):
        super().__init__(*_t(a), **k)

    def setText(self, text):
        super().setText(tr(text))


class QAction(_G.QAction):
    def __init__(self, *a, **k):
        super().__init__(*_t(a), **k)

    def setText(self, text):
        super().setText(tr(text))


QActionGroup = _G.QActionGroup


class QMenu(_W.QMenu):
    def __init__(self, *a, **k):
        super().__init__(*_t(a), **k)

    def addMenu(self, *a):
        if a and isinstance(a[0], str):
            sub = QMenu(a[0], self)          # Untermenü ebenfalls übersetzend
            super().addMenu(sub)
            return sub
        return super().addMenu(*a)

    def addAction(self, *a, **k):
        if a and isinstance(a[0], str):
            a = (tr(a[0]),) + a[1:]
        return super().addAction(*a, **k)

    def setTitle(self, text):
        super().setTitle(tr(text))


class QFormLayout(_W.QFormLayout):
    def addRow(self, *a):
        if a and isinstance(a[0], str):
            a = (tr(a[0]),) + a[1:]
        return super().addRow(*a)


class QDialog(_W.QDialog):
    def setWindowTitle(self, text):
        super().setWindowTitle(tr(text))


class QMainWindow(_W.QMainWindow):
    def setWindowTitle(self, text):
        super().setWindowTitle(tr(text))


class QStatusBar(_W.QStatusBar):
    def showMessage(self, text, *a):
        super().showMessage(tr(text), *a)


class QSystemTrayIcon(_W.QSystemTrayIcon):
    def setToolTip(self, text):
        super().setToolTip(tr(text))

    def showMessage(self, title, msg, *a):
        super().showMessage(tr(title), tr(msg), *a)


class QMessageBox(_W.QMessageBox):
    def __init__(self, *a, **k):
        # (icon, title, text, …) oder (parent)
        a = tuple(tr(x) if isinstance(x, str) else x for x in a)
        super().__init__(*a, **k)

    def setText(self, text):
        super().setText(tr(text))

    def setInformativeText(self, text):
        super().setInformativeText(tr(text))

    def setWindowTitle(self, text):
        super().setWindowTitle(tr(text))

    def addButton(self, *a):
        if a and isinstance(a[0], str):
            a = (tr(a[0]),) + a[1:]
        return super().addButton(*a)

    @staticmethod
    def warning(parent, title, text, *a):
        return _W.QMessageBox.warning(parent, tr(title), tr(text), *a)

    @staticmethod
    def information(parent, title, text, *a):
        return _W.QMessageBox.information(parent, tr(title), tr(text), *a)

    @staticmethod
    def question(parent, title, text, *a):
        return _W.QMessageBox.question(parent, tr(title), tr(text), *a)

    @staticmethod
    def critical(parent, title, text, *a):
        return _W.QMessageBox.critical(parent, tr(title), tr(text), *a)


class QInputDialog(_W.QInputDialog):
    @staticmethod
    def getText(parent, title, label, *a, **k):
        return _W.QInputDialog.getText(parent, tr(title), tr(label), *a, **k)

    @staticmethod
    def getItem(parent, title, label, *a, **k):
        return _W.QInputDialog.getItem(parent, tr(title), tr(label), *a, **k)


class QFileDialog(_W.QFileDialog):
    @staticmethod
    def getSaveFileName(parent, caption="", directory="", filter="", *a, **k):
        return _W.QFileDialog.getSaveFileName(parent, tr(caption), directory, tr(filter), *a, **k)

    @staticmethod
    def getOpenFileName(parent, caption="", directory="", filter="", *a, **k):
        return _W.QFileDialog.getOpenFileName(parent, tr(caption), directory, tr(filter), *a, **k)


class QColorDialog(_W.QColorDialog):
    @staticmethod
    def getColor(initial, parent=None, title="", *a, **k):
        return _W.QColorDialog.getColor(initial, parent, tr(title), *a, **k)
