"""Today’s dashboard for upcoming dates and linked personnel work."""

from dataclasses import dataclass
from collections import Counter
import sqlite3

from PySide6.QtCore import QDate, QTimer
from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QLineEdit, QTabWidget, QWidget

from .office import iso_day, roster
from .office_ui import DossierDialog, RowsTable, reminder_title
from .profile_widgets import AlertTile, StatusBadge
from .state import namespace
from .pages import _page_layout
from .record_fields import date_from_text
from .task_ui import TaskPanel, edit_task, task_date
from .tasks import TaskSource
from .widgets import ComboBox, button, card, fill_options, icon, label, section_header
from .workbook import WorkbookError, normalize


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
    scope: str = ""
    missing_file: str = ""
    column: str = ""
    relative: bool = False
    task_id: str = ""


def calendar_agenda(window, staff, deadlines, birthdays, scope):
    counts = Counter(token for person in staff for token in person.tokens)

    def item(kind, caption, person, due, reference, **extra):
        token = next((token for token in person.tokens if counts[token] == 1), "")
        source = TaskSource(kind, scope, token, reference) if token else None
        name = person.label(window.t("worksheet_row") + " " + window.n(person.row))
        return AgendaItem(kind, caption, name, due, source, person.ref, scope, **extra)

    rows = [item(row.kind, reminder_title(window, row), row.person, row.due, row.reference,
                 missing_file=row.missing_file, column=row.column) for row in deadlines]
    for row in birthdays:
        title = window.t("task_source_birthday") + " · " + (row.name or row.person.name)
        if row.relation != "employee":
            title += " · " + window.t("birthday_" + row.relation)
        rows.append(item("birthday", title, row.person, row.due, row.key, relative=row.relation != "employee"))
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


def overdue_agenda(tasks, today):
    """Only tasks returned by the account-scoped TaskStore can reach this list."""
    cutoff = iso_day(today)
    for task in tasks:
        if task.status in ("open", "in_progress") and task.due and task.due < cutoff:
            yield AgendaItem("overdue_task", task.title, task.assignee, task.due, task.source, task_id=task.id)


def matches(row, group):
    if group == "all":
        return True
    if group == "family":
        return row.kind in ("request", "visit")
    if group == "due":
        return row.kind in ("contract", "reminder") and bool(row.due)
    if group == "missing":
        return row.kind == "reminder" and not row.due
    return group == row.kind


class WorkdeskPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window, self.t = window, window.t
        self.items = self.filtered = ()
        self.setObjectName("page")
        layout = _page_layout(self)
        self.refresh_button = button(self.t("refresh"))
        self.refresh_button.clicked.connect(self.refresh_all)
        self.settings = button(self.tr2("تنظیم هشدارها", "Alert settings"))
        self.settings.clicked.connect(window.open_reminders)
        self.birthday_button = button(self.t("birthdays"))
        self.birthday_button.clicked.connect(window.open_birthdays)
        title = QHBoxLayout()
        title.addWidget(section_header(self.t("workdesk"), self.t("workdesk_lead")), 1)
        title.addWidget(self.settings)
        title.addWidget(self.birthday_button)
        title.addWidget(self.refresh_button)
        layout.addLayout(title)
        strip = QHBoxLayout()
        strip.setSpacing(12)
        self.groups = {
            "overdue_task": (self.tr2("کارهای عقب‌افتاده", "Overdue tasks"), "departure"),
            "due": (self.t("workdesk_due"), "attendance"),
            "missing": (self.tr2("نقص پرونده", "Missing items"), "briefcase"),
            "birthday": (self.t("workdesk_birthdays"), "people"),
            "family": (self.t("workdesk_family"), "check"),
        }
        self.metrics = {}
        for group, (title, symbol) in self.groups.items():
            tile = AlertTile(title, symbol, window.colors)
            tile.clicked.connect(lambda checked, key=group: self.select_group(key if checked else "all"))
            strip.addWidget(tile, 1)
            self.metrics[group] = tile
        layout.addLayout(strip)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        agenda_page, agenda = card()
        self.summary = label("", "smallMuted", True)
        self.filter = ComboBox()
        self.filter.setAccessibleName(self.t("workdesk_source"))
        fill_options(self.filter, [("all", self.t("workdesk_all")),
                                   *((key, title) for key, (title, _) in self.groups.items())])
        self.period = ComboBox()
        self.period.setAccessibleName(self.t("task_due"))
        fill_options(self.period, [
            ("all", self.tr2("همهٔ تاریخ‌ها", "All dates")),
            ("late", self.t("overdue")),
            ("today", self.tr2("امروز", "Today")),
            ("week", self.tr2("۷ روز آینده", "Next 7 days")),
            ("month", self.tr2("۳۰ روز آینده", "Next 30 days")),
        ])
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText(self.tr2("جست‌وجو در هشدارها…", "Search alerts…"))
        self.search.setAccessibleName(self.search.placeholderText())
        filters = QHBoxLayout()
        filters.addWidget(self.filter)
        filters.addWidget(self.period)
        filters.addWidget(self.search, 1)
        agenda.addLayout(filters)
        self.open_button = button(self.t("workdesk_open_case"))
        self.create_button = button(self.t("task_from_item"), "primary")
        self.create_button.setVisible(window.account.edits)
        self.open_button.clicked.connect(self.open_case)
        self.create_button.clicked.connect(self.create_task)
        self.person_title = self.tr2("فرد یا مسئول", "Person or assignee")
        self.deadline_table = RowsTable((self.t("status"), self.t("workdesk_source"), self.t("task_title"),
                                         self.person_title, self.t("task_due")))
        self.deadline_table.setAccessibleName(self.t("workdesk_agenda"))
        self.status = StatusBadge(self.deadline_table, 0, window)
        self.deadline_table.setShowGrid(False)
        self.deadline_table.verticalHeader().setDefaultSectionSize(42)
        header = self.deadline_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setDefaultSectionSize(142)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.deadline_table.setColumnWidth(3, 202)
        self.deadline_table.setColumnWidth(4, 125)
        agenda.addWidget(self.deadline_table, 1)
        row = QHBoxLayout()
        row.addWidget(self.summary, 1)
        row.addWidget(self.open_button)
        row.addWidget(self.create_button)
        agenda.addLayout(row)
        self.deadline_table.selectionModel().selectionChanged.connect(self.controls)
        self.deadline_table.doubleClicked.connect(self.open_case)
        self.filter.currentIndexChanged.connect(self.present)
        self.period.currentIndexChanged.connect(self.present)
        self.query_timer = QTimer(self)
        self.query_timer.setSingleShot(True)
        self.query_timer.timeout.connect(self.present)
        self.search.textChanged.connect(lambda: self.query_timer.start(125))
        self.search.returnPressed.connect(self.present)
        self.tabs.addTab(agenda_page, self.t("workdesk_agenda"))
        task_tab = QWidget()
        tab_body = _page_layout(task_tab)
        self.task_panel = TaskPanel(window)
        tab_body.addWidget(self.task_panel)
        self.tabs.addTab(task_tab, self.t("task_followups"))
        self.controls()

    def tr2(self, fa, en):
        return fa if self.window.language == "fa" else en

    def recolor(self, palette):
        ink = palette.mint if palette.is_dark else palette.accent
        self.settings.setIcon(icon("settings", ink, 17))
        self.birthday_button.setIcon(icon("people", ink, 17))
        self.create_button.setIcon(icon("plus", "#ffffff", 17))
        for tile in self.metrics.values():
            tile.recolor(palette)

    def refresh_all(self):
        self.reload()
        self.window.schedule_reminders()

    def reload(self):
        window = self.window
        self.settings.setEnabled(bool(window.view))
        self.birthday_button.setEnabled(bool(window.view))
        if window.closing:
            return
        try:
            window.office_store.require_access()
        except (WorkbookError, OSError, sqlite3.Error) as error:
            self.task_panel.table.replace(())
            self.task_panel.rows = self.task_panel.active = ()
            self.task_panel.update_controls()
            self.set_items((), (), ())
            self.summary.setText(window._reason(error))
            return
        error = False
        try:
            cases = window.family_store.cases(window.account)
            family = tuple(family_agenda(cases))
        except (WorkbookError, OSError, sqlite3.Error, ValueError, KeyError):
            family = ()
            error = True
        self.task_panel.reload()
        self.set_items(window.workdesk_calendar, family, self.task_panel.active)
        if error:
            self.summary.setText(self.t("family_read_error"))

    def set_items(self, calendar, family, tasks):
        overdue = overdue_agenda(tasks, QDate.currentDate())
        self.items = tuple(sorted((*calendar, *family, *overdue),
                                  key=lambda row: (row.due or "9999-12-31", row.kind,
                                                   normalize(row.person), row.caption)))
        for key, tile in self.metrics.items():
            tile.set_count(self.window.n(sum(matches(item, key) for item in self.items)))
        self.tabs.setTabText(1, self.t("task_followups") + "   ·   " +
                             self.t("workdesk_tasks") + "  " + self.window.n(len(tasks)))
        self.present()

    def select_group(self, key):
        self.tabs.setCurrentIndex(0)
        self.search.clear()
        self.period.setCurrentIndex(0)
        self.filter.setCurrentIndex(self.filter.findData(key))
        self.present()

    def present(self, *_):
        self.query_timer.stop()
        group = self.filter.currentData()
        for key, tile in self.metrics.items():
            tile.setChecked(key == group)
        period = self.period.currentData()
        today = QDate.currentDate()
        start = iso_day(today)
        stop = iso_day(today.addDays({"week": 6, "month": 29}.get(period, 0)))
        query = normalize(self.search.text())

        def visible(row):
            if not matches(row, group):
                return False
            if period != "all":
                if period == "late":
                    if not row.due or row.due >= start:
                        return False
                elif not start <= row.due <= stop:
                    return False
            return not query or query in normalize(" ".join((row.caption, row.person, row.due, self.source_name(row))))

        def status(row):
            if not row.due:
                return self.t("missing_value") if matches(row, "missing") else "—"
            delta = today.daysTo(QDate.fromString(row.due, "yyyy-MM-dd"))
            if delta < 0:
                return self.window.n(-delta) + self.tr2(" روز تأخیر", " days late" if delta != -1 else " day late")
            if delta == 0:
                return self.tr2("امروز", "Today")
            return self.tr2("فردا", "Tomorrow") if delta == 1 else self.window.n(delta) + self.tr2(" روز مانده", " days left")

        self.filtered = tuple(row for row in self.items if visible(row))
        self.summary.setText(self.t("workdesk_empty") if not self.filtered else
                             self.t("task_count", number=self.window.n(len(self.filtered))))
        self.status.tones = tuple("warning" if matches(row, "missing") or row.due and row.due < start else
                                  "ok" if row.kind == "birthday" else "info" for row in self.filtered)
        self.deadline_table.replace((status(row), self.source_name(row), row.caption, row.person or "—",
                                     task_date(row.due, self.window.language)) for row in self.filtered)
        self.controls()

    def source_name(self, item):
        if item.task_id:
            return self.tr2("کار عقب‌افتاده", "Overdue task")
        if matches(item, "missing"):
            return self.tr2("نقص مدرک", "Missing file") if item.missing_file else self.tr2("نقص فیلد", "Missing field")
        return self.t("task_source_" + item.kind)

    def chosen(self):
        return self.deadline_table.chosen(self.filtered)

    def controls(self, *_):
        item = self.chosen()
        task = bool(item and item.task_id)
        self.open_button.setText(self.t("task_view" if task else "workdesk_open_case"))
        self.open_button.setEnabled(bool(item and (task or item.source)))
        self.create_button.setEnabled(bool(item and not task and item.source and self.window.account.edits))

    def open_case(self, *_):
        item = self.chosen()
        if not item:
            return
        if item.task_id:
            try:
                task = self.window.task_store.get(self.window.account, item.task_id)
            except (WorkbookError, OSError, sqlite3.Error) as error:
                self.window.notify(self.window._reason(error))
                return
            if task:
                edit_task(self.window, parent=self, task=task)
            self.reload()
        elif item.staff_ref and self.window.view and item.scope == namespace(self.window.view.snapshot):
            # A row number may have been reassigned by an external workbook refresh.
            people = [person for person in roster(self.window.view) if item.source and item.source.subject in person.tokens]
            if len(people) != 1:
                self.window.notify(self.t("workdesk_link_unavailable"))
                return
            dialog = DossierDialog(self.window, people[0].ref)
            if item.column:
                dialog.focus_column = item.column
                dialog.tabs.setCurrentWidget(dialog.fields)
            elif item.missing_file == "contract" or item.kind == "contract":
                dialog.tabs.setCurrentWidget(dialog.contracts)
            elif item.missing_file:
                dialog.tabs.setCurrentWidget(dialog.documents)
            elif item.kind == "birthday" and item.relative:
                dialog.tabs.setCurrentWidget(dialog.relative_tab)
            dialog.exec()
        elif item.source:
            self.window.open_task_source(item.source)

    def create_task(self):
        item = self.chosen()
        if (item and not item.task_id and item.source and self.window.account.edits and
                edit_task(self.window, parent=self, source=item.source, title=item.caption[:200], due=item.due)):
            self.reload()
