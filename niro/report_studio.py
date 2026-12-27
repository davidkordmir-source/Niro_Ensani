"""Native visual report editor, user-specific designs and batch export."""

from pathlib import Path
import sqlite3

from PySide6.QtCore import QSignalBlocker, QStandardPaths, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QFrame, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QVBoxLayout,
)

from .catalog import report_filename
from .locale import number
from .reports import PALETTES
from .state import namespace
from .templates import BATCH_TYPES, Design, ReportStudio
from .widgets import ComboBox, ElidedLabel, TablePanel, button, fill_options, icon, label, row_layout
from .workbook import WorkbookError, normalize


def _word(page, fa, en):
    return fa if page.language == "fa" else en


def _action(layout, text, slot, style="", *, description=""):
    item = button(text, style)
    item.setAutoDefault(False)
    item.clicked.connect(slot)
    if description:
        item.setAccessibleName(description)
        item.setToolTip(description)
    layout.addWidget(item)
    return item


def _list(layout, title):
    layout.addWidget(label(title, "sectionTitle"))
    widget = QListWidget()
    widget.setAccessibleName(title)
    widget.setUniformItemSizes(True)
    widget.setStyleSheet("QListWidget::item { padding: 6px; border-radius: 5px; }")
    layout.addWidget(widget, 1)
    return widget


def _table_colors(view, style):
    c = PALETTES[style]
    view.setStyleSheet(f"""
        QHeaderView::section:horizontal {{background: #{c.accent}; color: white; border: 0; padding: 8px;}}
        QTableView {{background: #{c.paper}; alternate-background-color: #{c.band}; color: #{c.ink};
                    border: 1px solid #{c.edge}; border-radius: 6px;}}
        QTableView::item:selected {{background: #{c.cover}; color: white;}}
    """)


class ColumnComposer(QDialog):
    """Arrange the exported fields by drag or buttons and see sample rows immediately."""

    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.columns = page.columns
        self.positions = {column.key: index for index, column in enumerate(self.columns)}
        self.rows = tuple(page.table.model.rows[:3])
        word = lambda fa, en: _word(page, fa, en)
        self.setWindowTitle(page.t("report_columns"))
        self.resize(810, 614)
        body = QVBoxLayout(self)
        body.setContentsMargins(22, 16, 22, 18)
        body.setSpacing(10)
        body.addWidget(label(word("چیدمان ستون‌ها", "Arrange columns"), "pageTitle"))
        body.addWidget(label(word("ستون‌ها را با دوبار کلیک اضافه کنید و با کشیدن یا دکمه‌های بالا و پایین بچینید.",
                                  "Double-click to add a column. Drag selected columns or use the arrow buttons to reorder."),
                             "muted", True))
        split = row_layout(14)
        body.addLayout(split, 1)
        left, right = QVBoxLayout(), QVBoxLayout()
        split.addLayout(left, 1)
        split.addLayout(right, 1)
        self.available = _list(left, word("ستون‌های بانک", "Available fields"))
        self.search = QLineEdit()
        self.search.setPlaceholderText(word("جست‌وجوی ستون", "Find a column"))
        self.search.setAccessibleName(self.search.placeholderText())
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        left.insertWidget(1, self.search)
        self.empty = label(word("همهٔ ستون‌ها در گزارش هستند. برای شروع دوباره، «پاک کردن» را بزنید.",
                                "All columns are included. Choose Clear to start from an empty report."), "muted", True)
        left.addWidget(self.empty, 1)
        self.picked = _list(right, page.t("report_columns"))
        self.picked.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        self.picked.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.picked.setDragDropOverwriteMode(False)
        self.picked.setDropIndicatorShown(True)
        self.available.itemDoubleClicked.connect(lambda _: self._add())
        self.picked.itemDoubleClicked.connect(lambda _: self._remove())
        add = row_layout(6)
        left.addLayout(add)
        _action(add, word("افزودن", "Add"), self._add)
        _action(add, word("افزودن همه", "Add all"), lambda: self._add(True))
        move = row_layout(6)
        right.addLayout(move)
        _action(move, "↑", lambda: self._move(-1), description=word("انتقال به بالا", "Move up"))
        _action(move, "↓", lambda: self._move(1), description=word("انتقال به پایین", "Move down"))
        _action(move, word("برداشتن", "Remove"), self._remove)
        _action(move, word("پاک کردن", "Clear"), self._clear)
        self.preview = TablePanel()
        self.preview.view.setAccessibleName(page.t("preview"))
        self.preview.setMinimumHeight(140)
        self.preview.setMaximumHeight(180)
        self.preview.view.verticalHeader().setDefaultSectionSize(32)
        _table_colors(self.preview.view, page.style.currentData())
        body.addWidget(self.preview)
        footer = row_layout()
        body.addLayout(footer)
        self.count = label("", "smallMuted")
        footer.addWidget(self.count, 1)
        _action(footer, page.t("cancel"), self.reject)
        self.apply = _action(footer, page.t("apply"), self.accept, "primary")
        for column in self.columns:
            self._item(self.available, column)
        for column in page.projection()[0]:
            self._item(self.picked, column)
        self.picked.model().rowsMoved.connect(self._refresh)
        self._refresh()
        self.search.setFocus()

    def _item(self, target, column):
        item = QListWidgetItem(column.title(self.page.language), target)
        item.setData(Qt.ItemDataRole.UserRole, column.key)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled)

    def keys(self):
        return tuple(self.picked.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.picked.count()))

    def _filter(self):
        text = normalize(self.search.text())
        chosen = set(self.keys())
        for i, column in enumerate(self.columns):
            item = self.available.item(i)
            item.setHidden(column.key in chosen or text not in normalize(item.text()) and text not in normalize(column.key))

    def _refresh(self):
        keys = self.keys()
        positions = tuple(self.positions[key] for key in keys)
        self.apply.setEnabled(bool(keys))
        full = len(keys) == len(self.columns)
        self.empty.setVisible(full)
        self.available.setVisible(not full)
        self.search.setEnabled(not full)
        self.count.setText(self.page.t("selected_columns", count=number(self.page.language, len(keys))))
        self.preview.present(tuple(self.columns[i] for i in positions), self.rows, self.page.language,
                             self.page.t("no_report" if keys else "select_columns_error"), positions=positions)
        self._filter()

    def _add(self, all_visible=False):
        for i, column in enumerate(self.columns):
            if (all_visible or i == self.available.currentRow()) and not self.available.item(i).isHidden():
                self._item(self.picked, column)
        self.picked.setCurrentRow(self.picked.count() - 1)
        self._refresh()

    def _remove(self):
        index = self.picked.currentRow()
        if index >= 0:
            self.picked.takeItem(index)
            self._refresh()

    def _clear(self):
        self.picked.clear()
        self._refresh()

    def _move(self, offset):
        index = self.picked.currentRow()
        if index >= 0 and 0 <= index + offset < self.picked.count():
            self.picked.insertItem(index + offset, self.picked.takeItem(index))
            self.picked.setCurrentRow(index + offset)
            self._refresh()


