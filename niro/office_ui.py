"""Native dialogs for personnel dossiers, reminders and workbook maintenance."""

from collections import Counter
from decimal import Decimal, InvalidOperation
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QHBoxLayout, QInputDialog
from .personnel import portraits, consolidate, read_tables, workbook_bytes
from .workbook import normalize, ID_LABELS, TRANSLATED_LABELS
from datetime import datetime, timezone
import json
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QDate, QModelIndex, QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QGridLayout, QHeaderView, QLineEdit, QMessageBox,
    QPlainTextEdit, QSpinBox, QTabWidget, QTableView, QVBoxLayout, QWidget,
)

from .audit import column_names, details, field_changes, message, row_changes
from .birthdays import RELATIONS, RELATIVE_KIND, birth_date_columns, birthday_notices
from .insights import date_label
from .locale import PERSIAN_DIGITS, STRINGS, number, translate
from .office import EVENT_TYPES, Entry, deadline_column, has_file, iso_day, preview_edits, reminders, roster, workbook_issues
from .pages import _scroll
from .profile_widgets import ProfileHeader, StatusBadge
from .record_fields import DateField, date_from_text
from .recovery import can_backup
from .state import atomic_file, namespace
from .widgets import ColumnsDialog, ComboBox, button, card, escaped_tooltip, field, fill_options, icon, label, row_layout, section_header
from .workbook import WorkbookError, update_workbook_cells


def popup(parent, title, width=780, height=600):
    box = QDialog(parent)
    box.setWindowTitle(title)
    box.resize(width, height)
    layout = QVBoxLayout(box)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(9)
    return box, layout


def actions(layout, *buttons):
    row = row_layout(7)
    for item in buttons:
        row.addWidget(item)
    row.addStretch(1)
    layout.addLayout(row)


def form_field(layout, title, control):
    row = row_layout()
    field(row, title, control)
    layout.addLayout(row)
    return control


