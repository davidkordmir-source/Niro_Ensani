# SPDX-License-Identifier: GPL-3.0-only
"""Standalone, offline PyQt report reader for projected JSON table data."""

from html import escape
import json
import os
from pathlib import Path
import sys
import unicodedata

import PyQt6

plugins = Path(PyQt6.__file__).parent / "Qt6" / "plugins"
os.environ["QT_PLUGIN_PATH"] = str(plugins)
os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(plugins / "platforms")

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QTimer, Qt
from PyQt6.QtGui import QFont, QFontDatabase, QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QTableView, QVBoxLayout, QWidget,
)


COPY = {
    "title": ("پیش‌نمایش کامل گزارش", "Full report preview"),
    "search": ("جست‌وجو در نتیجهٔ گزارش", "Search the report results"),
    "rows": ("{shown} از {total} ردیف", "{shown} of {total} rows"),
    "columns": ("{count} ستون", "{count} columns"),
    "close": ("بستن پنجره", "Close window"),
    "empty": ("نتیجه‌ای برای نمایش وجود ندارد.", "There are no matching rows."),
}
_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_NORMAL = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩يك", "01234567890123456789یک")
_ASSETS = Path(__file__).resolve().parent.parent / "niro" / "assets"


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).translate(_NORMAL).replace("\u200c", " ").casefold().split())


class ReportTable(QAbstractTableModel):
    def __init__(self, headings, rows, parent):
        super().__init__(parent)
        self.headings = tuple(headings)
        self.rows = tuple(tuple(row) for row in rows)
        self.index_text = tuple(normalize(" ".join(row)) for row in self.rows)
        self.visible = range(len(self.rows))

    def filter(self, query):
        query = normalize(query)
        self.beginResetModel()
        self.visible = [i for i, text in enumerate(self.index_text) if query in text] if query else range(len(self.rows))
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headings)

    def headerData(self, index, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole:
            return self.headings[index] if orientation == Qt.Orientation.Horizontal else str(index + 1)
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        value = self.rows[self.visible[index.row()]][index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            return value
        if role == Qt.ItemDataRole.ToolTipRole:
            return "<qt>" + escape(value).replace("\n", "<br>") + "</qt>"
        return None


def label(text, name=""):
    item = QLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setWordWrap(True)
    item.setObjectName(name)
    return item


class ReportViewer(QWidget):
    def __init__(self, request):
        super().__init__()
        self.fa = request.get("language") == "fa"
        self.t = lambda key, **data: COPY[key][not self.fa].format(**data)
        self.setWindowTitle(self.t("title"))
        self.setWindowIcon(QIcon(str(_ASSETS / "niro.png")))
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft if self.fa else Qt.LayoutDirection.LeftToRight)
        self.resize(1040, 670)
        self.setMinimumSize(650, 435)
        self.setObjectName("reportViewer")
        self.model = ReportTable(request["columns"], request["rows"], self)
        self.setStyleSheet("""
            QWidget#reportViewer { background: #edf3fa; color: #112744; }
            QFrame#cover { background: #112035; border-radius: 17px; }
            QLabel#meta { color: #85e1d0; font-size: 13px; font-weight: 700; }
            QLabel#title { color: #f5f9ff; font-size: 26px; font-weight: 700; }
            QLabel#count { background: #dceeea; color: #185d55; padding: 6px 10px; border-radius: 8px; }
            QLabel#empty { color: #546b86; padding: 23px; }
            QLineEdit, QPushButton { background: white; color: #112744; border: 1px solid #c4d4e5;
                                     border-radius: 9px; padding: 8px 12px; }
            QLineEdit:focus, QPushButton:focus { border-color: #247883; }
            QPushButton:hover { background: #e2f3f0; }
            QTableView { color: #142b46; background: #ffffff; alternate-background-color: #f5f8fc;
                         selection-background-color: #d2eeea; selection-color: #1a4654;
                         border: 1px solid #c9d7e8; border-radius: 9px; gridline-color: #e6edf6; }
            QTableView::item { padding: 5px 9px; }
            QHeaderView::section { color: #1c3d5f; background: #e3edf8; padding: 8px;
                                   border: 0; border-bottom: 1px solid #c9d7e8; font-weight: bold; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(21, 18, 21, 18)
        layout.setSpacing(12)
        cover = QFrame()
        cover.setObjectName("cover")
        hero = QVBoxLayout(cover)
        hero.setContentsMargins(22, 14, 22, 16)
        hero.setSpacing(4)
        hero.addWidget(label(self.t("title"), "meta"))
        hero.addWidget(label(request["title"], "title"))
        layout.addWidget(cover)

        toolbar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText(self.t("search"))
        self.search.setAccessibleName(self.t("search"))
        toolbar.addWidget(self.search, 1)
        toolbar.addWidget(label(self.t("columns", count=self.number(self.model.columnCount())), "count"))
        self.count = label("", "count")
        toolbar.addWidget(self.count)
        layout.addLayout(toolbar)

        self.table = QTableView()
        self.table.setAccessibleName(self.t("title"))
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.horizontalHeader().setDefaultSectionSize(160)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        self.empty = label(self.t("empty"), "empty")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty, 1)
        close = QPushButton(self.t("close"))
        close.clicked.connect(self.close)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignTrailing)
        QShortcut(QKeySequence.StandardKey.Find, self).activated.connect(self.search.setFocus)
        QShortcut(QKeySequence("Escape"), self).activated.connect(self.close)

        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(120)
        self.debounce.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda _: self.debounce.start())
        self.refresh()

    def number(self, value):
        return str(value).translate(_DIGITS) if self.fa else str(value)

    def refresh(self):
        self.model.filter(self.search.text())
        shown = self.model.rowCount()
        self.count.setText(self.t("rows", shown=self.number(shown), total=self.number(len(self.model.rows))))
        self.table.setVisible(bool(shown))
        self.empty.setVisible(not shown)


def main():
    testing = "--self-test" in sys.argv
    request = ({"language": "fa", "title": "گزارش آزمایشی", "columns": ["نام", "کد"],
                "rows": [["فرد نمونه", "۱۲"]]} if testing else json.loads(sys.stdin.buffer.read()))
    app = QApplication([sys.argv[0]])
    app.setStyle("Fusion")
    app.setApplicationName("Niro Desk Report Preview")
    for name in ("Vazirmatn-Regular.ttf", "Vazirmatn-Bold.ttf"):
        QFontDatabase.addApplicationFont(str(_ASSETS / "fonts" / name))
    app.setFont(QFont("Vazirmatn", 11))
    viewer = ReportViewer(request)
    viewer.show()
    if testing:
        viewer.search.setText("12")
        viewer.refresh()
        assert viewer.model.rowCount() == 1 and viewer.model.columnCount() == 2
        viewer.search.setText("missing")
        viewer.refresh()
        assert viewer.model.rowCount() == 0
        QTimer.singleShot(50, viewer.close)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