class BatchDialog(QDialog):
    def __init__(self, page, draft, saved):
        super().__init__(page)
        self.page = page
        word = lambda fa, en: _word(page, fa, en)
        self.setWindowTitle(word("خروجی گروهی", "Batch export"))
        self.resize(535, 474)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        self.choices = _list(layout, word("گزارش‌ها را انتخاب کنید", "Choose reports"))
        self.designs = []
        if draft:
            self._option(draft, word("گزارش جاری", "Current report"), True)
        for design in saved.values():
            if design != draft:
                self._option(design, word("قالب", "Template"), False)
        self.choices.itemChanged.connect(self._update)
        formats = row_layout()
        layout.addLayout(formats)
        self.types = {}
        for suffix, name in zip(BATCH_TYPES, ("Word", "Excel", "PDF")):
            check = QCheckBox(name)
            check.setChecked(True)
            check.toggled.connect(self._update)
            self.types[suffix] = check
            formats.addWidget(check)
        layout.addWidget(label(word(
            "خروجی‌ها در یک زیرپوشهٔ جدید ذخیره می‌شوند. فایل‌ها رمزگذاری نمی‌شوند. پوشه‌ای با دسترسی محدود انتخاب کنید.",
            "Files are saved in a new subfolder without encryption. Choose a folder with restricted access."
        ), "warning", True))
        actions = row_layout()
        layout.addLayout(actions)
        self.summary = label("", "chip")
        actions.addWidget(self.summary)
        actions.addStretch()
        _action(actions, page.t("cancel"), self.reject)
        self.create = _action(actions, word("انتخاب پوشه و ساخت", "Choose folder and export"), self.accept, "primary")
        self._update()

    def _option(self, design, kind, checked):
        self.designs.append(design)
        item = QListWidgetItem(f"{kind}   ·   {design.title}", self.choices)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def selected(self):
        designs = tuple(design for i, design in enumerate(self.designs)
                        if self.choices.item(i).checkState() == Qt.CheckState.Checked)
        return designs, tuple(suffix for suffix, check in self.types.items() if check.isChecked())

    def _update(self):
        designs, extensions = self.selected()
        count = len(designs) * len(extensions)
        self.summary.setText(number(self.page.language, count) + _word(self.page, " فایل", " file" if count == 1 else " files"))
        self.create.setEnabled(bool(count))


