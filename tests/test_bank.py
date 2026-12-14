from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import xlsxwriter

from niro.access import Account
from niro.bank import PersonnelBank
from niro.recovery import BackupArchive, make_backup
from niro.state import Store
from niro.workbook import WorkbookError, read_import_workbook, read_workbook


class DatabaseBankTests(unittest.TestCase):
    def setUp(self):
        self.home = TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.root = Path(self.home.name)
        self.store = Store(self.root / "profile")
        self.bank = PersonnelBank(self.store)

    def book(self, filename, headers, rows):
        path = self.root / filename
        with xlsxwriter.Workbook(path) as workbook:
            tab = workbook.add_worksheet()
            tab.write_row(0, 0, headers)
            for number, row in enumerate(rows, 1):
                tab.write_row(number, 0, row)
        return path

    def apply_file(self, path, **options):
        source = read_import_workbook(path)
        plan = self.bank.plan(source, self.bank.mapping(source), **options)
        return self.bank.apply(plan, {row.number for row in plan.rows if row.actionable}, "Test operator"), plan

    def values(self, view):
        return [{col.label: val for col, val in zip(view.snapshot.columns, record.values) if val}
                for record in view.records]

    def test_import_persists_and_can_be_undone_without_changing_excel(self):
        source = self.book("initial.xlsx", ["Personnel ID", "First name", "Residence", "Team"],
                           [["۰۰۱۲", "علی", "تهران", "الف"], ["0013", "سارا", "شیراز", "ب"]])
        original = source.read_bytes()
        first, _ = self.apply_file(source)
        first_number = first.records[0].source.number
        next_file = self.book("later.xlsx", ["کد پرسنلی", "نام", "محل سکونت", "گروه کاری"],
                              [["0012", "علی", "کرج", "ب"], ["0014", "مریم", "", "ج"]])
        second, plan = self.apply_file(next_file)
        self.assertEqual([row.status for row in plan.rows], ["edit", "add"])
        self.assertEqual(self.values(second)[0]["محل سکونت"], "کرج")
        self.assertEqual(self.values(second)[0]["Team"], "الف")
        self.assertEqual(self.values(second)[0]["گروه کاری"], "ب")
        self.assertEqual(second.records[0].source.number, first_number)
        restarted = PersonnelBank(Store(self.store.directory))
        self.assertEqual(restarted.view().records, second.records)
        self.assertTrue(restarted.can_undo())
        restored = restarted.undo(second.snapshot.revision, "Test operator")
        self.assertEqual(restored.records, first.records)
        self.assertEqual(source.read_bytes(), original)
        self.assertFalse(restarted.can_undo())

    def test_identity_conflicts_stale_preview_and_no_id_are_guarded(self):
        titles = ["کد پرسنلی", "کد ملی", "نام"]
        self.apply_file(self.book("first.xlsx", titles, [["001", "02", "الف"], ["002", "03", "ب"]]))
        incoming = self.book("conflicts.xlsx", titles, [
            ["001", "03", "Different"], ["003", "04", "Repeated"], ["003", "05", "Repeated"], ["", "", "Missing"],
        ])
        source = read_import_workbook(incoming)
        mapped = self.bank.mapping(source)
        plan = self.bank.plan(source, mapped)
        self.assertEqual([row.reason for row in plan.rows],
                         ["ambiguous_match", "duplicate_input", "duplicate_input", "missing_id"])
        with self.assertRaises(WorkbookError):
            self.bank.apply(plan, {2}, "Test operator")
        plan = self.bank.plan(source, mapped, allow_unidentified=True)
        self.assertEqual(plan.rows[-1].status, "add")
        current = self.bank.view()
        self.bank.change(current.snapshot, "add", None, {"کد پرسنلی": "004", "نام": "ج"}, "Test operator")
        with self.assertRaisesRegex(WorkbookError, "source_changed"):
            self.bank.apply(plan, {5}, "Test operator")
        self.assertFalse(self.bank.can_undo())

    def test_value_reader_matches_excel_reader_for_selected_table(self):
        path = self.root / "multiple.xlsx"
        with xlsxwriter.Workbook(path) as workbook:
            workbook.add_worksheet("Title").write("A1", "Other title")
            sheet = workbook.add_worksheet("People")
            sheet.write("A1", "Notes above table")
            sheet.add_table("B3:D6", {"columns": [{"header": "Personnel ID"}, {"header": "First name"},
                                                  {"header": "Result"}], "total_row": True})
            sheet.write_number("B4", 12, workbook.add_format({"num_format": "000000"}))
            sheet.write_string("C4", "آزمایشی")
            sheet.write_formula("D4", "=1+2", None, 3)
            sheet.write_string("B7", "outside")
        source = read_import_workbook(path, "People")
        self.assertEqual(source, read_workbook(path, "People"))
        self.assertEqual(source.rows[0].values, ("000012", "آزمایشی", "3"))
        self.assertEqual(source.rows[0].formulas, frozenset({"result"}))

    def test_archives_include_database_and_undo_refuses_new_case_changes(self):
        view, _ = self.apply_file(self.book("first.xlsx", ["کد پرسنلی", "نام"], [["001", "آزمایشی"]]))
        self.store.audit("Test operator", view.snapshot.bank_scope, "dossier_saved")
        self.assertFalse(self.bank.can_undo())
        path = self.root / "saved.nirobackup"
        make_backup(self.store, Account(), path, view.snapshot, include_workbook=True)
        with BackupArchive(path) as archive:
            self.assertFalse(archive.workbook.exists())
            cloned = Store(self.root / "restored")
            cloned.path.write_bytes(archive.database.read_bytes())
            self.assertEqual(PersonnelBank(cloned).view().records, view.records)
