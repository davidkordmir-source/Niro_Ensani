"""Navigation and forms for the martyrs' families case files."""

from pathlib import Path
import sqlite3
from uuid import uuid4

from PySide6.QtCore import QItemSelectionModel, QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFormLayout, QLineEdit, QPlainTextEdit, QScrollArea,
    QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from .family import (
    CASE_FIELDS, RECEIPT_LIMIT, SECTIONS, FamilyConflictError, FamilyValidationError,
)
from .office_ui import RowsTable, actions, confirm
from .pages import _page_layout
from .record_fields import DateField, date_from_text
from .state import atomic_file
from .task_ui import edit_task
from .tasks import STATUSES, TaskSource
from .locale import translate
from .widgets import ComboBox, button, card, fill_options, icon, label, section_header
from .workbook import normalize


SECTION_COLUMNS = {
    "survivors": ("full_name", "relation", "mobile"),
    "payments": ("date", "total", "payslip"),
    "gifts": ("date", "title", "recipient"),
    "requests": ("date", "request", "status"),
    "visits": ("date", "visited_person", "team_members"),
}


def scroll_form():
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    content = QWidget()
    form = QFormLayout(content)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    scroll.setWidget(content)
    return scroll, form


def show_fields(form, fields, values, language):
    while form.rowCount():
        form.removeRow(0)
    for field in fields:
        text = values.get(field.key)
        if field.kind == "status" and text in STATUSES:
            text = translate(language, "task_status_" + text)
        value = label(text or "—", wrap=True)
        value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow(label(field.label(language), "smallMuted"), value)


def select_row(table, row):
    flags = QItemSelectionModel.SelectionFlag
    table.selectionModel().setCurrentIndex(table.model().index(row, 0), flags.ClearAndSelect | flags.Rows)


