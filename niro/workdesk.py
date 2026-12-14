"""Today’s dashboard for upcoming dates and linked personnel work."""

from dataclasses import dataclass
from collections import Counter
import sqlite3

from PySide6.QtWidgets import QHBoxLayout, QTabWidget, QWidget

from .office import iso_day
from .office_ui import RowsTable, actions
from .pages import _page_layout
from .record_fields import date_from_text
from .task_ui import TaskPanel, edit_task, task_date
from .tasks import TaskSource
from .widgets import ComboBox, button, card, fill_options, icon, label, section_header
from .workbook import normalize


CLOSED = frozenset(map(normalize, ("بسته", "انجام شد", "انجام‌شده", "تکمیل شده", "مختومه", "لغو شده",
                                  "لغو", "انجام شده", "done", "closed", "complete", "completed",
                                  "cancelled", "canceled", "لغوشده")))


@dataclass(frozen=True, slots=True)
class AgendaItem:
    kind: str
    caption: str
    person: str
    due: str
    source: TaskSource | None
    staff_ref: str = ""


def calendar_agenda(window, staff, deadlines, birthdays, scope):
    counts = Counter(token for person in staff for token in person.tokens)

    def item(kind, caption, person, due, reference):
        token = next((token for token in person.tokens if counts[token] == 1), "")
        source = TaskSource(kind, scope, token, reference) if token else None
        name = person.label(window.t("worksheet_row") + " " + window.n(person.row))
        return AgendaItem(kind, caption, name, due, source, person.ref)

    rows = [item(row.kind, row.title, row.person, row.due, row.reference) for row in deadlines]
    for row in birthdays:
        title = window.t("task_source_birthday") + " · " + (row.name or row.person.name)
        if row.relation != "employee":
            title += " · " + window.t("birthday_" + row.relation)
        rows.append(item("birthday", title, row.person, row.due, row.key))
    return tuple(rows)


def family_agenda(cases):
    for case in cases:
        for section, kind, description, date_field in (
            ("requests", "request", "request", "due_date"),
            ("visits", "visit", "visited_person", "follow_up_due"),
        ):
            for record in case.records.get(section, ()):
                if normalize(record.get("status", "")) in CLOSED:
                    continue
                due = date_from_text(record.get(date_field, ""))
                if kind == "visit" and not due.isValid():
                    continue
                yield AgendaItem(kind, " ".join(record.get(description, "").split()),
                                 case.fields["full_name"], iso_day(due) if due.isValid() else "",
                                 TaskSource(kind, subject=case.key, reference=record["_record_key"]))


class WorkdeskPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window, self.t = window, window.t
        self.items = self.filtered = ()
        layout = _page_layout(self)
        self.refresh_button = button(self.t("refresh"))
        self.refresh_button.clicked.connect(self.refresh_all)
        layout.addWidget(section_header(self.t("workdesk"), self.t("workdesk_lead"), self.refresh_button))
        strip = QHBoxLayout()
        self.metrics = {}
        for key in ("workdesk_due", "workdesk_birthdays", "workdesk_family", "workdesk_tasks"):
            frame, area = card()
            value = label("—", "sectionTitle")
            self.metrics[key] = value
            area.addWidget(label(self.t(key), "smallMuted", True))
            area.addWidget(value)
            strip.addWidget(frame, 1)
        layout.addLayout(strip)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        agenda_page, agenda = card()
        self.summary = label("", "smallMuted", True)
        agenda.addWidget(self.summary)
        self.filter = ComboBox()
        fill_options(self.filter, [
            ("all", self.t("workdesk_all")),
            ("due", self.t("workdesk_due")),
            ("birthday", self.t("workdesk_birthdays")),
            ("family", self.t("workdesk_family")),
        ])
        self.open_button = button(self.t("workdesk_open_case"))
        self.create_button = button(self.t("task_from_item"), "primary")
        self.create_button.setVisible(window.account.edits)
        self.open_button.clicked.connect(self.open_case)
        self.create_button.clicked.connect(self.create_task)
        actions(agenda, self.filter, self.open_button, self.create_button)
        self.deadline_table = RowsTable(map(self.t, ("workdesk_source", "task_title", "pick_person", "task_due")))
        self.deadline_table.horizontalHeader().setDefaultSectionSize(155)
        agenda.addWidget(self.deadline_table, 1)
        self.deadline_table.selectionModel().selectionChanged.connect(self.controls)
        self.deadline_table.doubleClicked.connect(self.open_case)
        self.filter.currentIndexChanged.connect(self.present)
        self.tabs.addTab(agenda_page, self.t("workdesk_agenda"))
        task_tab = QWidget()
        tab_body = _page_layout(task_tab)
        self.task_panel = TaskPanel(window)
        tab_body.addWidget(self.task_panel)
        self.tabs.addTab(task_tab, self.t("task_followups"))
        self.controls()

    def recolor(self, palette):
        self.refresh_button.setIcon(icon("attendance", palette.accent, 17))
        self.create_button.setIcon(icon("plus", palette.accent, 17))

    def refresh_all(self):
        self.reload()
        self.window.schedule_reminders()

    def reload(self):
        window = self.window
        if not window.account.sees_sensitive or window.closing:
            return
        error = False
        try:
            cases = window.family_store.cases(window.account)
            family = tuple(family_agenda(cases))
        except (OSError, sqlite3.Error, ValueError, KeyError):
            family = ()
            error = True
        tasks = self.task_panel.reload()
        self.set_items(window.workdesk_calendar, family, tasks)
        if error:
            self.summary.setText(self.t("family_read_error"))

    def set_items(self, calendar, family, tasks):
        self.items = tuple(sorted((*calendar, *family), key=lambda row: (row.due or "9999-12-31", row.kind,
                                                                           normalize(row.person), row.caption)))
        birth = sum(row.kind == "birthday" for row in calendar)
        counts = len(calendar) - birth, birth, len(family), tasks
        for value, count in zip(self.metrics.values(), counts):
            value.setText(self.window.n(count))
        self.present()

    def present(self, *_):
        group = self.filter.currentData()
        self.filtered = tuple(row for row in self.items if group == "all" or group == row.kind
                              or group == "family" and row.kind in ("request", "visit")
                              or group == "due" and row.kind in ("contract", "reminder"))
        self.summary.setText(self.t("workdesk_empty") if not self.filtered else self.t("task_count", number=self.window.n(len(self.filtered))))
        self.deadline_table.replace((self.t("task_source_" + row.kind), row.caption, row.person,
                                     task_date(row.due, self.window.language)) for row in self.filtered)
        self.controls()

    def chosen(self):
        return self.deadline_table.chosen(self.filtered)

    def controls(self, *_):
        item = self.chosen()
        self.open_button.setEnabled(bool(item and (item.source or item.staff_ref)))
        self.create_button.setEnabled(bool(item and item.source and self.window.account.edits))

    def open_case(self, *_):
        item = self.chosen()
        if item and item.source:
            self.window.open_task_source(item.source)
        elif item and item.staff_ref:
            self.window.open_dossier(item.staff_ref)

    def create_task(self):
        item = self.chosen()
        if item and item.source and edit_task(self.window, parent=self, source=item.source, title=item.caption[:200], due=item.due):
            self.reload()
