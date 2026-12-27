"""Isolated synthetic profiles, alert routing and service-layer access checks."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import xlsxwriter
from PySide6.QtCore import QDate, QSettings
from PySide6.QtWidgets import QApplication, QFileDialog

from niro.access import Access, Account
from niro.audit import details
from niro.office import Entry, OfficeStore, iso_day, reminders, roster
from niro.office_ui import DossierDialog, ReminderDialog, reminder_settings
from niro.state import Store, namespace
from niro.tasks import TaskStore
from niro.window import Window
from niro.workbook import WorkbookError, read_workbook
from niro.workdesk import overdue_agenda
from niro.workspace_smoke import _select, _visit_dialog, _wait_for


class UltraProfiles(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root / "profile")
        self.access = Access(self.store)
        self.owner = self.access.save(Account(), "Fixture", uuid4().hex, "admin", True, True)
        self.office = OfficeStore(self.store, account=self.owner)
        book = self.root / "synthetic.xlsx"
        with xlsxwriter.Workbook(book) as source:
            sheet = source.add_worksheet()
            sheet.write_row(0, 0, ("نام", "کد پرسنلی", "مدیریت"))
            sheet.write_row(1, 0, ("نمونه", "002", "الف"))
            sheet.write_row(2, 0, ("نمونه", "003", "ب"))
        self.view = self.store.view(read_workbook(book))
        self.scope = namespace(self.view.snapshot)
        self.first, self.second = roster(self.view)
        self.today = QDate.currentDate()
        self.entry = Entry("profile", self.first.tokens[0], iso_day(self.today),
                           {"title": "Synthetic", "type": "document", "file": "example.txt"})
        self.office.save(self.scope, (self.entry,), "Ignored", "dossier_saved", attachment=b"Example")

    def test_profile_history_scoped_and_legacy_events_matched_by_full_coded_subject(self):
        self.store.audit("Fixture", self.scope, "logged_edit", details([
            ("نمونه · 002", "Unit", "Old", "New"),
            ("نمونه · 003", "Unit", "Other", "Same name"),
            ("نمونه", "Unit", None, "Ambiguous"),
        ]))
        self.office.open_profile(self.scope, self.first.tokens, "Ignored")
        _, actor, action, payload = self.store.audit_entries(self.scope)[0]
        self.assertEqual((actor, action), (self.owner.name, "dossier_opened"))
        self.assertNotIn("Synthetic", str(payload))
        self.assertNotIn("example.txt", str(payload))
        labels = {self.first.label("")}
        latest, cursor = self.office.profile_changes(self.scope, self.first.tokens, labels, limit=1)
        self.assertEqual([row[-2:] for row in latest], [("Old", "New")])
        previous, cursor = self.office.profile_changes(self.scope, self.first.tokens, labels, before=cursor)
        self.assertIsNone(cursor)
        self.assertIn("Synthetic", [row[-1] for row in previous])
        self.assertEqual(self.office.profile_changes("other", self.first.tokens, labels), ((), None))

    def test_disabled_stale_and_restricted_sessions_cannot_bypass_service(self):
        editor = self.access.save(self.owner, "Restricted", uuid4().hex, "editor", True, False, deletion=False)
        limited = OfficeStore(self.store, account=lambda: editor)
        self.assertEqual(limited.entries(self.scope, "profile"), (self.entry,))
        for operation in (lambda: limited.attachment(self.scope, self.entry),
                          lambda: limited.profile_changes(self.scope, self.first.tokens, ()),
                          lambda: limited.remove(self.scope, self.entry, self.owner.name, "dossier_removed"),
                          lambda: OfficeStore(self.store).entries(self.scope, "profile"),
                          lambda: OfficeStore(self.store, account=replace(editor, export=True)).attachment(
                              self.scope, self.entry)):
            with self.assertRaisesRegex(WorkbookError, "access_denied"):
                operation()
        self.access.save(self.owner, editor.name, "", "editor", True, False, key=editor.key, enabled=False)
        with self.assertRaisesRegex(WorkbookError, "access_denied"):
            limited.open_profile(self.scope, self.first.tokens, editor.name)
        with self.assertRaisesRegex(WorkbookError, "access_denied"):
            limited.save(self.scope, (self.entry,), self.owner.name, "dossier_saved")
        self.assertEqual(self.office.attachment(self.scope, self.entry), b"Example")

    def test_required_attachments_use_actual_files_and_unique_links(self):
        no_file = replace(self.entry, subject=self.second.tokens[0])
        self.office.save(self.scope, (no_file,), self.owner.name, "dossier_saved")
        events = self.office.entries(self.scope, "profile")
        args = (self.view, (self.first, self.second), events, self.today, 14, set(), set())
        self.assertFalse(reminders(*args))
        missing = reminders(*args, {"contract", "document"})
        self.assertCountEqual([(item.person.ref, item.missing_file) for item in missing],
                              [(self.first.ref, "contract"), (self.second.ref, "contract"), (self.second.ref, "document")])
        ambiguous = replace(self.second, tokens=self.first.tokens)
        self.assertEqual(len(reminders(self.view, (self.first, ambiguous), events, self.today, 14, (), (), {"document"})), 2)

    def test_overdue_only_open_visible_and_past(self):
        tasks = TaskStore(self.store)
        other = self.access.save(self.owner, "Other", uuid4().hex, "editor", True, False)
        past = iso_day(self.today.addDays(-1))
        tasks.create(self.owner, "Private task", due=past)
        tasks.create(other, "Today", due=iso_day(self.today))
        late = tasks.create(other, "Late", due=past)
        closed = tasks.create(other, "Completed", due=past)
        tasks.save(other, closed, title=closed.title, due=past, status="done", assignee="", notes="", outcome="")
        self.assertEqual([row.task_id for row in overdue_agenda(tasks.list(other), self.today)], [late.id])

    def test_profile_tabs_search_export_and_alert_links(self):
        settings = QSettings(str(self.root / "local.ini"), QSettings.Format.IniFormat)
        settings.setValue("language", "fa")
        window = Window(self.store, settings, self.app.font(), self.view.snapshot.path, account=self.owner)
        window.show()
        self.addCleanup(window.close)
        _wait_for(lambda: window.view is not None, "Workbook not loaded")

        def visit(dialog):
            _wait_for(lambda: not dialog.busy and bool(dialog.history), "Missing dossier history")
            dialog.tabs.setCurrentWidget(dialog.documents)
            self.assertEqual(dialog.documents.model().rowCount(), 1)
            dialog.record_search.setText("absent")
            self.assertEqual(dialog.documents.model().rowCount(), 0)
            dialog.record_search.setText("example")
            _select(dialog.documents, 0)
            target = self.root / "copy.txt"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
                dialog.copy_attachment.click()
                _wait_for(lambda: not dialog.busy, "File export did not finish")
            self.assertEqual(target.read_bytes(), b"Example")
            dialog.tabs.setCurrentWidget(dialog.changes_tab)
            _wait_for(lambda: not dialog.busy and bool(dialog.changes.model().rowCount()), "No linked change history")

        _visit_dialog(self.app, lambda: window.open_dossier(self.first.ref), DossierDialog, visit)
        window.set_language("en")
        window.set_page("workdesk", animate=False)
        desk = window.workdesk

        def configure(dialog):
            _wait_for(lambda: not dialog.busy and dialog.isEnabled(), "Reminder settings unavailable")
            dialog.files["document"].click()
            _wait_for(lambda: not dialog.busy and bool(dialog.items), "Missing document not detected")

        _visit_dialog(self.app, desk.settings.click, ReminderDialog, configure)
        self.assertEqual(reminder_settings(window, window.view)[-1], {"document"})
        _wait_for(lambda: any(item.missing_file for item in desk.items), "Hub did not refresh")
        desk.metrics["missing"].click()
        self.assertEqual(len(desk.filtered), 1)
        _select(desk.deadline_table, 0)

        def inspect(dialog):
            _wait_for(lambda: not dialog.busy and dialog.tasks_button.isEnabled(), "Could not load linked record")
            self.assertEqual(dialog.selected().codes, self.second.codes)
            self.assertIs(dialog.tabs.currentWidget(), dialog.documents)

        _visit_dialog(self.app, desk.open_button.click, DossierDialog, inspect)