def confirm(parent, title, message):
    return QMessageBox.question(parent, title, message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes


class _Rows(QAbstractTableModel):
    def __init__(self, headings, parent):
        super().__init__(parent)
        self.headings, self.rows = headings, ()

    def replace(self, rows):
        self.beginResetModel()
        self.rows = tuple(rows)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headings)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole and 0 <= section < len(self.headings):
            return self.headings[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            value = str(self.rows[index.row()][index.column()])
            return escaped_tooltip(value) if role == Qt.ItemDataRole.ToolTipRole else value
        return None


class RowsTable(QTableView):
    def __init__(self, headings):
        super().__init__()
        self.data_model = _Rows(tuple(headings), self)
        self.setModel(self.data_model)
        self.setSelectionBehavior(self.SelectionBehavior.SelectRows)
        self.setSelectionMode(self.SelectionMode.SingleSelection)
        self.setEditTriggers(self.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.setHorizontalScrollMode(self.ScrollMode.ScrollPerPixel)
        self.verticalHeader().hide()
        self.horizontalHeader().setDefaultSectionSize(130)
        self.horizontalHeader().setStretchLastSection(True)

    def replace(self, rows):
        self.data_model.replace(rows)

    def chosen(self, items):
        selected = self.selectionModel().selectedRows()
        return items[selected[0].row()] if selected and selected[0].row() < len(items) else None


class OfficeDialog(QDialog):
    def __init__(self, window, key, size=(850, 650)):
        super().__init__(window)
        self.window = window
        self.language = window.language
        self.t = window.t
        self.view = window.view
        self.scope = namespace(self.view.snapshot) if self.view else ""
        self.account = window.account
        self.office = window.office_store
        self.setWindowTitle(self.t(key))
        self.resize(*size)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(18, 16, 18, 16)
        self.body.setSpacing(9)
        self.content = QVBoxLayout()
        self.body.addLayout(self.content, 1)
        self.banner = label("", "warning", True)
        self.banner.hide()
        self.body.addWidget(self.banner)
        self.close_button = button(self.t("close"))
        self.close_button.clicked.connect(self.reject)
        actions(self.body, self.close_button)
        self.busy = False

    @property
    def actor(self):
        return self.account.name or self.t("local_guest")

    def message(self, text):
        self.banner.setText(text)
        self.banner.setVisible(bool(text))

    def problem(self, key):
        self.message(self.t(key))

    def current(self):
        if self.window.view is self.view:
            return True
        self.problem("source_changed")
        return False

    def reject(self):
        if not self.busy:
            super().reject()

    def run(self, work, done):
        if self.busy:
            return
        self.busy = True
        self.setEnabled(False)
        self.problem("working")

        def ready(value, error):
            self.setEnabled(True)
            self.busy = False
            if error:
                self.message(self.window._reason(error))
            else:
                self.message("")
                done(value)

        self.window.bus.submit(work, ready)

    def num(self, value):
        return number(self.language, value)

    def day_label(self, value):
        day = date_from_text(value)
        return date_label(day, self.language) if day.isValid() else "—"

    def staff_label(self, person):
        return person.label(self.t("worksheet_row") + " " + self.num(person.row))


class OfficePage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.setObjectName("page")
        self.window = window
        t = window.t
        stack = QVBoxLayout(self)
        stack.setContentsMargins(0, 0, 0, 0)
        layout = _scroll(stack)
        layout.addWidget(section_header(t("office"), t("office_lead")))
        self.notice = label("", "chip", True)
        self.notice.hide()
        layout.addWidget(self.notice)
        self.birthday_notice = label("", "chip", True)
        self.birthday_notice.hide()
        layout.addWidget(self.birthday_notice)
        tiles = QGridLayout()
        tiles.setSpacing(12)
        self.actions = {}
        choices = [
            ("dossiers", "people", window.open_dossier), ("reminders", "attendance", window.open_reminders),
            ("birthdays", "attendance", window.open_birthdays),
            ("timekeeping", "attendance", window.open_timekeeping), ("health", "excel", window.open_quality),
            ("query", "search", window.open_phrase),
            ("access", "shield", window.open_access), ("audit", "reports", window.open_audit),
            ("document_search", "search", window.open_document_search),
            ("bank_database", "excel", window.open_database),
            ("import_batch", "excel", window.open_import_batch),
            ("profile_recovery", "shield", window.open_profile_recovery),
        ]
        account = window.account
        visible = ("dossiers", "reminders", "birthdays", "timekeeping", "health", "query",
                   "document_search") if account.sees_sensitive else ("query",)
        if account.controls_source and account.writes_workbook:
            visible = (*visible, "import_batch")
        if account.controls_source:
            visible = (*visible, "bank_database")
        if can_backup(account):
            visible = (*visible, "profile_recovery")
        if account.manages_accounts:
            visible = (*visible, "access")
        if account.reviews_history:
            visible = (*visible, "audit")
        for index, (key, mark, go) in enumerate(item for item in choices if item[0] in visible):
            surface, panel = card()
            panel.addWidget(label(t(key), "sectionTitle", True))
            panel.addWidget(label(t("query_card_lead" if key == "query" else key + "_lead"), "smallMuted", True))
            launch = button(t("open_module"))
            launch.setAccessibleName(t(key))
            launch.clicked.connect(go)
            self.actions[key] = (launch, mark)
            panel.addStretch(1)
            panel.addWidget(launch, 0, Qt.AlignmentFlag.AlignLeading)
            tiles.addWidget(surface, index // 2, index % 2)
        tiles.setColumnStretch(0, 1)
        tiles.setColumnStretch(1, 1)
        layout.addLayout(tiles)
        if account.key:
            exit_session = button(t("signout"))
            exit_session.clicked.connect(window.close)
            password = button(t("password_change"))
            password.clicked.connect(window.open_password)
            actions(layout, label(account.name, "muted", True), password, exit_session)
        layout.addStretch(1)

    def set_connected(self, enabled):
        for name, pair in self.actions.items():
            pair[0].setEnabled(enabled or name in ("access", "audit", "document_search", "profile_recovery", "bank_database"))

    def set_reminders(self, count):
        self.notice.setText(self.window.t("next_deadlines", number=self.window.n(count)))
        self.notice.setVisible(bool(count))

    def set_birthdays(self, count):
        self.birthday_notice.setText(self.window.t("birthdays_count", number=self.window.n(count)))
        self.birthday_notice.setVisible(bool(count and self.window.account.sees_sensitive))

    def recolor(self, palette):
        for button_, mark in self.actions.values():
            button_.setIcon(icon(mark, palette.accent, 17))


class AuditValues:
    def local_time(self, value):
        when = datetime.fromisoformat(value).astimezone()
        clock = when.strftime("%H:%M:%S")
        zone = when.strftime("%z")
        stamp = f"{clock} {zone[:3]}:{zone[3:]}"
        if self.language == "fa":
            stamp = stamp.translate(PERSIAN_DIGITS)
        return self.day_label(when.date().isoformat()) + "  ·  \u2066" + stamp + "\u2069"

    def field_name(self, value):
        if value in STRINGS:
            return self.t(value)
        if self.language == "en":
            return TRANSLATED_LABELS.get(normalize(value), value)
        return value

    def display_value(self, value):
        if value is None:
            return "—"
        if isinstance(value, dict):
            return self.t(value["key"], **{key: self.display_value(val) for key, val in value.items() if key != "key"})
        if isinstance(value, bool):
            return self.t("yes_value" if value else "no_value")
        if isinstance(value, list):
            separator = "، " if self.language == "fa" else ", "
            return separator.join(map(self.display_value, value)) if value else self.t("audit_blank")
        if isinstance(value, int):
            return self.num(value)
        return self.t("audit_blank") if value == "" else str(value)

    def open_full_value(self, index):
        text = index.data()
        if not text:
            return
        box, layout = popup(self, self.t("audit_changes"), 600, 325)
        copy = QPlainTextEdit(text)
        copy.setReadOnly(True)
        layout.addWidget(copy, 1)
        close = button(self.t("close"))
        close.clicked.connect(box.accept)
        actions(layout, close)
        box.exec()


class DossierDialog(OfficeDialog, AuditValues):
    def __init__(self, window, selected=None):
        super().__init__(window, "dossiers", (1090, 735))
        try:
            self.account = self.office.require_access()
        except WorkbookError:
            from dataclasses import replace
            self.account = replace(window.account, enabled=False)
            self.problem("access_denied")
        self.people = roster(self.view) if self.account.sees_sensitive else ()
        self.by_ref = {staff.ref: staff for staff in self.people}
        self.relative_token_counts = Counter(token for person in self.people for token in person.tokens)
        self.focus_column = ""
        self.entries = self.history = ()
        self.person = ComboBox()
        self.person.setAccessibleName(self.t("pick_person"))
        initial = self.people[:300]
        if selected in self.by_ref and self.by_ref[selected] not in initial:
            initial = (self.by_ref[selected], *initial)
        fill_options(self.person, ((item.ref, self.staff_label(item)) for item in initial), selected)
        self.person.setSizeAdjustPolicy(ComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.search = QLineEdit()
        self.search.setPlaceholderText(self.tr2("جست‌وجوی نام یا کد پرسنلی", "Find a name or personnel ID"))
        self.search.setAccessibleName(self.search.placeholderText())
        self.search.returnPressed.connect(self.search_people)
        self.search.setClearButtonEnabled(True)
        find = button(self.tr2("جست‌وجو", "Find"))
        find.clicked.connect(self.search_people)
        row = row_layout()
        row.addWidget(self.search, 2)
        row.addWidget(find)
        row.addWidget(self.person, 3)
        self.content.addLayout(row)
        self.person_count = label("", "smallMuted", True)
        self.content.addWidget(self.person_count)
        self.show_person_count(len(self.people))
        self.header = ProfileHeader(window)
        self.photo = self.header.photo
        self.content.addWidget(self.header)
        self.batch = button(self.tr2("پوشهٔ عکس‌ها", "Photo folder"))
        self.batch.clicked.connect(lambda: self.import_photos())
        self.individual = button(self.t("photo_individual"))
        self.individual.clicked.connect(lambda: self.import_photos(True))
        for control in (self.batch, self.individual):
            control.setVisible(self.account.edits)
        self.tasks_button = button(self.t("task_followups"))
        self.forms_button = button(self.t("word_forms"))
        self.tasks_button.setEnabled(False)
        self.forms_button.setEnabled(False)
        self.tasks_button.clicked.connect(self.open_tasks)
        self.forms_button.clicked.connect(self.open_forms)
        self.forms_button.setVisible(self.account.exports)
        tools = row_layout()
        for control, symbol in ((self.tasks_button, "attendance"), (self.forms_button, "reports"),
                                (self.individual, "people"), (self.batch, "briefcase")):
            control.setIcon(icon(symbol, window.colors.text, 17))
            tools.addWidget(control)
        tools.addStretch(1)
        self.summary = label("", "smallMuted", True)
        tools.addWidget(self.summary)
        self.content.addLayout(tools)
        self.tabs = QTabWidget()
        self.fields = RowsTable(map(self.t, ("value_name", "data_value")))
        self.timeline = RowsTable([*map(self.t, ("form_date", "field_kind", "field_title", "expiry", "attachment")),
                                   self.tr2("مبلغ / مقدار", "Amount / value"),
                                   self.tr2("محل / وضعیت", "Location / status"), self.t("field_note")])
        self.documents = RowsTable(map(self.t, ("field_title", "attachment", "form_date", "expiry", "field_kind", "field_note")))
        self.contracts = RowsTable(map(self.t, ("field_title", "form_date", "expiry", "status", "attachment", "field_note")))
        self.record_tabs = {self.timeline: "", self.documents: "document", self.contracts: "contract"}
        self.tabs.addTab(self.timeline, self.t("timeline"))
        self.tabs.addTab(self.documents, self.tr2("مدارک و پیوست‌ها", "Documents and files"))
        self.tabs.addTab(self.contracts, self.tr2("قراردادها", "Contracts"))
        self.tabs.addTab(self.fields, self.t("contact_sheet"))
        self.build_relative_tab()
        if self.account.reviews_history:
            self.build_changes_tab()
        for table in (*self.record_tabs, self.fields):
            table.setAccessibleName(self.tabs.tabText(self.tabs.indexOf(table)))
            table.setShowGrid(False)
            table.verticalHeader().setDefaultSectionSize(40)
        self.fields.setColumnWidth(0, 255)
        self.documents.setColumnWidth(0, 205)
        self.documents.setColumnWidth(1, 200)
        self.contracts.setColumnWidth(0, 205)
        self.kinds = StatusBadge(self.timeline, 1, window)
        self.contract_status = StatusBadge(self.contracts, 3, window)
        self.timeline.setColumnWidth(2, 222)
        self.timeline.setColumnWidth(4, 174)
        self.timeline.setColumnWidth(6, 152)
        self.timeline.setColumnWidth(0, 112)
        self.timeline.setColumnWidth(3, 112)
        self.timeline.setColumnWidth(1, 112)

        self.category = ComboBox()
        self.category.setAccessibleName(self.t("field_kind"))
        fill_options(self.category, [("", self.tr2("همهٔ سوابق", "All records"))]
                     + [(k, self.t("event_" + k)) for k in EVENT_TYPES if k != "family"])
        self.category.currentIndexChanged.connect(self.filter_entries)
        self.record_search = QLineEdit()
        self.record_search.setClearButtonEnabled(True)
        self.record_search.setPlaceholderText(self.tr2("جست‌وجو در سوابق و مدارک…", "Search records and files…"))
        self.record_search.setAccessibleName(self.record_search.placeholderText())
        self.record_search.textChanged.connect(self.filter_entries)
        self.record_count = label("", "smallMuted", True)
        row = row_layout()
        row.addWidget(self.category)
        row.addWidget(self.record_search, 1)
        row.addWidget(self.record_count)
        self.content.addLayout(row)
        self.content.addWidget(self.tabs, 1)
        self.add_entry = button(self.tr2("افزودن سابقه", "Add record"), "primary")
        self.edit_entry = button(self.t("edit"))
        self.delete_entry = button(self.t("delete"), "danger")
        self.copy_attachment = button(self.t("save_attachment"))
        self.event_task_button = button(self.t("task_from_item"))
        self.event_task_button.clicked.connect(self.open_event_task)
        actions(self.content, self.add_entry, self.edit_entry, self.delete_entry, self.copy_attachment, self.event_task_button)
        for control in self.findChildren(type(find)):
            control.setAutoDefault(False)
        self.person.currentIndexChanged.connect(self.refresh)
        for table in self.record_tabs:
            table.selectionModel().selectionChanged.connect(self.selection)
            table.doubleClicked.connect(lambda: self.edit(self.chosen_entry()))
        self.add_entry.clicked.connect(lambda: self.edit(None))
        self.edit_entry.clicked.connect(lambda: self.edit(self.chosen_entry()))
        self.delete_entry.clicked.connect(self.remove)
        self.copy_attachment.clicked.connect(self.download)
        self.tabs.currentChanged.connect(self.update_tab_actions)
        self.update_tab_actions()
        if self.account.sees_sensitive:
            QTimer.singleShot(0, self.refresh)
        else:
            self.search.setEnabled(False)
            find.setEnabled(False)

    def tr2(self, fa, en):
        return fa if self.language == "fa" else en

    def build_changes_tab(self):
        self.changes_tab = QWidget()
        body = QVBoxLayout(self.changes_tab)
        self.changes = RowsTable(map(self.t, ("audit_time", "login_name", "field_kind", "audit_field",
                                             "audit_before", "audit_after")))
        self.changes.setAccessibleName(self.t("audit"))
        self.changes.setColumnWidth(0, 225)
        self.changes.setColumnWidth(2, 185)
        self.changes.setShowGrid(False)
        self.changes.verticalHeader().setDefaultSectionSize(36)
        self.changes.doubleClicked.connect(self.open_full_value)
        body.addWidget(label(self.tr2("فقط تغییرات قابل تطبیق در همین بانک نمایش داده می‌شود.",
                                     "Only changes linked to this person in the current bank are shown."), "smallMuted", True))
        body.addWidget(self.changes, 1)
        self.older = button(self.t("audit_older"))
        self.older.setEnabled(False)
        self.older.clicked.connect(lambda: self.load_changes(self.before))
        latest = button(self.t("audit_latest"))
        latest.clicked.connect(lambda: self.load_changes())
        self.change_count = label("", "smallMuted")
        actions(body, latest, self.older, self.change_count)
        self.tabs.addTab(self.changes_tab, self.t("audit"))

    def load_changes(self, before=None):
        person = self.selected()
        if (not self.account.reviews_history or not person or self.busy
                or self.tabs.currentWidget() is not self.changes_tab or not self.current()):
            return
        tokens = frozenset(self.relative_tokens(person))
        labels = frozenset(" · ".join(filter(None, (person.name, code))) for code in person.codes)
        self.older.setEnabled(False)
        self.changes.replace(())
        self.change_count.setText("")

        def present(result):
            rows, self.before = result
            self.changes.replace((self.local_time(when), actor, self.t(operation) if operation in STRINGS else operation,
                                  self.field_name(field), self.display_value(previous), self.display_value(value))
                                 for when, actor, operation, field, previous, value in rows)
            self.older.setEnabled(self.before is not None)
            self.change_count.setText(self.t("task_count", number=self.num(len(rows))))

        self.run(lambda: self.office.profile_changes(self.scope, tokens, labels, before=before), present)

    def chosen_entry(self):
        active = self.tabs.currentWidget()
        return active.chosen(self.entries) if active in self.record_tabs else None

    def build_relative_tab(self):
        self.relatives = ()
        self.relative_tab = QWidget()
        body = QVBoxLayout(self.relative_tab)
        self.relative_table = RowsTable(map(self.t, ("birthday_person_name", "birthday_relation", "birthday_birth_date")))
        body.addWidget(self.relative_table, 1)
        self.relative_add = button(self.tr2("افزودن عضو", "Add relative"), "primary")
        self.relative_edit = button(self.t("edit"))
        self.relative_remove = button(self.t("delete"), "danger")
        for control in (self.relative_add, self.relative_edit, self.relative_remove):
            control.setEnabled(False)
        actions(body, self.relative_add, self.relative_edit, self.relative_remove)
        self.relative_table.selectionModel().selectionChanged.connect(self.relative_selection)
        self.relative_add.clicked.connect(lambda: self.edit_relative(None))
        self.relative_edit.clicked.connect(lambda: self.edit_relative(self.relative_table.chosen(self.relatives)))
        self.relative_table.doubleClicked.connect(lambda: self.edit_relative(self.relative_table.chosen(self.relatives)))
        self.relative_remove.clicked.connect(self.remove_relative)
        self.tabs.addTab(self.relative_tab, self.t("birthday_relatives"))

    def update_tab_actions(self):
        active = self.tabs.currentWidget()
        records = active in self.record_tabs
        self.add_entry.setText({self.documents: self.tr2("افزودن مدرک", "Add document"),
                                self.contracts: self.tr2("افزودن قرارداد", "Add contract")}.get(
                                    active, self.tr2("افزودن سابقه", "Add record")))
        self.category.setVisible(active is self.timeline)
        self.record_search.setVisible(records)
        self.record_count.setVisible(records)
        for control in (self.add_entry, self.edit_entry, self.event_task_button):
            control.setVisible(records and self.account.edits)
        self.copy_attachment.setVisible(records and self.account.exports)
        self.delete_entry.setVisible(records and self.account.deletes)
        self.filter_entries()
        self.load_changes()

    def relative_selection(self):
        person = self.selected()
        entry = self.relative_table.chosen(self.relatives)
        self.relative_add.setEnabled(bool(person and self.relative_tokens(person) and self.account.edits))
        self.relative_edit.setEnabled(bool(entry and self.account.edits))
        self.relative_remove.setEnabled(bool(entry and self.account.deletes))

    def relative_tokens(self, person):
        return tuple(token for token in person.tokens if self.relative_token_counts[token] == 1)

    def show_relatives(self, entries):
        self.relatives = tuple(entry for entry in entries if entry.data.get("relation") in RELATIONS)
        self.relative_table.replace((entry.data.get("name", ""), self.t("birthday_" + entry.data["relation"]),
                                     entry.data.get("birth_date") or self.day_label(entry.day))
                                    for entry in self.relatives)
        self.relative_selection()

    def edit_relative(self, old):
        person = self.selected()
        tokens = self.relative_tokens(person) if person else ()
        if not (tokens and self.account.edits and not self.busy and self.current()):
            return
        values = old.data if old else {}
        box, layout = popup(self, self.t("birthday_relatives"), 520, 285)
        name = form_field(layout, self.t("birthday_person_name"), QLineEdit(values.get("name", "")))
        name.setObjectName("birthday_name")
        name.setMaxLength(200)
        relation = form_field(layout, self.t("birthday_relation"), ComboBox())
        relation.setObjectName("birthday_relation")
        fill_options(relation, ((key, self.t("birthday_" + key)) for key in RELATIONS), values.get("relation"))
        birthday = form_field(layout, self.t("birthday_birth_date"),
                              DateField(values.get("birth_date") or (old.day if old else ""), self.language))
        birthday.input.setObjectName("birthday_date")
        notice = label("", "warning", True)
        layout.addWidget(notice)
        save = button(self.t("save"), "primary")
        save.setObjectName("birthday_save")
        cancel = button(self.t("cancel"))
        cancel.clicked.connect(box.reject)
        actions(layout, save, cancel)

        def validate():
            day = date_from_text(birthday.text())
            if not name.text().strip() or not day.isValid() or day > QDate.currentDate():
                notice.setText(self.t("birthday_invalid"))
                return
            box.accept()

        save.clicked.connect(validate)
        name.setFocus()
        if box.exec() != QDialog.DialogCode.Accepted or not self.current():
            return
        raw = birthday.text().strip()
        data = {"name": name.text().strip(), "relation": relation.currentData(), "birth_date": raw}
        day = iso_day(date_from_text(raw))
        entry = (Entry(RELATIVE_KIND, old.subject, day, data, old.key) if old
                 else Entry(RELATIVE_KIND, tokens[0], day, data))
        subjects = {entry.subject: self.staff_label(person)}
        self.run(lambda: self.office.save(self.scope, (entry,), self.actor, "birthday_relative_saved",
                                          subjects=subjects), self.changed)

    def remove_relative(self):
        person = self.selected()
        entry = self.relative_table.chosen(self.relatives)
        if (person and entry and self.account.deletes and not self.busy and self.current()
                and confirm(self, self.t("delete"), self.t("confirm_remove"))):
            subject = self.staff_label(person)
            self.run(lambda: self.office.remove(self.scope, entry, self.actor, "birthday_relative_removed",
                                                subject=subject), self.changed)

    def selected(self):
        return self.by_ref.get(self.person.currentData())

    def selection(self):
        item = self.chosen_entry()
        self.edit_entry.setEnabled(bool(item and self.account.edits))
        self.delete_entry.setEnabled(bool(item and self.account.deletes))
        self.copy_attachment.setEnabled(bool(item and has_file(item) and self.account.exports))
        person = self.selected()
        self.tasks_button.setEnabled(bool(person and self.relative_tokens(person)))
        self.forms_button.setEnabled(bool(person))
        self.event_task_button.setEnabled(bool(item and person and self.relative_tokens(person) and self.account.edits))

    def open_tasks(self):
        from .tasks import TaskSource
        person = self.selected()
        tokens = self.relative_tokens(person) if person else ()
        if tokens and self.current():
            self.window.open_tasks(TaskSource("employee", self.scope, tokens[0]), parent=self)

    def open_forms(self):
        from .word_forms_ui import PersonnelFormsDialog
        person = self.selected()
        if person and self.account.exports and self.current():
            PersonnelFormsDialog(self.window, person, parent=self).exec()

    def open_event_task(self):
        from .task_ui import edit_task
        from .tasks import TaskSource
        person = self.selected()
        entry = self.chosen_entry()
        tokens = self.relative_tokens(person) if person else ()
        if not (tokens and entry and self.account.edits and self.current()):
            return
        kind = "contract" if entry.data["type"] == "contract" else "reminder"
        source = TaskSource(kind, self.scope, tokens[0], entry.key)
        due = date_from_text(entry.data.get("due", ""))
        if edit_task(self.window, parent=self, source=source, title=entry.data["title"][:200],
                     due=iso_day(due) if due.isValid() else ""):
            self.window.refresh_workdesk()

    def refresh(self):
        if self.busy:
            return
        person = self.selected()
        self.entries = self.history = ()
        self.header.set_person(None, (), "—")
        self.fields.replace(())
        if self.account.reviews_history:
            self.changes.replace(())
            self.change_count.clear()
            self.older.setEnabled(False)
        self.message("")
        self.show_relatives(())
        self.filter_entries()
        self.add_entry.setEnabled(False)
        self.individual.setEnabled(False)
        self.tasks_button.setEnabled(False)
        self.forms_button.setEnabled(False)
        self.relative_add.setEnabled(False)
        if not person:
            self.header.set_person(None, (), self.tr2("نتیجه‌ای یافت نشد", "No matches"))
            return
        tokens = self.relative_tokens(person)
        self.run(lambda: self.office.open_profile(self.scope, tokens, self.actor), self.show_entries)

    def show_entries(self, result):
        self.history, image, relatives = result
        person = self.selected()
        columns = self.view.snapshot.columns
        self.header.set_person(person, columns, self.staff_label(person))
        visible_fields = [(col, value) for col, value in zip(columns, person.values) if value or col.key == self.focus_column]
        self.fields.replace((col.title(self.language), value or self.t("missing_value")) for col, value in visible_fields)
        for index, (column, _) in enumerate(visible_fields):
            if self.focus_column == column.key:
                self.fields.selectRow(index)
                self.fields.scrollTo(self.fields.model().index(index, 0))
                break
        linked = bool(self.relative_tokens(person))
        self.add_entry.setEnabled(linked and self.account.edits)
        self.individual.setEnabled(linked and self.account.edits)
        if not linked:
            self.problem("unmatched_staff")
        self.show_relatives(relatives)
        if image:
            pix = QPixmap()
            if pix.loadFromData(image):
                self.photo.setPixmap(pix.scaled(self.photo.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation))
        self.filter_entries()
        self.selection()
        self.load_changes()

    def search_people(self):
        query = normalize(self.search.text())
        matches = [(p.ref, self.staff_label(p)) for p in self.people
                   if query in normalize(self.staff_label(p))]
        fill_options(self.person, matches[:300], self.person.currentData())
        self.show_person_count(len(matches))
        self.refresh()

    def show_person_count(self, count):
        self.person_count.setVisible(count > self.person.count())
        self.person_count.setText(self.t("bank_person_results", count=self.num(count)))

    def import_photos(self, single=False):
        if not self.current() or not self.account.edits:
            return
        if single:
            from .photos import photo_extensions
            patterns = " ".join("*" + suffix for suffix in sorted(photo_extensions()))
            path, _ = QFileDialog.getOpenFileName(self, self.t("photo_individual"), "",
                                                   self.t("photo_files", patterns=patterns))
            if not path or not self.selected() or not self.relative_tokens(self.selected()):
                return
            matches, skipped = [(self.selected(), Path(path))], []
        else:
            folder = QFileDialog.getExistingDirectory(self, self.batch.text())
            if not folder:
                return
            matches, skipped = portraits(self.people, folder)
            prompt = self.tr2(f"{len(matches)} عکس یکتا ثبت یا جایگزین شود؟\nبدون تطبیق یا تکراری {len(skipped)}",
                              f"Save or replace {len(matches)} unique photos?\nUnmatched or duplicate files {len(skipped)}")
            if not confirm(self, self.tr2("تطبیق عکس‌ها", "Match photos"), prompt + "\n" + "\n".join(skipped[:8])):
                return
        today = iso_day(QDate.currentDate())

        def save():
            from .photos import portrait_bytes
            saved = 0
            for person, path in matches:
                pixels = portrait_bytes(path)
                tokens = self.relative_tokens(person)
                if pixels is None or not tokens:
                    skipped.append(path.name)
                    continue
                item = Entry("photo", tokens[0], today, {"file": path.name}, "portrait")
                self.office.save(self.scope, (item,), self.actor, "dossier_saved", attachment=pixels,
                                 subjects={item.subject: self.staff_label(person)})
                saved += 1
            return saved

        def done(saved):
            QMessageBox.information(self, self.t("photo_individual"),
                                    self.t("photo_results", saved=self.num(saved), skipped=self.num(len(skipped)))
                                    + ("\n" + "\n".join(skipped[:5]) if skipped else ""))
            self.refresh()

        self.run(save, done)

    def filter_entries(self):
        active = self.tabs.currentWidget()
        query = normalize(self.record_search.text())
        today = QDate.currentDate()
        documents = [e for e in self.history if e.data["type"] == "document" or has_file(e)]
        contracts = [e for e in self.history if e.data["type"] == "contract"]
        visits = Counter(self.day_label(e.day)[:4] for e in self.history if e.data["type"] == "stay")
        loans = sum(int(e.data["amount"]) for e in self.history if e.data["type"] == "loan")
        years = ", ".join(f"{year} ({self.num(count)})" for year, count in visits.items())
        self.summary.setText("   ·   ".join(filter(None, (
            self.tr2("وام (ریال) ", "Loans (IRR) ") + self.num(loans) if loans else "",
            self.tr2("اقامت ", "Stays ") + years if years else "",
        ))))
        self.summary.setVisible(bool(self.summary.text()))
        for table, count in ((self.timeline, len(self.history)), (self.documents, len(documents)),
                             (self.contracts, len(contracts))):
            self.tabs.setTabText(self.tabs.indexOf(table), table.accessibleName() + "  " + self.num(count))
        if active not in self.record_tabs:
            return
        if active is self.timeline:
            kind = self.category.currentData()
            records = [e for e in self.history if not kind or e.data["type"] == kind]
        else:
            records = documents if active is self.documents else contracts
        self.entries = tuple(e for e in records if not query or query in normalize(" ".join(
            [self.t("event_" + e.data["type"]), e.day, *map(str, e.data.values())])))
        self.record_count.setText(self.t("task_count", number=self.num(len(self.entries))) if self.entries else
                                  self.tr2("موردی برای نمایش نیست", "No matching records"))

        def cells(entry):
            data = entry.data
            title, day, kind = data["title"], self.day_label(entry.day), self.t("event_" + data["type"])
            due, notes = self.day_label(data.get("due", "")), data.get("notes", "")
            filename = (data.get("file") or self.t("attachment")) if has_file(entry) else "—"
            if active is self.documents:
                return title, filename, day, due, kind, notes
            if active is self.contracts:
                deadline = date_from_text(data.get("due", ""))
                status = "—"
                if deadline.isValid():
                    delta = today.daysTo(deadline)
                    if delta < 0:
                        status = self.t("overdue")
                    elif delta == 0:
                        status = self.tr2("امروز", "Today")
                    else:
                        status = self.num(delta) + self.tr2(" روز مانده", " days left")
                return title, day, due, status, filename, notes
            return (day, kind, title, due, filename, " × ".join(filter(None, (data.get("amount"),
                    data.get("factor")))), data.get("place", ""), notes)

        if active is self.timeline:
            self.timeline.setColumnHidden(5, not any(e.data.get("amount") for e in self.entries))
            self.timeline.setColumnHidden(6, not any(e.data.get("place") for e in self.entries))
            self.kinds.tones = tuple({"contract": "info", "document": "ok"}.get(e.data["type"], "") for e in self.entries)
        elif active is self.contracts:
            self.contract_status.tones = tuple(("warning" if e.data["due"] <= iso_day(today) else "ok")
                                               if e.data.get("due") else "" for e in self.entries)
        active.replace(cells(entry) for entry in self.entries)
        self.selection()

    def edit(self, old):
        person = self.selected()
        tokens = self.relative_tokens(person) if person else ()
        if not self.account.edits or not tokens or not self.current():
            return
        old_values = old.data if old else {}
        box, layout = popup(self, self.t("dossiers"), 530, 550)
        title = form_field(layout, self.t("field_title"), QLineEdit(old_values.get("title", "")))
        kind = ComboBox()
        preferred = self.record_tabs.get(self.tabs.currentWidget()) or self.category.currentData()
        fill_options(kind, ((key, self.t("event_" + key)) for key in EVENT_TYPES
                            if key not in ("family", "score") or old_values.get("type") == key),
                     old_values.get("type", preferred))
        form_field(layout, self.t("field_kind"), kind)
        day = form_field(layout, self.t("form_date"), DateField(old.day if old else iso_day(QDate.currentDate()), self.language))
        due = form_field(layout, self.t("expiry"), DateField(old_values.get("due", ""), self.language))
        place = QLineEdit(old_values.get("place", ""))
        amount = QLineEdit(old_values.get("amount", ""))
        factor = QLineEdit(old_values.get("factor", "1") or "1")
        amount.setPlaceholderText(self.tr2("مبلغ وام به ریال / مقدار شاخص", "Loan in rials / recorded value"))
        factor.setPlaceholderText(self.tr2("ضریب مثبت یا منفی", "Positive or negative factor"))
        actions(layout, place, amount, factor)

        def adapt():
            key = kind.currentData()
            hint = {"stay": self.tr2("شهر و هتل", "City and hotel"),
                    "family": self.tr2("نسبت و تماس", "Relationship and contact"),
                    "housing": self.tr2("شخصی / سازمانی / ندارد", "Owned / organizational / none"),
                    "project": self.tr2("نام پروژه و وضعیت", "Project name and status")}.get(key)
            place.setPlaceholderText(hint or "")
            place.setVisible(bool(hint))
            amount.setVisible(key in ("score", "loan"))
            factor.setVisible(key == "score")
            title.setPlaceholderText({"family": self.tr2("نام عضو خانواده", "Family member name")}.get(key, ""))

        kind.currentIndexChanged.connect(adapt)
        adapt()
        notes = QPlainTextEdit(old_values.get("notes", ""))
        layout.addWidget(label(self.t("field_note"), "smallMuted"))
        layout.addWidget(notes, 1)
        attachment = label(old_values.get("file", ""), "muted", True)
        pick = button(self.t("attach_file"))
        actions(layout, pick, attachment)
        chosen = None

        def attach():
            nonlocal chosen
            filename, _ = QFileDialog.getOpenFileName(box, self.t("attach_file"))
            if filename:
                chosen = Path(filename)
                attachment.setText(chosen.name)

        pick.clicked.connect(attach)
        notice = label("", "warning", True)
        layout.addWidget(notice)
        save = button(self.t("save"), "primary")
        cancel = button(self.t("cancel"))
        actions(layout, save, cancel)
        cancel.clicked.connect(box.reject)
        request = None

        def check():
            nonlocal request
            name, start, deadline = title.text().strip(), date_from_text(day.text()), date_from_text(due.text())
            if not name or not start.isValid() or due.text().strip() and not deadline.isValid():
                notice.setText(self.t("event_input_error"))
                return
            data = {"title": name, "type": kind.currentData(), "notes": notes.toPlainText(),
                    "due": iso_day(deadline) if deadline.isValid() else "", "file": attachment.text()}
            if data["type"] in ("score", "loan"):
                try:
                    for key, control in [("amount", amount), ("factor", factor)]:
                        if key == "factor" and data["type"] == "loan":
                            continue
                        value = normalize(control.text()).replace("٫", ".")
                        if len(value) > 18 or not value.lstrip("-").replace(".", "", 1).isdigit():
                            raise ValueError
                        num = Decimal(value)
                        if data["type"] == "loan" and (num < 0 or num != int(num)):
                            raise ValueError
                        data[key] = str(int(num)) if data["type"] == "loan" else str(num)
                except (ValueError, InvalidOperation):
                    notice.setText(self.tr2("مبلغ صحیح و غیرمنفی یا مقدار و ضریب عددی وارد کنید",
                                            "Enter a nonnegative whole amount or a numeric value and factor."))
                    return
            if data["type"] in ("family", "stay", "housing", "project"):
                data["place"] = place.text().strip()
            request = Entry("profile", old.subject, iso_day(start), data, old.key) if old else Entry(
                "profile", tokens[0], iso_day(start), data)
            box.accept()

        save.clicked.connect(check)
        if box.exec() == box.DialogCode.Accepted and self.current():
            subjects = {request.subject: self.staff_label(person)}

            def persist():
                content = chosen.read_bytes() if chosen else None
                self.office.save(self.scope, (request,), self.actor, "dossier_saved", attachment=content, subjects=subjects)

            self.run(persist, self.changed)

    def remove(self):
        entry = self.chosen_entry()
        person = self.selected()
        if entry and person and self.account.deletes and self.current() and confirm(self, self.t("delete"), self.t("confirm_remove")):
            subject = self.staff_label(person)
            self.run(lambda: self.office.remove(self.scope, entry, self.actor, "dossier_removed", subject=subject), self.changed)

    def download(self):
        entry = self.chosen_entry()
        if not entry or not self.account.exports or not has_file(entry) or not self.current():
            return
        name = Path(entry.data.get("file") or "attachment").name
        path, _ = QFileDialog.getSaveFileName(self, self.t("save_attachment"), name)
        if path and self.window._destination_allowed(Path(path)):
            def export():
                atomic_file(Path(path), self.office.attachment(self.scope, entry))

            log = details(field_changes(name, {}, {"save_copy": Path(path).name}), location="dossiers")
            self.run(self.window.with_audit(export, "attachment_saved", self.view, log),
                     lambda _: self.window.notify(self.t("exported")))

    def changed(self, result):
        self.refresh()
        self.window.schedule_reminders()


def reminder_settings(window, view):
    columns = view.snapshot.columns
    name = "office/reminders/" + namespace(view.snapshot) + window._session_suffix()
    try:
        values = json.loads(window.settings.value(name, "{}", str))
        lead = min(3660, max(0, int(values.get("lead", 60))))
        dates = set(values.get("dates", [col.key for col in columns if deadline_column(col)]))
        fields = set(values.get("required", [col.key for col in columns if col.identity and "ملی" not in col.label and "national" not in col.key]))
        required_files = {"document", "contract"}.intersection(values.get("required_files", ()))
    except (ValueError, AttributeError, TypeError):
        lead, dates, fields, required_files = 60, {col.key for col in columns if deadline_column(col)}, set(), set()
    return name, lead, dates, fields, required_files


def reminder_title(window, item):
    if not item.missing_file:
        return item.title
    kind = window.t("event_" + item.missing_file)
    return f"فایل {kind} ثبت نشده" if window.language == "fa" else f"{kind} file missing"


class ReminderDialog(OfficeDialog):
    def __init__(self, window):
        super().__init__(window, "reminders")
        self.setting, lead, self.dates, self.required, files = reminder_settings(window, self.view)
        self.lead = QSpinBox()
        self.lead.setRange(0, 3660)
        self.lead.setValue(lead)
        form_field(self.content, self.t("lead_days"), self.lead)
        dates = button(self.t("deadline_fields"))
        required = button(self.t("required_fields"))
        refresh = button(self.t("refresh"), "primary")
        actions(self.content, dates, required, refresh)
        self.files = {key: QCheckBox(self.t("event_" + key)) for key in ("document", "contract")}
        for key, check in self.files.items():
            check.setChecked(key in files)
            check.clicked.connect(self.refresh)
        prompt = ("هشدار برای نبود دست‌کم یک فایل از هر نوع انتخابی در پرونده" if self.language == "fa" else
                  "Flag profiles without at least one file of each selected type")
        actions(self.content, label(prompt, "muted", True), *self.files.values())
        self.table = RowsTable(map(self.t, ("pick_person", "field_title", "expiry", "status")))
        self.content.addWidget(self.table, 1)
        dates.clicked.connect(lambda: self.choose("deadline_fields"))
        required.clicked.connect(lambda: self.choose("required_fields"))
        refresh.clicked.connect(self.refresh)
        self.lead.editingFinished.connect(self.refresh)
        self.table.doubleClicked.connect(self.dossier)
        self.items = ()
        QTimer.singleShot(0, self.refresh)

    def choose(self, key):
        cols = self.view.snapshot.columns
        is_deadline = key == "deadline_fields"
        dialog = ColumnsDialog(self, self.language, cols, self.dates if is_deadline else self.required,
                               title=self.t(key), search_placeholder=self.t("search_columns"))
        if dialog.exec() == dialog.DialogCode.Accepted:
            if is_deadline:
                self.dates = dialog.keys()
            else:
                self.required = dialog.keys()
            self.refresh()

    def refresh(self):
        if self.busy or not self.current():
            return
        lead, dates, required = self.lead.value(), frozenset(self.dates), frozenset(self.required)
        files = frozenset(kind for kind, check in self.files.items() if check.isChecked())
        if (lead, dates, required, files) != reminder_settings(self.window, self.view)[1:]:
            self.window.settings.setValue(self.setting, json.dumps({"lead": lead, "dates": sorted(dates),
                                                                    "required": sorted(required), "required_files": sorted(files)}))
            self.window.schedule_reminders()
        today = QDate.currentDate()
        self.run(lambda: reminders(self.view, roster(self.view), self.office.entries(self.scope, "profile"),
                                   today, lead, dates, required, files), lambda values: self.present(values, today))

    def present(self, values, today):
        self.items = values
        self.table.replace((self.staff_label(item.person), reminder_title(self.window, item), self.day_label(item.due),
                            self.t("missing_value" if not item.due else "overdue" if item.due < iso_day(today) else "upcoming"))
                           for item in values)
        self.window.reminder_count = len(values)
        self.window.office_page.set_reminders(len(values))

    def dossier(self):
        selected = self.table.chosen(self.items)
        if selected and self.current():
            dialog = DossierDialog(self.window, selected.person.ref)
            if selected.column:
                dialog.focus_column = selected.column
                dialog.tabs.setCurrentWidget(dialog.fields)
            elif selected.missing_file:
                dialog.tabs.setCurrentWidget(dialog.contracts if selected.missing_file == "contract" else dialog.documents)
            dialog.exec()
            self.refresh()


def birthday_settings(window, view):
    key = "office/birthday-lead/" + namespace(view.snapshot) + window._session_suffix()
    return key, min(30, max(0, window.settings.value(key, 2, int)))


def birthday_when(window, days):
    if days == 0:
        return window.t("birthday_today")
    if days == 1:
        return window.t("birthday_tomorrow")
    return window.t("birthday_in_days", number=window.n(days))


class BirthdaysDialog(OfficeDialog):
    def __init__(self, window):
        super().__init__(window, "birthdays")
        self.setting, lead = birthday_settings(window, self.view)
        self.items = ()
        self.lead = QSpinBox()
        self.lead.setRange(0, 30)
        self.lead.setValue(lead)
        form_field(self.content, self.t("birthday_lead_days"), self.lead)
        if not birth_date_columns(self.view):
            self.content.addWidget(label(self.t("birthday_no_column"), "muted", True))
        self.summary = label("", "smallMuted", True)
        self.content.addWidget(self.summary)
        self.table = RowsTable(map(self.t, ("birthday_person_name", "birthday_relation", "pick_person",
                                           "birthday_due", "birthday_when")))
        self.content.addWidget(self.table, 1)
        refresh = button(self.t("refresh"))
        actions(self.content, refresh)
        refresh.clicked.connect(self.refresh)
        self.lead.editingFinished.connect(self.refresh)
        self.table.doubleClicked.connect(self.dossier)
        QTimer.singleShot(0, self.refresh)

    def refresh(self):
        if self.busy or not self.current():
            return
        lead = self.lead.value()
        if lead != birthday_settings(self.window, self.view)[1]:
            self.window.settings.setValue(self.setting, lead)
            self.window.schedule_reminders()
        today = QDate.currentDate()
        self.run(lambda: birthday_notices(self.view, self.office.entries(self.scope, RELATIVE_KIND), today, lead),
                 self.present)

    def present(self, items):
        self.items = items
        self.summary.setText(self.t("birthdays_count", number=self.num(len(items))) if items else self.t("birthdays_empty"))
        self.table.replace((item.name, self.t("birthday_" + item.relation), self.staff_label(item.person),
                            self.day_label(item.due), birthday_when(self.window, item.days_left)) for item in items)

    def dossier(self):
        selected = self.table.chosen(self.items)
        if selected and self.current():
            dialog = DossierDialog(self.window, selected.person.ref)
            if selected.relation != "employee":
                dialog.tabs.setCurrentWidget(dialog.relative_tab)
            dialog.exec()


class QualityDialog(OfficeDialog):
    def __init__(self, window):
        super().__init__(window, "health")
        self.total = label("", "chip", True)
        self.content.addWidget(self.total)
        self.table = RowsTable(map(self.t, ("worksheet_row", "field_kind", "value_name", "data_value")))
        self.content.addWidget(self.table, 1)
        preview = button(self.t("batch_edit"))
        backup = button(self.t("dated_backups"))
        merge = button("ادغام چند اکسل")
        merge.setEnabled(self.account.controls_source and self.account.exports)
        merge.clicked.connect(self.merge_books)
        actions(self.content, preview, backup, merge)
        preview.setEnabled(self.account.writes_workbook)
        backup.setEnabled(self.account.controls_source and self.account.exports and not self.view.snapshot.bank_scope)
        preview.clicked.connect(self.batch)
        backup.clicked.connect(self.backups)
        QTimer.singleShot(0, self.refresh)

    def merge_books(self):
        if not (self.account.controls_source and self.account.exports and self.current()):
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "انتخاب حداقل دو بانک • شیت پیش‌فرض هر فایل", "", "*.xlsx *.xlsm")
        if len(paths) >= 2:
            self.run(lambda: read_tables(paths), self.review_books)

    def review_books(self, result):
        headers, records = result
        ids = [title for key, title in headers.items() if key in ID_LABELS]
        if not ids:
            self.message("ستون کد ملی یا کد پرسنلی پیدا نشد. ادغام با نام مجاز نیست.")
            return
        key, ok = QInputDialog.getItem(self, "ادغام بانک‌ها",
                                       "شناسه مشترک • ردیف‌های بدون شناسه جدا می‌مانند", ids, 0, False)
        if not ok:
            return

        def decide(code, previous, base, source, row):
            box, layout = popup(self, f"شناسه تکراری • {code}")
            layout.addWidget(label(f"قبلی: {previous}\nجدید: {source}", "muted", True))
            table = RowsTable(["ستون", "قبلی", "جدید"])
            table.replace((title, base.get(k, ""), row.get(k, "")) for k, title in headers.items()
                          if base.get(k) or row.get(k))
            layout.addWidget(table)
            options = ComboBox()
            fill_options(options, [("both", "نگهداری هر دو"), ("skip", "حذف جدید از خروجی"),
                                   ("replace", "جایگزینی کامل قبلی"), ("merge", "فقط تکمیل خانه‌های خالی قبلی")])
            layout.addWidget(options)
            apply = button("ادامه", "primary")
            cancel = button("لغو ادغام")
            actions(layout, apply, cancel)
            apply.clicked.connect(box.accept)
            cancel.clicked.connect(box.reject)
            if box.exec():
                return options.currentData()

        merged = consolidate(records, normalize(key), decide)
        if not merged or not self.current():
            return
        missing = sum(not row.get(normalize(key), "").strip() for _, row in merged)
        if not confirm(self, "ذخیره بانک جدید",
                       f"{len(merged)} ردیف • بدون شناسه: {missing}\n"
                       "فقط مقادیر اکسل ذخیره می‌شوند. فرمول‌ها، تغییرات محلی و سوابق پرونده منتقل نمی‌شوند."):
            return
        filename, _ = QFileDialog.getSaveFileName(self, "بانک جدید", "merged.xlsx", "*.xlsx")
        if not filename:
            return
        path = Path(filename).with_suffix(".xlsx")
        if path.exists() or not self.window._destination_allowed(path):
            self.message("نام فایل تازه‌ای انتخاب کنید")
            return

        def save():
            data = workbook_bytes(headers, merged)
            with path.open("xb") as output:
                output.write(data)

        def done(_):
            if confirm(self, "ذخیره شد", "بانک جدید باز شود؟"):
                self.accept()
                self.window._apply_workbook_choice("open", path)

        self.run(self.window.with_audit(save, "attachment_saved", self.view, path.name), done)

    def refresh(self):
        self.run(lambda: workbook_issues(self.view), self.show_issues)

    def show_issues(self, values):
        self.table.replace((self.num(row), self.t(kind), col, value) for row, kind, col, value in values)
        self.total.setText(self.t("issues_count", count=self.num(len(values)), pending=self.num(self.view.pending)))

    def batch(self):
        if not self.account.writes_workbook or not self.current():
            return
        edit = BatchDialog(self.window)
        edit.exec()
        if self.window.view is not self.view:
            self.view = self.window.view
            if self.view:
                self.refresh()

    def backups(self):
        if self.account.controls_source and self.account.exports and not self.view.snapshot.bank_scope:
            RecoveryDialog(self.window).exec()


class BatchDialog(OfficeDialog):
    def __init__(self, window):
        super().__init__(window, "batch_edit")
        columns = self.view.snapshot.columns
        self.column = ComboBox()
        fill_options(self.column, ((col.key, col.title(self.language)) for col in columns
                                  if not self.view.snapshot.bank_scope or not col.identity))
        form_field(self.content, self.t("value_name"), self.column)
        pair = row_layout()
        self.find = QLineEdit()
        self.replace = QLineEdit()
        field(pair, self.t("batch_find"), self.find)
        field(pair, self.t("batch_replace"), self.replace)
        self.content.addLayout(pair)
        self.trim = QCheckBox(self.t("batch_trim"))
        self.content.addWidget(self.trim)
        self.table = RowsTable(map(self.t, ("worksheet_row", "batch_find", "batch_replace")))
        self.content.addWidget(self.table, 1)
        preview = button(self.t("preview_edits"))
        self.save = button(self.t("batch_commit"), "primary")
        self.save.setEnabled(False)
        actions(self.content, preview, self.save)
        self.pending = ()
        preview.clicked.connect(self.preview)
        self.save.clicked.connect(self.commit)
        for signal in (self.column.currentIndexChanged, self.find.textChanged, self.replace.textChanged, self.trim.toggled):
            signal.connect(self.clear)

    def clear(self):
        self.pending = ()
        self.table.replace(())
        self.save.setEnabled(False)
        self.find.setEnabled(not self.trim.isChecked())
        self.replace.setEnabled(not self.trim.isChecked())

    def preview(self):
        if not self.current():
            return
        key, find, replacement, trim = self.column.currentData(), self.find.text(), self.replace.text(), self.trim.isChecked()
        self.run(lambda: preview_edits(self.view.snapshot, key, find, replacement, trim=trim), self.present)

    def present(self, values):
        self.pending = values
        self.table.replace((self.num(row), old, new) for row, old, new in values)
        self.message(self.t("batch_count", count=self.num(len(values))))
        self.save.setEnabled(bool(values and self.account.writes_workbook))

    def commit(self):
        if not self.pending or not self.account.writes_workbook or not self.current():
            return
        if not confirm(self, self.t("batch_edit"), self.t("batch_count", count=self.num(len(self.pending)))):
            return
        column = self.column.currentData()
        edits = {row: {column: replacement} for row, before, replacement in self.pending}
        snapshot = self.view.snapshot
        actor = self.actor

        def write():
            if snapshot.bank_scope:
                return self.window.bank.bulk_edit(snapshot.revision, edits, actor)
            if not self.account.deletes:
                position = next(index for index, field in enumerate(snapshot.columns) if field.key == column)
                for row in snapshot.rows:
                    changed = edits.get(row.number)
                    if changed and not row.formulas and not changed[column].strip() and not any(
                            value.strip() for index, value in enumerate(row.values) if index != position):
                        raise WorkbookError("access_denied")
            updated = update_workbook_cells(snapshot, edits, lambda payload: self.window.store.backup(snapshot.path, payload))
            return self.window.store.view(updated)

        self.busy = True
        self.setEnabled(False)

        def saved(view):
            self.busy = False
            self.window._apply(view)
            self.accept()

        def failed(error):
            self.busy = False
            self.setEnabled(True)
            self.message(error)

        columns = snapshot.columns
        names = column_names(columns)
        original = {row.number: row.values for row in snapshot.rows if row.number in edits}

        def log(result):
            changes = []
            for row in result.snapshot.rows:
                if row.number in original:
                    changes.extend(row_changes(columns, original[row.number], row.values, row.number, names=names))
            return details(changes, location="scope_excel", note=message("audit_written_rows", count=len(edits)))

        work = write if snapshot.bank_scope else self.window.with_audit(write, "batch_saved", self.view, log)
        self.window._run_write(work, saved, failed, expected=self.view)


class RecoveryDialog(OfficeDialog):
    def __init__(self, window):
        super().__init__(window, "dated_backups", (580, 440))
        self.path = self.view.snapshot.path
        self.versions = window.store.versions(self.path)
        self.table = RowsTable((self.t("form_date"),))
        self.table.replace((datetime.strptime(value, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
                            .astimezone().isoformat(sep=" ", timespec="seconds"),) for value in self.versions)
        self.content.addWidget(self.table, 1)
        choose = button(self.t("save_copy"), "primary")
        choose.setEnabled(bool(self.versions))
        actions(self.content, choose)
        choose.clicked.connect(self.copy)

    def copy(self):
        version = self.table.chosen(self.versions)
        if not version or not (self.account.controls_source and self.account.exports):
            return
        path, _ = QFileDialog.getSaveFileName(self, self.t("save_copy"), self.path.stem + "-recovery.xlsx", "Excel (*.xlsx)")
        destination = self.window._extension(Path(path), ".xlsx") if path else None
        if destination and self.window._destination_allowed(destination):
            def copy():
                self.window.store.copy_version(self.path, version, destination)

            log = details(field_changes(self.path.name, {}, {"save_copy": destination.name}),
                          location="dated_backups", note=version)
            self.run(self.window.with_audit(copy, "logged_recovery", self.view, log),
                     lambda _: self.window.notify(self.t("recovery_saved")))
