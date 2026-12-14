"""Native dialogs for personnel dossiers, reminders and workbook maintenance."""

from collections import Counter
from decimal import Decimal, InvalidOperation
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QHBoxLayout, QInputDialog
from .personnel import portraits, consolidate, read_tables, workbook_bytes
from .workbook import normalize, ID_LABELS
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
from .locale import number, translate
from .office import EVENT_TYPES, Entry, deadline_column, iso_day, preview_edits, reminders, roster, workbook_issues
from .pages import _scroll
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


class DossierDialog(OfficeDialog):
    def __init__(self, window, selected=None):
        super().__init__(window, "dossiers")
        self.people = roster(self.view)
        self.by_ref = {staff.ref: staff for staff in self.people}
        self.relative_token_counts = Counter(token for person in self.people for token in person.tokens)
        self.entries = ()
        self.person = ComboBox()
        initial = self.people[:300]
        if selected in self.by_ref and self.by_ref[selected] not in initial:
            initial = (self.by_ref[selected], *initial)
        fill_options(self.person, ((item.ref, self.staff_label(item)) for item in initial), selected)
        self.person.setSizeAdjustPolicy(ComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.resize(1060, 740)
        header = QHBoxLayout()
        header.setDirection(QHBoxLayout.Direction.LeftToRight)
        self.photo = label("عکس", "muted")
        self.photo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.photo.setFixedSize(104, 120)
        header.addWidget(self.photo)
        controls = QVBoxLayout()
        header.addLayout(controls, 1)
        self.content.addLayout(header)
        self.search = QLineEdit()
        self.search.setPlaceholderText("جست‌وجوی نام یا کد پرسنلی")
        self.search.returnPressed.connect(self.search_people)
        self.search.setClearButtonEnabled(True)
        find = button("جست‌وجو")
        find.clicked.connect(self.search_people)
        batch = button("پوشه عکس‌ها")
        batch.clicked.connect(lambda: self.import_photos())
        individual = button(self.t("photo_individual"))
        individual.clicked.connect(lambda: self.import_photos(True))
        for control in (batch, individual):
            control.setEnabled(self.account.edits)
        actions(controls, self.search, find, batch, individual)
        form_field(controls, self.t("pick_person"), self.person)
        self.person_count = label("", "smallMuted", True)
        controls.addWidget(self.person_count)
        self.show_person_count(len(self.people))
        self.tasks_button = button(self.t("task_followups"))
        self.forms_button = button(self.t("word_forms"))
        self.tasks_button.setEnabled(False)
        self.forms_button.setEnabled(False)
        self.tasks_button.clicked.connect(self.open_tasks)
        self.forms_button.clicked.connect(self.open_forms)
        self.forms_button.setVisible(self.account.exports)
        actions(controls, self.tasks_button, self.forms_button)
        self.history = ()
        self.summary = label("", "chip", True)
        self.content.addWidget(self.summary)
        self.category = ComboBox()
        fill_options(self.category, [("", "همه سوابق")] + [(k, self.t("event_" + k)) for k in EVENT_TYPES if k != "family"])
        self.category.currentIndexChanged.connect(self.filter_entries)
        actions(self.content, self.category)
        self.fields = RowsTable(map(self.t, ("value_name", "data_value")))
        self.timeline = RowsTable([*map(self.t, ("form_date", "field_kind", "field_title", "expiry", "attachment")),
                                   "مبلغ / مقدار × ضریب", "محل / تماس / وضعیت", self.t("field_note")])
        self.tabs = QTabWidget()
        self.tabs.addTab(self.timeline, self.t("timeline"))
        self.tabs.addTab(self.fields, self.t("contact_sheet"))
        self.build_relative_tab()
        self.content.addWidget(self.tabs, 1)
        self.add_entry = button(self.t("add"), "primary")
        self.edit_entry = button(self.t("edit"))
        self.delete_entry = button(self.t("delete"), "danger")
        self.copy_attachment = button(self.t("save_attachment"))
        actions(self.content, self.add_entry, self.edit_entry, self.delete_entry, self.copy_attachment)
        self.event_task_button = button(self.t("task_from_item"))
        self.event_task_button.setVisible(self.account.edits)
        self.event_task_button.clicked.connect(self.open_event_task)
        actions(self.content, self.event_task_button)
        for control in self.findChildren(type(find)):
            control.setAutoDefault(False)
        self.person.currentIndexChanged.connect(self.refresh)
        self.timeline.selectionModel().selectionChanged.connect(self.selection)
        self.add_entry.clicked.connect(lambda: self.edit(None))
        self.edit_entry.clicked.connect(lambda: self.edit(self.timeline.chosen(self.entries)))
        self.timeline.doubleClicked.connect(lambda: self.edit(self.timeline.chosen(self.entries)))
        self.delete_entry.clicked.connect(self.remove)
        self.copy_attachment.clicked.connect(self.download)
        self.tabs.currentChanged.connect(self.update_tab_actions)
        QTimer.singleShot(0, self.refresh)

    def build_relative_tab(self):
        self.relatives = ()
        self.relative_tab = QWidget()
        body = QVBoxLayout(self.relative_tab)
        self.relative_table = RowsTable(map(self.t, ("birthday_person_name", "birthday_relation", "birthday_birth_date")))
        body.addWidget(self.relative_table, 1)
        self.relative_add = button(self.t("add"), "primary")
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
        timeline = self.tabs.currentWidget() is self.timeline
        for control in (self.category, self.add_entry, self.edit_entry, self.delete_entry, self.copy_attachment):
            control.setVisible(timeline)
        self.event_task_button.setVisible(timeline and self.account.edits)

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
        item = self.timeline.chosen(self.entries)
        self.edit_entry.setEnabled(bool(item and self.account.edits))
        self.delete_entry.setEnabled(bool(item and self.account.edits))
        self.copy_attachment.setEnabled(bool(item and item.data.get("file") and self.account.exports))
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
        entry = self.timeline.chosen(self.entries)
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
        person = self.selected()
        self.entries = ()
        self.photo.clear()
        self.history = ()
        self.message("")
        self.show_relatives(())
        self.filter_entries()
        values = zip(self.view.snapshot.columns, person.values) if person else ()
        self.fields.replace((col.title(self.language), value) for col, value in values if value)
        self.add_entry.setEnabled(bool(person and person.tokens and self.account.edits))
        self.selection()
        if person and not person.tokens:
            self.problem("unmatched_staff")
        elif person:
            def load():
                tokens = set(person.tokens)
                photos = self.office.entries(self.scope, "photo", tokens)
                image = self.office.attachment(self.scope, photos[0]) if len(photos) == 1 else None
                history = self.office.entries(self.scope, "profile", tokens)
                relatives = self.office.entries(self.scope, RELATIVE_KIND, set(self.relative_tokens(person)))
                return history, image, relatives

            self.run(load, self.show_entries)

    def show_entries(self, result):
        self.history, image, relatives = result
        self.show_relatives(relatives)
        if image:
            pix = QPixmap()
            if pix.loadFromData(image):
                self.photo.setPixmap(pix.scaled(self.photo.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation))
        self.filter_entries()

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
            folder = QFileDialog.getExistingDirectory(self, "پوشه عکس‌ها")
            if not folder:
                return
            matches, skipped = portraits(self.people, folder)
            if not confirm(self, "تطبیق عکس‌ها",
                           f"{len(matches)} عکس یکتا ثبت یا جایگزین شود؟\n"
                           f"بدون تطبیق یا تکراری: {len(skipped)}\n" + "\n".join(skipped[:8])):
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
        kind = self.category.currentData()
        self.entries = tuple(e for e in self.history if not kind or e.data["type"] == kind)
        visits = Counter(self.day_label(e.day)[:4] for e in self.history if e.data["type"] == "stay")
        loans = sum(int(e.data["amount"]) for e in self.history if e.data["type"] == "loan")
        score = sum(Decimal(e.data["amount"]) * Decimal(e.data["factor"])
                    for e in self.history if e.data["type"] == "score")
        years = "، ".join(f"{year} ({count})" for year, count in visits.items())
        self.summary.setText(f"وام دریافتی (ریال): {loans:,}   •   امتیاز: {score:f}   •   دفعات رفاهی به تفکیک سال: {years or '۰'}")
        self.timeline.replace((self.day_label(e.day), self.t("event_" + e.data["type"]), e.data["title"],
                               self.day_label(e.data.get("due", "")), e.data.get("file", ""),
                               " × ".join(filter(None, (e.data.get("amount"), e.data.get("factor")))),
                               e.data.get("place", ""), e.data.get("notes", "")) for e in self.entries)
        self.selection()

    def edit(self, old):
        person = self.selected()
        if not self.account.edits or not person or not person.tokens or not self.current():
            return
        old_values = old.data if old else {}
        box, layout = popup(self, self.t("dossiers"), 530, 550)
        title = form_field(layout, self.t("field_title"), QLineEdit(old_values.get("title", "")))
        kind = ComboBox()
        fill_options(kind, ((key, self.t("event_" + key)) for key in EVENT_TYPES
                            if key != "family" or old_values.get("type") == "family"),
                     old_values.get("type", self.category.currentData()))
        form_field(layout, self.t("field_kind"), kind)
        day = form_field(layout, self.t("form_date"), DateField(old.day if old else iso_day(QDate.currentDate()), self.language))
        due = form_field(layout, self.t("expiry"), DateField(old_values.get("due", ""), self.language))
        place = QLineEdit(old_values.get("place", ""))
        amount = QLineEdit(old_values.get("amount", ""))
        factor = QLineEdit(old_values.get("factor", "1") or "1")
        amount.setPlaceholderText("مبلغ وام به ریال / مقدار شاخص")
        factor.setPlaceholderText("ضریب مثبت یا منفی")
        actions(layout, place, amount, factor)

        def adapt():
            key = kind.currentData()
            hint = {"stay": "شهر و هتل", "family": "نسبت و تماس", "housing": "شخصی / سازمانی / ندارد",
                    "project": "نام پروژه و وضعیت"}.get(key)
            place.setPlaceholderText(hint or "")
            place.setVisible(bool(hint))
            amount.setVisible(key in ("score", "loan"))
            factor.setVisible(key == "score")
            title.setPlaceholderText({"score": "شاخص مانند ساعت اضافه‌کار یا مأموریت",
                                      "family": "نام عضو خانواده"}.get(key, ""))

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
                    notice.setText("مبلغ صحیح و غیرمنفی یا مقدار و ضریب عددی وارد کنید")
                    return
            if data["type"] in ("family", "stay", "housing", "project"):
                data["place"] = place.text().strip()
            request = Entry("profile", old.subject, iso_day(start), data, old.key) if old else Entry(
                "profile", person.tokens[0], iso_day(start), data)
            box.accept()

        save.clicked.connect(check)
        if box.exec() == box.DialogCode.Accepted and self.current():
            subjects = {request.subject: self.staff_label(person)}

            def persist():
                content = chosen.read_bytes() if chosen else None
                self.office.save(self.scope, (request,), self.actor, "dossier_saved", attachment=content, subjects=subjects)

            self.run(persist, self.changed)

    def remove(self):
        entry = self.timeline.chosen(self.entries)
        person = self.selected()
        if entry and person and self.account.edits and self.current() and confirm(self, self.t("delete"), self.t("confirm_remove")):
            subject = self.staff_label(person)
            self.run(lambda: self.office.remove(self.scope, entry, self.actor, "dossier_removed", subject=subject), self.changed)

    def download(self):
        entry = self.timeline.chosen(self.entries)
        if not entry or not self.account.exports or not entry.data.get("file"):
            return
        path, _ = QFileDialog.getSaveFileName(self, self.t("save_attachment"), entry.data["file"])
        if path and self.window._destination_allowed(Path(path)):
            def export():
                atomic_file(Path(path), self.office.attachment(self.scope, entry))

            log = details(field_changes(entry.data["file"], {}, {"save_copy": Path(path).name}), location="dossiers")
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
    except (ValueError, AttributeError, TypeError):
        lead, dates, fields = 30, {col.key for col in columns if deadline_column(col)}, set()
    return name, lead, dates, fields


class ReminderDialog(OfficeDialog):
    def __init__(self, window):
        super().__init__(window, "reminders")
        self.setting, lead, self.dates, self.required = reminder_settings(window, self.view)
        self.lead = QSpinBox()
        self.lead.setRange(0, 3660)
        self.lead.setValue(lead)
        form_field(self.content, self.t("lead_days"), self.lead)
        dates = button(self.t("deadline_fields"))
        required = button(self.t("required_fields"))
        refresh = button(self.t("refresh"), "primary")
        actions(self.content, dates, required, refresh)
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
        self.window.settings.setValue(self.setting, json.dumps({"lead": lead, "dates": sorted(dates), "required": sorted(required)}))
        today = QDate.currentDate()
        self.run(lambda: reminders(self.view, roster(self.view), self.office.entries(self.scope, "profile"),
                                   today, lead, dates, required), lambda values: self.present(values, today))

    def present(self, values, today):
        self.items = values
        self.table.replace((self.staff_label(item.person), item.title, self.day_label(item.due),
                            self.t("missing_value" if not item.due else "overdue" if item.due < iso_day(today) else "upcoming"))
                           for item in values)
        self.window.reminder_count = len(values)
        self.window.office_page.set_reminders(len(values))

    def dossier(self):
        selected = self.table.chosen(self.items)
        if selected and self.current():
            DossierDialog(self.window, selected.person.ref).exec()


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
