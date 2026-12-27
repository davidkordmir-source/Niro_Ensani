"""Synthetic design, permission, recovery and desktop export checks."""

from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

import pypdfium2
import xlsxwriter
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from niro.access import Access, Account
from niro.filters import Rule
from niro.recovery import BackupArchive, apply_pending_restore, make_backup, stage_profile_restore
from niro.report_studio import BatchDialog, ColumnComposer
from niro.reports import Report, export
from niro.state import Store
from niro.templates import BATCH_TYPES, Design, ReportStudio
from niro.theme import load_fonts
from niro.window import Window
from niro.workbook import WorkbookError, read_workbook
from niro.workspace_smoke import _visit_dialog, _wait_for


class StudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        load_fonts()

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = root = Path(temporary.name)
        self.store = Store(root / "profile")
        self.access = Access(self.store)
        self.owner = self.access.save(Account(), "Demo", uuid4().hex, "admin", True, True)
        self.reader = self.access.save(self.owner, "Test", uuid4().hex, "reader", False, True)
        source = root / "example.xlsx"
        with xlsxwriter.Workbook(source) as book:
            sheet = book.add_worksheet()
            sheet.write_row(0, 0, ("نام", "عضویت", "کد ملی", "Private"))
            sheet.write_row(1, 0, ("DemoA", "A", "Restricted", "Secret"))
            sheet.write_row(2, 0, ("DemoB", "B", "Restricted", "Secret"))
        self.view = self.store.view(read_workbook(source))
        self.keys = tuple(item.key for item in self.view.snapshot.columns)
        self.design = Design("Teams", self.keys[1::-1], (Rule(self.keys[1], "equals", "A"),), style="aurora")
        self.studio = ReportStudio(self.store, self.reader, self.view, "en", {self.keys[3]})

    def test_scoped_templates_and_recovery(self):
        uid = self.studio.save(self.design)
        other = ReportStudio(self.store, self.owner, self.view, "en", ())
        self.assertEqual(other.saved(), {})
        with self.assertRaises(PermissionError):
            other.delete(uid)
        self.assertEqual(self.studio.saved(), {uid: self.design})
        hidden = ReportStudio(self.store, self.reader, self.view, "en", {self.keys[1]})
        self.assertEqual(hidden.saved(), {})
        other_bank = replace(self.view, snapshot=replace(self.view.snapshot, path=self.root / "other.xlsx"))
        self.assertEqual(ReportStudio(self.store, self.reader, other_bank, "en", ()).saved(), {})
        if os.name == "nt":
            with self.store._connection() as db:
                self.assertNotIn(b"Teams", db.execute("SELECT payload FROM report_templates").fetchone()[0])
        backup = self.root / "saved.nirobackup"
        make_backup(self.store, self.owner, backup, self.view.snapshot)
        self.studio.delete(uid)
        self.assertEqual(self.studio.saved(), {})
        with BackupArchive(backup) as archive:
            stage_profile_restore(self.store, self.owner, archive)
        apply_pending_restore(self.store.directory)
        self.assertEqual(self.studio.saved(), {uid: self.design})
        self.access.remove(self.owner, self.reader)
        self.access.save(self.owner, self.reader.name, uuid4().hex, "reader", False, True)
        self.assertEqual(self.studio.saved(), {})

    def test_reject_inaccessible_fields_in_filters_or_output_and_stale_grants(self):
        for key in (*self.keys[2:], "missing"):
            with self.assertRaises(WorkbookError):
                self.studio.save(replace(self.design, keys=(key,)))
            with self.assertRaises(WorkbookError):
                self.studio.export_batch((replace(self.design, rules=(Rule(key, "not_blank"),)),), BATCH_TYPES, self.root)
        with self.assertRaises(WorkbookError):
            self.studio.export_one(self.design, self.view.snapshot.path)
        with self.assertRaises(WorkbookError):
            self.studio.export_one(self.design, self.store.directory / "teams.xlsx")
        revoked = self.access.save(self.owner, self.reader.name, "", "reader", False, False, key=self.reader.key)
        for account in (self.reader, revoked, Account()):
            studio = ReportStudio(self.store, account, self.view, "en", ())
            with self.assertRaises(PermissionError):
                studio.export_one(self.design, self.root / "teams.xlsx")
        self.assertFalse((self.root / "teams.xlsx").exists())
        self.assertFalse(list(self.root.glob("Niro-*")))

    def test_failed_batch_never_publishes_partial_output(self):
        with patch("niro.templates.export", side_effect=[None, OSError]):
            with self.assertRaises(OSError):
                self.studio.export_batch((self.design,), BATCH_TYPES, self.root)
        self.assertFalse(list(self.root.glob("Niro-*")))
        self.assertFalse(list(self.root.glob(".niro-*")))

    def test_revocation_before_publish_discards_staged_files(self):
        def revoke(report, path):
            export(report, path)
            self.access.save(self.owner, self.reader.name, "", "reader", False, False, key=self.reader.key)

        with patch("niro.templates.export", side_effect=revoke):
            with self.assertRaises(PermissionError):
                self.studio.export_batch((self.design,), (".xlsx",), self.root)
        self.assertFalse(list(self.root.glob("Niro-*")))
        self.assertFalse(list(self.root.glob(".niro-*")))

    def test_multitemplate_export_and_paginated_pdf(self):
        second = replace(self.design, title="All", rules=())
        output = self.studio.export_batch((self.design, second), BATCH_TYPES, self.root)
        self.assertEqual(len(list(output.iterdir())), 6)
        for suffix, name in (("xlsx", "xl/worksheets/sheet1.xml"), ("docx", "word/document.xml")):
            with ZipFile(output / ("01 Teams." + suffix)) as archive:
                result = archive.read(name)
                self.assertIn(b"DemoA", result)
                self.assertNotIn(b"DemoB", result)
                self.assertNotIn(b"Secret", result)
                self.assertNotIn(b"Restricted", result)
                self.assertLess(result.index(b"Membership"), result.index(b"First name"))
        with pypdfium2.PdfDocument(output / "01 Teams.pdf") as document:
            self.assertEqual(len(document), 1)
        events = [entry[2] for entry in self.store.audit_entries(self.studio.scope)]
        self.assertEqual(events.count("logged_export"), 6)
        path = self.root / "long.pdf"
        headers = tuple(f"ستون {i}" for i in range(10))
        rows = (("آزمون\n" * 150, *headers[1:]),)
        export(Report("قالب نمونه", headers, rows, "fa"), path)
        with pypdfium2.PdfDocument(path) as document:
            self.assertGreater(len(document), 5)
            self.assertGreater(document[0].render(scale=0.25).width, 100)

    def test_desktop_save_restore_drag_and_export(self):
        prefs = QSettings(str(self.root / "prefs.ini"), QSettings.Format.IniFormat)
        prefs.setValue("language", "fa")
        window = Window(self.store, prefs, self.app.font(), self.view.snapshot.path, account=self.owner)
        window.show()
        self.addCleanup(window.close)
        window.set_page("reports", animate=False)
        page = window.reports
        _wait_for(lambda: page.table.model.rowCount() == 2, "No live report preview")

        def compose(dialog):
            dialog._clear()
            dialog.available.setCurrentRow(0)
            dialog._add()
            dialog.available.setCurrentRow(1)
            dialog._add()
            self.assertTrue(dialog.picked.model().moveRow(dialog.picked.rootIndex(), 0, dialog.picked.rootIndex(), 2))
            self.assertEqual(dialog.keys(), self.keys[1::-1])
            self.assertEqual(dialog.preview.model.positions, (1, 0))
            dialog.apply.click()

        _visit_dialog(self.app, page.column_button.click, ColumnComposer, compose)
        page.title.setText("Teams")
        page.add_rule(self.design.rules[0])
        page.studio.save.click()
        self.assertEqual(len(page.studio.saved), 1)
        page.studio.library.setCurrentIndex(0)
        page.studio.library.activated.emit(0)
        self.assertFalse(page.rule_values())
        page.studio.library.setCurrentIndex(1)
        page.studio.library.activated.emit(1)
        self.assertEqual(page.studio._draft(), self.design)
        _wait_for(lambda: page.table.model.rowCount() == 1, "Saved filter not applied")
        window.set_language("en")
        page = window.reports
        self.assertEqual(page.studio._draft(), self.design)
        page.format.setCurrentIndex(page.format.findData(".pdf"))
        path = self.root / "single.pdf"
        _wait_for(page.export_button.isEnabled, "Single export disabled")
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            page.export_button.click()
            _wait_for(lambda: not window.export_busy, "Single export blocked")
        self.assertTrue(path.is_file())
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)), \
                patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Ok):
            _visit_dialog(self.app, page.studio.batch.click, BatchDialog, lambda dialog: dialog.create.click())
            _wait_for(lambda: not window.export_busy, "Batch failed")
        self.assertEqual(len(list(self.root.glob("Niro-*/*"))), 3)