class StudioControls:
    def __init__(self, page, body, header, preview):
        self.page = page
        self.window = None
        self.context = None
        self.saved = {}
        self.word = lambda fa, en: _word(page, fa, en)
        self.batch = _action(header, self.word("خروجی گروهی", "Batch export"), self.export_batch)
        self.batch.setEnabled(False)
        self.library = ComboBox()
        self.library.setAccessibleName(self.word("قالب‌های من", "My templates"))
        self.library.setSizeAdjustPolicy(ComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.library.setMinimumContentsLength(8)
        self.library.activated.connect(self._select)
        shelf = row_layout(6)
        shelf.addWidget(self.library, 1)
        self.save = _action(shelf, page.t("save"), self._save, description=self.word("ذخیرهٔ قالب", "Save template"))
        self.remove = _action(shelf, "", self._delete, description=self.word("حذف قالب", "Delete template"))
        self.remove.setFixedWidth(40)
        body.insertLayout(1, shelf)
        self._fill()
        self.cover = QFrame()
        self.cover.setObjectName("reportCover")
        band = row_layout()
        band.setContentsMargins(16, 12, 16, 12)
        self.cover.setLayout(band)
        self.caption = ElidedLabel()
        self.kind = label()
        self.kind.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        band.addWidget(self.caption, 1)
        band.addWidget(self.kind)
        preview.insertWidget(1, self.cover)
        page.title.textChanged.connect(self._caption)
        page.format.currentIndexChanged.connect(self._caption)
        page.style.currentIndexChanged.connect(self.recolor)
        page.export_button.setToolTip(self.word("فایل خروجی رمزگذاری نمی‌شود.", "Exported files are not encrypted."))
        self._caption()

    def _caption(self):
        self.caption.setText(self.page.title.text().strip() or self.page.t("report_default"))
        self.kind.setText("NIRO   /   " + self.page.format.currentData()[1:].upper())

    def recolor(self):
        page = self.page
        self.remove.setIcon(icon("delete", page.palette.warning, 16))
        self.batch.setIcon(icon("download", page.palette.accent, 17))
        page.column_button.setIcon(icon("edit", page.palette.accent, 16))
        colors = PALETTES[page.style.currentData()]
        self.cover.setStyleSheet(f"""
            QFrame#reportCover {{ border-radius: 10px; background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                                  stop:0 #{colors.cover}, stop:1 #{colors.accent}); }}
            QLabel {{ background: transparent; color: white; font-size: 15px; font-weight: 700; }}
        """)
        self.kind.setStyleSheet("font-size: 11px; font-weight: 600; color: white;")
        _table_colors(page.table.view, page.style.currentData())

    def _service(self):
        w = self.window
        return ReportStudio(w.store, w.account, w.view, w.language, w.private_fields(w.view))

    def sync(self):
        w = self.window
        context = (namespace(w.view.snapshot), w.account, self.page.columns) if w and w.view else None
        if self.context != context:
            if self.context and (not context or context[:2] != self.context[:2]):
                self._reset()
            self.context = context
            self._fill()
        self.update_buttons()

    def update_buttons(self):
        connected = bool(self.context and self.page.columns)
        self.library.setEnabled(connected)
        self.save.setEnabled(connected and not self.page.export_busy)
        self.remove.setEnabled(bool(self.library.currentData()) and self.save.isEnabled())
        self.batch.setEnabled(connected and self.page.can_export and not self.page.export_busy
                              and (self.page.report_ready or bool(self.saved)))

    def _fill(self, uid=""):
        self.saved = {}
        if self.context:
            try:
                self.saved = self._service().saved()
            except (OSError, sqlite3.Error) as error:
                self.window.notify(self.window._reason(error))
        options = [("", self.word("قالب جدید", "New template"))]
        options.extend((key, design.title) for key, design in self.saved.items())
        fill_options(self.library, options, uid)
        self.update_buttons()

    def _reset(self, design=None):
        page = self.page
        with QSignalBlocker(page):
            page.title.setText(design.title if design else "")
            page.style.setCurrentIndex(page.style.findData(design.style) if design else 0)
            page.format.setCurrentIndex(page.format.findData(design.extension) if design else 0)
            page.order = design.keys if design else ()
            page.selected_keys = set(design.keys) if design else None
            page.update_column_button()
            for item in tuple(page.editors):
                page.remove_rule(item, False)
            page.combine.setCurrentIndex(int(design.any_rule) if design else 0)
            if design:
                for rule in design.rules:
                    page.add_rule(rule, False)
        page.rules_changed.emit()

    def _select(self):
        self._reset(self.saved.get(self.library.currentData()))
        self.update_buttons()

    def _draft(self):
        page = self.page
        return Design(page.title.text().strip() or page.t("report_default"),
                      tuple(col.key for col in page.projection()[0]), page.rule_values(),
                      bool(page.combine.currentData()), page.style.currentData(), page.format.currentData())

    def _confirm(self, text):
        box = QMessageBox(QMessageBox.Icon.Question, self.page.t("reports"), text,
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, self.page)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.button(QMessageBox.StandardButton.Yes).setText(self.page.t("apply"))
        box.button(QMessageBox.StandardButton.Cancel).setText(self.page.t("cancel"))
        accepted = box.exec() == QMessageBox.StandardButton.Yes
        box.deleteLater()
        return accepted

    def _save(self):
        if not self.context:
            return
        if error := self.page.rules_error():
            self.window._message("operation_error", self.page.t(error))
            return
        draft = self._draft()
        uid = next((key for key, design in self.saved.items() if normalize(design.title) == normalize(draft.title)), None)
        if uid and not self._confirm(self.word("قالب هم‌نام جایگزین شود؟", "Replace the saved template with this title?")):
            return
        try:
            self._fill(self._service().save(draft, uid))
            self.window.notify(self.word("قالب گزارش ذخیره شد.", "Report template saved."))
        except (WorkbookError, OSError, sqlite3.Error, ValueError) as error:
            self.window._message("operation_error", self.window._reason(error))

    def _delete(self):
        uid = self.library.currentData()
        if uid and self._confirm(self.word("این قالب حذف شود؟", "Delete this saved template?")):
            try:
                self._service().delete(uid)
                self._fill()
                self.window.notify(self.word("قالب گزارش حذف شد.", "Report template deleted."))
            except (OSError, sqlite3.Error) as error:
                self.window._message("operation_error", self.window._reason(error))

    def export_one(self):
        w = self.window
        if not self.context or not w.account.exports or w.export_busy or not self.page.complete_rules():
            return
        draft = self._draft()
        if not draft.keys:
            return
        service = self._service()
        extension = draft.extension
        file_filter = w.t(extension[1:]).replace("(" + extension, "(*" + extension)
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        suggested = Path(folder) / report_filename(draft.title, extension, "Niro-Report")
        filename, _ = QFileDialog.getSaveFileName(w, w.t("export"), str(suggested), file_filter)
        if filename:
            path = w._extension(Path(filename), extension)
            if path != Path(filename) and path.exists() and not self._confirm(
                    self.word("فایل موجود جایگزین شود؟", "Replace the existing file?") + "\n" + str(path)):
                return
            if w._destination_allowed(path):
                self._submit(service, lambda: service.export_one(draft, path))

    def export_batch(self):
        w = self.window
        if not self.context or not w.account.exports or w.export_busy:
            return
        service = self._service()
        draft = self._draft() if self.page.complete_rules() and self.page.choices() else None
        dialog = BatchDialog(self.page, draft, self.saved)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            designs, formats = dialog.selected()
            folder = QFileDialog.getExistingDirectory(w, dialog.windowTitle())
            if folder and w._destination_allowed(Path(folder)):
                self._submit(service, lambda: service.export_batch(designs, formats, folder), batch=True)
        dialog.deleteLater()

    def _submit(self, service, work, batch=False):
        w = self.window
        if service.view is not w.view or service.account != w.account or w.export_busy:
            w.notify(w.t("source_changed"))
            return
        w.export_busy = True
        w._show_permissions()
        w.notify(w.t("working_export"), False)

        def completed(path, error):
            w.export_busy = False
            w._show_permissions()
            w.notify(w._reason(error) if error else w.t("exported"))
            if batch and not error:
                box = QMessageBox(QMessageBox.Icon.Information, w.t("reports"), w.t("exported") + "\n" + str(path),
                                  QMessageBox.StandardButton.Ok, w)
                box.setTextFormat(Qt.TextFormat.PlainText)
                box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                box.button(QMessageBox.StandardButton.Ok).setText(w.t("close"))
                box.exec()
                box.deleteLater()

        w.bus.submit(work, completed)