class FamilyForm(QDialog):
    def __init__(self, page, title, fields, values, persist, *, payment=False):
        super().__init__(page)
        self.t = page.t
        self.setWindowTitle(title)
        self.resize(665, 595)
        column = QVBoxLayout(self)
        scroll, form = scroll_form()
        column.addWidget(scroll, 1)
        self.inputs = {}
        self.receipt_id = values.get("receipt_id", "")
        self.receipt_name = values.get("receipt_name", "")
        self.receipt_bytes = None
        for field in fields:
            value = values.get(field.key, "")
            if field.kind == "date":
                control = DateField(value, page.language)
            elif field.kind == "status":
                control = ComboBox()
                choices = [(key, self.t("task_status_" + key)) for key in STATUSES]
                if value and value not in STATUSES:
                    choices.insert(0, (value, value))
                fill_options(control, choices, value or "open")
            elif field.kind == "notes":
                control = QPlainTextEdit(value)
                control.setFixedHeight(86)
            else:
                control = QLineEdit(value)
                if field.kind in {"national_id", "amount", "identifier", "phone", "iban"}:
                    control.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            caption = field.label(page.language)
            control.setAccessibleName(caption)
            control.setObjectName("family_" + field.key)
            self.inputs[field.key] = control
            form.addRow(label(caption + (" *" if field.required else ""), wrap=True), control)
        if payment:
            receipt = QWidget()
            layout = QVBoxLayout(receipt)
            layout.setContentsMargins(0, 0, 0, 0)
            self.receipt_label = label(self.receipt_name or "—", wrap=True)
            layout.addWidget(self.receipt_label)
            self.pick_receipt = button(self.t("attach_file"))
            self.remove_receipt = button(self.t("delete"))
            self.remove_receipt.setEnabled(bool(self.receipt_id))
            self.pick_receipt.clicked.connect(self.choose_receipt)
            self.remove_receipt.clicked.connect(self.clear_receipt)
            actions(layout, self.pick_receipt, self.remove_receipt)
            form.addRow(label(self.t("family_receipt")), receipt)

        self.notice = label("", "warning", True)
        self.notice.hide()
        column.addWidget(self.notice)
        self.save_button = button(self.t("save"), "primary")
        self.save_button.clicked.connect(self.save)
        cancel = button(self.t("cancel"))
        cancel.clicked.connect(self.reject)
        actions(column, self.save_button, cancel)
        self.fields, self.persist = fields, persist
        next(iter(self.inputs.values())).setFocus()

    def error(self, text):
        self.notice.setText(text)
        self.notice.show()

    def choose_receipt(self):
        path, _ = QFileDialog.getOpenFileName(self, self.t("family_receipt"))
        if not path:
            return
        path = Path(path)
        try:
            if not path.is_file():
                raise OSError
            with path.open("rb") as stream:
                data = stream.read(RECEIPT_LIMIT + 1)
            if not 0 < len(data) <= RECEIPT_LIMIT:
                self.error(self.t("family_receipt_size"))
                return
        except OSError:
            self.error(self.t("file_missing"))
            return
        self.receipt_bytes = data
        self.receipt_id = uuid4().hex
        self.receipt_name = path.name
        self.receipt_label.setText(self.receipt_name)
        self.remove_receipt.setEnabled(True)
        self.notice.hide()

    def clear_receipt(self):
        self.receipt_id = self.receipt_name = ""
        self.receipt_bytes = None
        self.receipt_label.setText("—")
        self.remove_receipt.setEnabled(False)

    def save(self):
        values = {}
        for field in self.fields:
            control = self.inputs[field.key]
            if field.kind == "status":
                value = control.currentData()
            else:
                value = (control.toPlainText() if isinstance(control, QPlainTextEdit) else control.text()).strip()
            if value and field.kind == "date" and not date_from_text(value).isValid():
                self.error(self.t("family_bad_date", field=control.accessibleName()))
                control.setFocus()
                return
            values[field.key] = value
        if self.receipt_id:
            values.update(receipt_id=self.receipt_id, receipt_name=self.receipt_name)
        receipts = {self.receipt_id: self.receipt_bytes} if self.receipt_bytes is not None else {}

        try:
            self.persist(values, receipts)
        except FamilyValidationError as error:
            code = error.code
            key = getattr(error.field, "key", error.field)
            control = self.inputs.get(key)
            if code == "duplicate_national_id":
                text = self.t("family_duplicate")
            elif control:
                text = self.t("family_required" if code == "required" else "family_invalid",
                              field=control.accessibleName())
                control.setFocus()
            else:
                text = self.t("family_save_error")
            self.error(text)
            return
        except FamilyConflictError:
            self.reject()
            page = self.parentWidget()
            page.reload()
            page.message(self.t("family_conflict"))
            return
        except (OSError, sqlite3.Error, ValueError):
            self.error(self.t("family_save_error"))
            return
        self.accept()


