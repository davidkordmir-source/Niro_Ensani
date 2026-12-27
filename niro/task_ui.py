"""Forms and tables for personnel follow-up tasks."""

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QDialog, QLineEdit, QPlainTextEdit, QVBoxLayout, QWidget
import sqlite3

from .insights import date_label
from .office import iso_day
from .office_ui import RowsTable, actions, form_field, popup
from .record_fields import DateField, date_from_text
from .widgets import ComboBox, button, fill_options, label
from .workbook import WorkbookError


OPEN_STATUSES = ("open", "in_progress")
STATUSES = (*OPEN_STATUSES, "done", "cancelled")


def task_date(value, language):
    date = date_from_text(value)
    return date_label(date, language) if date.isValid() else "—"


def edit_task(window, *, parent=None, task=None, source=None, title="", due=""):
    t = window.t
    store, account = window.task_store, window.account
    if not account.sees_sensitive:
        return None
    try:
        if task is None and source is not None and source.reference:
            task = store.lookup(account, source)
        assignees = store.assignees(account) if account.edits else ()
    except (WorkbookError, OSError, sqlite3.Error) as error:
        window.notify(window._reason(error))
        return None
    if task is None and not account.edits:
        return None
    box, layout = popup(parent or window, t("task_edit" if task else "task_new"), 660, 540)
    name = form_field(layout, t("task_title"), QLineEdit(task.title if task else title))
    name.setObjectName("task_title")
    assignee = ComboBox()
    assignee.setObjectName("task_assignee")
    choices = [("", t("task_unassigned")), *((item.key, item.name) for item in assignees)]
    if task and task.assignee and not any(key == task.assignee for key, _ in choices):
        accounts = {item.key: item.name for item in window.access.accounts()}
        choices.append((task.assignee, accounts.get(task.assignee, t("task_unknown_assignee"))))
    fill_options(assignee, choices, task.assignee if task else "")
    form_field(layout, t("task_assignee"), assignee)
    date = form_field(layout, t("task_due"), DateField(task.due if task else due, window.language))
    date.input.setObjectName("task_due")
    status = ComboBox()
    status.setObjectName("task_status")
    fill_options(status, ((key, t("task_status_" + key)) for key in STATUSES), task.status if task else "open")
    if task:
        form_field(layout, t("task_status"), status)
    instructions = QPlainTextEdit(task.notes if task else "")
    instructions.setObjectName("task_notes")
    layout.addWidget(label(t("task_notes")))
    layout.addWidget(instructions, 1)
    outcome = QPlainTextEdit(task.outcome if task else "")
    outcome.setObjectName("task_outcome")
    if task:
        layout.addWidget(label(t("task_outcome")))
        layout.addWidget(outcome, 1)
    note = label("", "warning", True)
    note.hide()
    layout.addWidget(note)
    close = button(t("cancel" if account.edits else "close"))
    close.clicked.connect(box.reject)
    save = button(t("save"), "primary")
    save.setObjectName("task_save")
    if account.edits:
        actions(layout, save, close)
    else:
        actions(layout, close)
        name.setReadOnly(True)
        date.setReadOnly(True)
        instructions.setReadOnly(True)
        outcome.setReadOnly(True)
        assignee.setEnabled(False)
        status.setEnabled(False)

    result = None

    def warn(text):
        note.setText(text)
        note.show()

    def persist():
        nonlocal result
        deadline = date_from_text(date.text())
        if not name.text().strip() or date.text().strip() and not deadline.isValid():
            warn(t("task_invalid_date_title"))
            return
        values = dict(title=name.text(), assignee=assignee.currentData(), due=iso_day(deadline) if deadline.isValid() else "",
                      notes=instructions.toPlainText())
        try:
            if task:
                result = store.save(account, task, status=status.currentData(), outcome=outcome.toPlainText(), **values)
            else:
                result = store.create(account, source=source, **values)
        except (WorkbookError, OSError, sqlite3.Error) as error:
            warn(window._reason(error))
        else:
            box.accept()

    save.clicked.connect(persist)
    name.setFocus()
    box.exec()
    return result


