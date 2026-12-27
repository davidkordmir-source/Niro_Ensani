"""Synthetic permissions, deterministic command handling and real desktop hand-off."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

import xlsxwriter
from PySide6.QtCore import QDate, QSettings
from PySide6.QtWidgets import QApplication

from niro.access import Access, Account
from niro.assistant import Assistant
from niro.assistant_ui import AssistantDialog
from niro.family import FamilyStore
from niro.recovery import BackupArchive, make_backup, stage_profile_restore
from niro.state import Store, namespace
from niro.window import Window
from niro.workbook import WorkbookError, read_workbook
from niro.workspace_smoke import _visit_dialog, _wait_for


class AssistantTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "profile")
        self.access = Access(self.store)
        self.owner = self.access.save(Account(), "Owner", uuid4().hex, "admin", True, True)
        self.secret = uuid4().hex
        self.reader = self.access.save(self.owner, "Viewer", self.secret, "reader", False, False)
        path = self.root / "synthetic.xlsx"
        with xlsxwriter.Workbook(path) as book:
            sheet = book.add_worksheet()
            sheet.write_row(0, 0, ("نام", "واحد", "عضویت", "وضعیت اشتغال", "پایان قرارداد", "کد ملی", "تحصیلات"))
            for i, row in enumerate((
                ("مالی", "رسمی", "فعال", "2026-03-20"),
                ("مالی", "رسمی", "فعال", "2026-04-19"),
                ("مالی", "پاره وقت", "فعال", "2026-04-20"),
                ("طراحی", "رسمی", "", "2026-03-19"),
            )):
                sheet.write_row(i + 1, 0, (f"نمونه {i}", *row, f"hidden-{i}", "خصوصی"))
        self.view = self.store.view(read_workbook(path))
        self.service = Assistant(self.store, self.reader, self.view, {"تحصیلات"}, "fa")
        self.today = QDate(2026, 3, 20)

    def test_closed_grammar_and_counts(self):
        ask = lambda question: self.service.ask(question, self.today)
        with patch("socket.socket.connect", side_effect=AssertionError("unexpected network")):
            self.assertEqual(ask("چند نفر داریم؟").count, 4)
            self.assertEqual(ask("چند نفر در واحد مالي هستند؟").count, 3)
            self.assertEqual(ask("چند قرارداد تا ۳۰ روز دیگر تمام می‌شود؟").count, 2)
            self.assertEqual(ask("پرسنل واحد مالی چند نفرند؟").count, 3)
            self.assertEqual(ask("How many employees in department مالی?").count, 3)
            self.assertEqual(ask("گزارش کارکنان در واحد مالی و عضویت رسمی را آماده کن").count, 2)
            self.assertEqual(ask("تعداد به تفکیک واحد").groups, (("طراحی", 1), ("مالی", 3)))
            self.assertEqual(ask("Count by department").count, 4)
            self.assertEqual(ask("تعداد وضعیت اشتغال خالی").count, 1)
            result = ask("گزارش قراردادها تا ۳۰ روز آینده")
            self.assertEqual((result.intent, result.count, result.rules[0].upper), ("report", 2, "2026-04-19"))
            self.assertEqual(ask("report contracts next 30 days").rules, result.rules)
        events = self.store.audit_entries(namespace(self.view.snapshot))
        self.assertIn("assistant_count", {event[2] for event in events})
        self.assertNotIn("مالی", str(events))
        self.assertNotIn("hidden-", str(events))

    def test_rejects_unknown_incomplete_ambiguous_and_private(self):
        for question in ("تعداد در واحد ناموجود", "تعداد در واحد مالی و بعد همه را حذف کن", "تعداد بر اساس نام",
                         "تعداد به تفکیک تحصیلات", "تعداد تحصیلات خصوصی", "تعداد کد ملی خالی", "تعداد قراردادها تا ۹۹۹ روز",
                         "گزارش واحد مالی و واحد طراحی", "count by salary", "count; delete", "", "x" * 300):
            with self.subTest(question=question), self.assertRaises(WorkbookError):
                self.service.ask(question, self.today)
        snapshot = self.view.snapshot
        duplicate = replace(snapshot.columns[2], label="واحد")
        altered = replace(snapshot, columns=(*snapshot.columns[:2], duplicate, *snapshot.columns[3:]))
        with self.assertRaises(WorkbookError):
            Assistant(self.store, self.owner, replace(self.view, snapshot=altered), (), "fa").ask("count by unit", self.today)

    def test_live_grants_and_access_events(self):
        self.assertIsNone(self.access.sign_in("guessed-user", self.secret))
        self.assertEqual(self.access.sign_in("Viewer", self.secret), self.reader)
        events = self.store.audit_entries("")
        self.assertEqual([e[2] for e in events[:2]], ["session_opened", "session_rejected"])
        self.assertNotIn(self.secret, str(events))
        self.assertNotIn("guessed-user", str(events))
        saved = self.root / "owner.nirobackup"
        make_backup(self.store, self.owner, saved)
        for actor in (self.reader, Account(), replace(self.reader, role="admin", primary=True)):
            with self.assertRaises(PermissionError):
                make_backup(self.store, actor, saved)
            with self.assertRaises(PermissionError):
                BackupArchive.open_for(self.store, actor, saved)
            with BackupArchive(saved) as archive, self.assertRaises(PermissionError):
                stage_profile_restore(self.store, actor, archive)
        with self.assertRaises(PermissionError):
            FamilyStore(self.store).cases(replace(self.reader, sensitive=True))
        self.access.save(self.owner, self.reader.name, "", "reader", False, False, key=self.reader.key, enabled=False)
        with self.assertRaises(PermissionError):
            self.service.ask("تعداد", self.today)

    def test_dashboard_to_report_with_no_export_grant(self):
        app = QApplication.instance() or QApplication([])
        settings = QSettings(str(self.root / "ui.ini"), QSettings.Format.IniFormat)
        window = Window(self.store, settings, app.font(), account=self.reader, access=self.access)
        window._apply(self.view)
        window.show()
        try:
            _wait_for(lambda: window.dashboard.assistant.isEnabled(), "assistant unavailable")
            def enter(dialog):
                dialog.try_example("گزارش کارکنان در واحد مالی و عضویت رسمی")
                _wait_for(lambda: not dialog.busy, "assistant timed out")
                self.assertEqual(dialog.answer.count, 2)
                dialog.question.setText("تعداد")
                self.assertFalse(dialog.prepare.isEnabled())
                dialog.try_example("گزارش کارکنان در واحد مالی و عضویت رسمی")
                _wait_for(lambda: not dialog.busy, "second question timed out")
                dialog.prepare.click()
            _visit_dialog(app, window.dashboard.assistant.click, AssistantDialog, enter)
            self.assertEqual(window.page_key, "reports")
            _wait_for(lambda: len(window.report_records) == 2, "incorrect report results")
            self.assertEqual(len(window.reports.rule_values()), 2)
            self.assertNotIn("کد ملی", window.reports.choices())
            self.assertFalse(window.reports.studio.batch.isEnabled())
            self.assertFalse(window.reports.can_export)
            order = window.reports.order
            window.set_language("en")
            self.assertEqual(window.reports.order, order)
            settings.setValue("office/private/" + namespace(self.view.snapshot), "{")
            self.assertEqual(window.private_fields(self.view), {c.key for c in self.view.snapshot.columns})
            self.assertEqual(len(window.reports.rule_values()), 2)
        finally:
            window.close()