class FamilySection(QWidget):
    def __init__(self, page, key, fields):
        super().__init__()
        self.page, self.key, self.fields = page, key, fields
        self.records = ()
        columns = SECTION_COLUMNS[key]
        titles = {field.key: field.label(page.language) for field in fields}
        titles["total"] = page.t("family_payment_total")
        self.amount_keys = tuple(field.key for field in fields if field.kind == "amount")
        self.columns = columns
        layout = QVBoxLayout(self)
        self.table = RowsTable(titles[col] for col in columns)
        self.table.horizontalHeader().setDefaultSectionSize(130)
        layout.addWidget(self.table, 1)
        scroll, self.form = scroll_form()
        layout.addWidget(scroll, 1)
        self.add_button = button(page.t("add"), "primary")
        self.edit_button = button(page.t("edit"))
        self.delete_button = button(page.t("delete"), "danger")
        self.add_button.clicked.connect(lambda: page.edit_row(key))
        self.edit_button.clicked.connect(lambda: self.open_row())
        self.delete_button.clicked.connect(lambda: page.delete_row(key, self.row()))
        self.add_button.setVisible(page.account.edits)
        self.add_button.setEnabled(page.account.edits)
        self.edit_button.setVisible(page.account.edits)
        self.delete_button.setVisible(page.account.deletes)
        self.buttons = [self.add_button, self.edit_button, self.delete_button]
        self.task_button = None
        if key in ("requests", "visits") and page.account.edits:
            self.task_button = button(page.t("task_from_item"))
            self.task_button.clicked.connect(self.follow_up)
            self.buttons.append(self.task_button)
        if key == "payments":
            self.export_button = button(page.t("family_export_receipt"))
            self.export_button.setVisible(page.account.exports)
            self.export_button.clicked.connect(lambda: page.export_receipt(self.selected()))
            self.buttons.append(self.export_button)
        actions(layout, *self.buttons)
        self.table.selectionModel().selectionChanged.connect(self.present_row)
        self.table.doubleClicked.connect(self.open_row)
        self.present_row()

    def row(self):
        selected = self.table.selectionModel().selectedRows()
        return selected[0].row() if selected else None

    def selected(self):
        row = self.row()
        return self.records[row] if row is not None and row < len(self.records) else {}

    def open_row(self, *_):
        if self.page.account.edits and self.selected():
            self.page.edit_row(self.key, self.row())

    def follow_up(self):
        case, row = self.page.case, self.selected()
        if not case or not row:
            return
        request = self.key == "requests"
        title = row["request"] if request else row["visited_person"]
        due = date_from_text(row.get("due_date" if request else "follow_up_due", ""))
        source = TaskSource("request" if request else "visit", subject=case.key, reference=row["_record_key"])
        if edit_task(self.page.window, parent=self, source=source, title=" ".join(title.split())[:200],
                     due=due.toString("yyyy-MM-dd") if due.isValid() else ""):
            self.page.window.refresh_workdesk()

    def present_row(self, *_):
        values = self.selected()
        while self.form.rowCount():
            self.form.removeRow(0)
        if values:
            show_fields(self.form, self.fields, values, self.page.language)
            if values.get("receipt_name"):
                self.form.addRow(label(self.page.t("family_receipt")), label(values["receipt_name"], wrap=True))
        self.edit_button.setEnabled(bool(values and self.page.account.edits))
        self.delete_button.setEnabled(bool(values and self.page.account.deletes))
        if self.task_button:
            self.task_button.setEnabled(bool(values))
        if self.key == "payments":
            self.export_button.setEnabled(bool(values.get("receipt_id") and self.page.account.exports))

    def show_records(self, records, select=None):
        self.records = records
        with QSignalBlocker(self.table.selectionModel()):
            self.table.replace(self.row_values(record) for record in records)
            if records:
                select_row(self.table, min(select if select is not None else 0, len(records) - 1))
        self.present_row()

    def row_values(self, record):
        values = {**record}
        if self.key == "payments":
            amounts = [int(record[key]) for key in self.amount_keys if key in record]
            values["total"] = self.page.window.n(sum(amounts)) if amounts else ""
            values["payslip"] = record.get("payslip") or record.get("receipt_name", "")
        if values.get("status") in STATUSES:
            values["status"] = self.page.t("task_status_" + values["status"])
        return tuple(values.get(column, "") for column in self.columns)


class FamilyPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window, self.store = window, window.family_store
        self.account, self.language, self.t = window.account, window.language, window.t
        self.cases = self.filtered = ()
        self.case = None
        self.loaded = False
        layout = _page_layout(self)
        self.add_button = button(self.t("family_new"), "primary")
        self.add_button.setVisible(self.account.edits)
        self.add_button.setEnabled(False)
        self.add_button.clicked.connect(lambda: self.edit_case())
        layout.addWidget(section_header(self.t("martyrs"), self.t("martyrs_lead"), self.add_button))
        self.notice = label("", "warning", True)
        self.notice.hide()
        layout.addWidget(self.notice)
        split = QSplitter()
        split.setChildrenCollapsible(False)
        layout.addWidget(split, 1)

        directory, listing = card()
        directory.setMinimumWidth(230)
        listing.addWidget(label(self.t("family_list"), "sectionTitle"))
        self.search = QLineEdit()
        self.search.setPlaceholderText(self.t("family_search"))
        self.search.setAccessibleName(self.t("family_search"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda: self.filter_cases())
        listing.addWidget(self.search)
        self.case_table = RowsTable((self.t("family_name"), self.t("family_date")))
        self.case_table.setAccessibleName(self.t("family_list"))
        self.case_table.horizontalHeader().setDefaultSectionSize(125)
        self.case_table.selectionModel().selectionChanged.connect(self.update_case)
        self.case_table.doubleClicked.connect(self.open_case)
        self.search.returnPressed.connect(self.open_case)
        listing.addWidget(self.case_table, 1)
        self.open_button = button(self.t("family_open"))
        self.open_button.clicked.connect(self.open_case)
        listing.addWidget(self.open_button)

        summary, body = card()
        self.empty = label(self.t("family_no_cases"), "smallMuted", True)
        body.addWidget(self.empty)
        self.title = label("", "sectionTitle", True)
        body.addWidget(self.title)
        self.tabs = QTabWidget()
        self.tabs.setUsesScrollButtons(True)
        info, self.info_form = scroll_form()
        self.tabs.addTab(info, self.t("family_info"))
        self.section_panels = {}
        for key, fields in SECTIONS.items():
            section = FamilySection(self, key, fields)
            self.section_panels[key] = section
            self.tabs.addTab(section, self.t("family_" + key))
        body.addWidget(self.tabs, 1)
        self.edit_button = button(self.t("family_edit_info"))
        self.delete_button = button(self.t("family_delete_case"), "danger")
        self.tasks_button = button(self.t("task_followups"))
        self.forms_button = button(self.t("word_forms"))
        self.edit_button.clicked.connect(lambda: self.edit_case(self.case))
        self.delete_button.clicked.connect(self.delete_case)
        self.tasks_button.clicked.connect(self.open_tasks)
        self.forms_button.clicked.connect(self.open_forms)
        actions(body, self.tasks_button, self.forms_button)
        actions(body, self.edit_button, self.delete_button)
        split.addWidget(directory)
        split.addWidget(summary)
        split.setStretchFactor(1, 1)
        split.setSizes([280, 720])
        self.update_case()

    def recolor(self, palette):
        self.add_button.setIcon(icon("plus", palette.accent, 17))
        self.open_button.setIcon(icon("people", palette.accent, 17))

    def message(self, text):
        self.notice.setText(text)
        self.notice.setVisible(bool(text))

    def reload(self, selected=None, *, new_case=False):
        selected = selected or (self.case.key if self.case else None)
        self.message("")
        try:
            self.cases = self.store.cases(self.account)
        except (OSError, sqlite3.Error, RuntimeError, ValueError):
            self.loaded = False
            self.cases = ()
            self.message(self.t("family_read_error"))
        else:
            self.loaded = True
        self.add_button.setEnabled(self.loaded and self.account.edits)
        if selected and new_case and self.search.text():
            with QSignalBlocker(self.search):
                self.search.clear()
        self.filter_cases(selected)

    def filter_cases(self, selected=None):
        selected = selected or (self.case.key if self.case else None)
        terms = normalize(self.search.text()).split()

        def matches(case):
            values = " ".join(case.fields.get(key, "") for key in ("full_name", "national_id", "personnel_id"))
            return all(term in normalize(values) for term in terms)

        self.filtered = tuple(case for case in self.cases if matches(case))
        with QSignalBlocker(self.case_table.selectionModel()):
            self.case_table.replace((case.fields["full_name"], case.fields.get("death_date", "")) for case in self.filtered)
            if self.filtered:
                row = next((index for index, case in enumerate(self.filtered) if case.key == selected), 0)
                select_row(self.case_table, row)
        self.update_case()

    def update_case(self, *_):
        self.case = self.case_table.chosen(self.filtered)
        present = self.case is not None
        self.empty.setVisible(not present)
        self.title.setVisible(present)
        self.tabs.setVisible(present)
        self.open_button.setEnabled(present)
        self.edit_button.setVisible(present and self.account.edits)
        self.delete_button.setVisible(present and self.account.deletes)
        self.tasks_button.setVisible(present)
        self.forms_button.setVisible(present and self.account.exports)
        if present:
            self.title.setText(self.case.fields["full_name"])
        show_fields(self.info_form, CASE_FIELDS, self.case.fields if present else {}, self.language)
        for key, panel in self.section_panels.items():
            panel.show_records(self.case.records.get(key, ()) if present else ())

    def open_case(self, *_):
        if self.case is not None:
            self.tabs.setCurrentIndex(0)
            self.tabs.setFocus()

    def open_tasks(self):
        if self.case:
            self.window.open_tasks(TaskSource("family", subject=self.case.key), parent=self)

    def open_forms(self):
        if self.case and self.account.exports:
            from .word_forms_ui import FamilyFormsDialog
            FamilyFormsDialog(self.window, self.case, parent=self).exec()

    def edit_case(self, case=None):
        if not self.loaded or not self.account.edits:
            return

        def persist(values, receipts):
            saved = self.store.save(self.account, values, case.records if case else {}, previous=case)
            self.reload(saved.key, new_case=True)
            self.tabs.setCurrentIndex(0)
            self.window.refresh_workdesk()

        title = self.t("family_edit_info" if case else "family_new")
        FamilyForm(self, title, CASE_FIELDS, case.fields if case else {}, persist).exec()

    def edit_row(self, key, row=None):
        case = self.case
        if case is None or not self.account.edits:
            return
        current = case.records.get(key, [])

        def persist(values, receipts):
            index = len(current) if row is None else row
            if row is not None and "_record_key" in current[row]:
                values["_record_key"] = current[row]["_record_key"]
            updated = [*current[:index], values, *current[index + 1:]]
            records = {**case.records, key: updated}
            saved = self.store.save(self.account, case.fields, records, previous=case, receipts=receipts)
            self.reload(saved.key)
            self.section_panels[key].show_records(saved.records[key], index)
            self.window.refresh_workdesk()

        title = f"{self.t('family_' + key)} · {case.fields['full_name']}"
        FamilyForm(self, title, SECTIONS[key],
                   current[row] if row is not None else {}, persist, payment=key == "payments").exec()

    def delete_case(self):
        if self.case is None or not self.account.deletes:
            return
        if confirm(self, self.t("family_delete_case"), self.t("family_confirm_case")):
            self.change(lambda: self.store.delete(self.account, self.case))

    def delete_row(self, key, row):
        case = self.case
        if case is None or row is None or not self.account.deletes:
            return
        if confirm(self, self.t("delete"), self.t("confirm_remove")):
            records = {section: list(values) for section, values in case.records.items()}
            del records[key][row]
            self.change(lambda: self.store.save(self.account, case.fields, records, previous=case))

    def change(self, persist):
        try:
            persist()
        except FamilyConflictError:
            self.reload()
            self.message(self.t("family_conflict"))
        except (OSError, sqlite3.Error, ValueError):
            self.message(self.t("family_save_error"))
        else:
            self.reload()
            self.window.refresh_workdesk()

    def export_receipt(self, payment):
        if self.case is None or not payment.get("receipt_id") or not self.account.exports:
            return
        filename, _ = QFileDialog.getSaveFileName(self, self.t("family_export_receipt"), payment["receipt_name"])
        if filename and self.window._destination_allowed(Path(filename)):
            try:
                data = self.store.receipt(self.account, self.case, payment["receipt_id"])
                atomic_file(Path(filename), data)
            except (OSError, sqlite3.Error, FamilyConflictError, ValueError):
                self.message(self.t("operation_error"))
            else:
                self.window.notify(self.t("exported"))