class TaskPanel(QWidget):
    def __init__(self, window, source=None):
        super().__init__()
        self.window, self.source = window, source
        self.t, self.account = window.t, window.account
        self.rows = self.active = ()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.status = ComboBox()
        fill_options(self.status, [("active", self.t("task_active")), ("all", self.t("task_all"))]
                     + [(key, self.t("task_status_" + key)) for key in STATUSES], "active")
        self.add_button = button(self.t("task_new"), "primary")
        self.edit_button = button(self.t("task_edit" if self.account.edits else "task_view"))
        self.source_button = button(self.t("workdesk_open_case"))
        self.source_button.setVisible(source is None)
        self.add_button.setVisible(self.account.edits)
        self.add_button.setEnabled(self.account.edits)
        self.message = label("", "smallMuted", True)
        actions(layout, self.status, self.add_button, self.edit_button, self.source_button)
        layout.addWidget(self.message)
        self.table = RowsTable(map(self.t, ("task_title", "task_status", "task_due", "task_assignee", "workdesk_source")))
        self.table.horizontalHeader().setDefaultSectionSize(154)
        layout.addWidget(self.table, 1)
        self.table.selectionModel().selectionChanged.connect(self.update_controls)
        self.status.currentIndexChanged.connect(self.reload)
        self.add_button.clicked.connect(self.add)
        self.edit_button.clicked.connect(self.edit)
        self.source_button.clicked.connect(self.open_case)
        self.table.doubleClicked.connect(self.edit)
        self.update_controls()

    def reload(self, *_):
        try:
            tasks = self.window.task_store.list(self.account, source=self.source)
            names = {item.key: item.name for item in self.window.access.accounts()}
        except (WorkbookError, OSError, sqlite3.Error) as error:
            self.rows = self.active = ()
            self.message.setText(self.window._reason(error))
            self.table.replace(())
            self.update_controls()
            return 0
        self.active = tuple(row for row in tasks if row.status in OPEN_STATUSES)
        state = self.status.currentData()
        self.rows = tuple(row for row in tasks
                          if state == "all" or state == row.status or state == "active" and row.status in OPEN_STATUSES)
        self.table.replace((row.title, self.t("task_status_" + row.status), task_date(row.due, self.window.language),
                            names.get(row.assignee, self.t("task_unknown_assignee" if row.assignee else "task_unassigned")),
                            self.t("task_source_" + row.source.kind)) for row in self.rows)
        self.message.setText(self.t("task_empty") if not self.rows else self.t("task_count", number=self.window.n(len(self.rows))))
        self.update_controls()
        return len(self.active)

    def update_controls(self, *_):
        task = self.table.chosen(self.rows)
        self.edit_button.setEnabled(task is not None)
        self.source_button.setEnabled(bool(task and task.source.subject))

    def add(self):
        if edit_task(self.window, parent=self, source=self.source):
            self.status.setCurrentIndex(self.status.findData("active"))
            self.window.refresh_workdesk()
            self.reload()

    def edit(self, *_):
        task = self.table.chosen(self.rows)
        if task and edit_task(self.window, parent=self, task=task):
            self.window.refresh_workdesk()
            self.reload()

    def open_case(self):
        task = self.table.chosen(self.rows)
        if task:
            self.window.open_task_source(task.source)


class TasksDialog(QDialog):
    def __init__(self, window, source, parent=None):
        super().__init__(parent or window)
        self.setWindowTitle(window.t("task_followups"))
        self.resize(900, 600)
        layout = QVBoxLayout(self)
        panel = TaskPanel(window, source)
        layout.addWidget(panel, 1)
        close = button(window.t("close"))
        close.clicked.connect(self.reject)
        actions(layout, close)
        panel.reload()
