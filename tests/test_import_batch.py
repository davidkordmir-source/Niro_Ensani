from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from lxml import etree
import xlsxwriter

from niro.import_batch import ImportBatches, plan_import, suggest_mapping
from niro.state import Store
from niro.workbook import MAIN, WorkbookError, read_workbook


def write_data(path, headers, rows, *, table=False, protected=False):
    with xlsxwriter.Workbook(path) as book:
        sheet = book.add_worksheet("People")
        if table:
            sheet.add_table(0, 0, len(rows), len(headers) - 1,
                            {"columns": [{"header": item} for item in headers]})
        else:
            sheet.write_row(0, 0, headers)
        if protected:
            sheet.protect()
        for row_number, row in enumerate(rows, 1):
            for column, value in enumerate(row):
                if isinstance(value, tuple):
                    formula, cached = value
                    sheet.write_formula(row_number, column, formula, None, cached)
                else:
                    sheet.write_string(row_number, column, value)


class ImportBatchTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.store = Store(root / "profile")
        self.importer = ImportBatches(self.store)
        self.target, self.incoming = root / "staff.xlsx", root / "update.xlsx"

    def prepare(self):
        view = self.store.view(read_workbook(self.target))
        incoming = read_workbook(self.incoming)
        return plan_import(view, incoming, suggest_mapping(view.snapshot.columns, incoming.columns))

    def test_selective_apply_keeps_formula_local_edits_and_table_growth(self):
        target_columns = ("کد پرسنلی", "نام", "Branch", "Pay")
        write_data(self.target, target_columns, [
            ("001", "آوا", "شمال", ("=20+30", 50)),
            ("002", "رضا", "مرکز", "75"),
        ], table=True)
        initial = self.store.view(read_workbook(self.target))
        original = self.target.read_bytes()
        self.store.change(initial, "edit", initial.records[0], {"branch": "Local"})
        write_data(self.incoming, ("First name", "Employee ID", "Branch", "Pay"), [
            ("آوا رضایی", "۰۰۱", "جنوب", "100"),
            ("رضا احمدی", "002", "", ""),
            ("مریم", "003", "غرب", "80"),
            ("نوید", "004", "شرق", ("=20+50", 70)),
        ])
        plan = self.prepare()
        self.assertEqual(self.target.read_bytes(), original)
        self.assertEqual([row.status for row in plan.rows], ["edit", "edit", "add", "add"])
        self.assertEqual({cell.key: cell.reason for cell in plan.rows[0].changes},
                         {"نام": "", "branch": "local_value", "pay": "target_formula"})
        self.assertEqual(next(cell.reason for cell in plan.rows[-1].changes if cell.key == "pay"), "source_formula")
        snapshot = self.importer.apply(plan, {2, 4, 5})
        self.assertEqual([row.values for row in snapshot.rows], [
            ("001", "آوا رضایی", "شمال", "50"), ("002", "رضا", "مرکز", "75"),
            ("003", "مریم", "غرب", "80"), ("004", "نوید", "شرق", ""),
        ])
        self.assertEqual(snapshot.rows[0].formulas, {"pay"})
        self.assertEqual(self.store.view(snapshot).records[0].values[2], "Local")
        with ZipFile(self.target) as workbook:
            table = etree.fromstring(workbook.read("xl/tables/table1.xml"))
            self.assertEqual(table.find(f"{{{MAIN}}}autoFilter").get("ref"), "A1:D5")
        self.assertTrue(self.importer.available(snapshot))
        undone = self.importer.undo(snapshot)
        self.assertEqual(undone.revision, plan.target.revision)
        self.assertEqual(self.target.read_bytes(), original)
        self.assertFalse(self.importer.available(undone))
        self.assertEqual(self.store.view(undone).records[0].values[2], "Local")

    def test_refuses_ambiguous_mappings_and_ineligible_selection(self):
        headers = ("Personnel ID", "National ID", "Name")
        write_data(self.target, headers, [("001", "00010", "First"), ("002", "00011", "Second")])
        write_data(self.incoming, headers, [
            ("001", "00011", "Two different people"),
            ("002", "09999", "Conflicting second code"),
            ("003", "", "Repeated 1"),
            ("۰۰۳", "", "Repeated 2"),
            ("", "", "Missing identity"),
            ("004", "00012", "New"),
        ])
        before = self.target.read_bytes()
        plan = self.prepare()
        self.assertEqual([row.reason for row in plan.rows],
                         ["ambiguous_match", "id_conflict", "duplicate_input", "duplicate_input", "missing_id", ""])
        with self.assertRaisesRegex(ValueError, "ineligible"):
            self.importer.apply(plan, {2, 7})
        self.assertEqual(self.target.read_bytes(), before)
        snapshot = self.importer.apply(plan, {7})
        self.assertEqual(snapshot.rows[-1].values, ("004", "00012", "New"))

    def test_refuses_stale_apply_undo_and_protected_sheet(self):
        headers = ("Personnel ID", "Name")
        write_data(self.target, headers, [("001", "Original")])
        write_data(self.incoming, headers, [("001", "Imported")])
        plan = self.prepare()
        write_data(self.target, headers, [("001", "External edit before import")])
        with self.assertRaisesRegex(WorkbookError, "source_changed"):
            self.importer.apply(plan, {2})
        snapshot = self.importer.apply(self.prepare(), {2})
        write_data(self.target, headers, [("001", "External edit after import")])
        with self.assertRaisesRegex(WorkbookError, "source_changed"):
            self.importer.undo(snapshot)
        self.assertEqual(read_workbook(self.target).rows[0].values, ("001", "External edit after import"))
        write_data(self.target, headers, [("001", "Protected")], protected=True)
        before = self.target.read_bytes()
        with self.assertRaisesRegex(WorkbookError, "protected_workbook"):
            self.importer.apply(self.prepare(), {2})
        self.assertEqual(self.target.read_bytes(), before)

    def test_refuses_undo_after_local_edits(self):
        headers = ("Personnel ID", "Name")
        write_data(self.target, headers, [("001", "Original")])
        write_data(self.incoming, headers, [("001", "Imported")])
        snapshot = self.importer.apply(self.prepare(), {2})
        view = self.store.view(snapshot)
        self.store.change(view, "edit", view.records[0], {"name": "New local edit"})
        self.assertFalse(self.importer.available(snapshot))
        with self.assertRaisesRegex(WorkbookError, "source_changed"):
            self.importer.undo(snapshot)
        self.assertEqual(read_workbook(self.target).rows[0].values[1], "Imported")
        self.assertEqual(self.store.view(snapshot).records[0].values[1], "New local edit")
