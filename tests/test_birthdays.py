from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import xlsxwriter

try:
    from PySide6.QtCore import QDate
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    raise unittest.SkipTest("Requires the Qt runtime for calendar calculations") from error

from niro.birthdays import RELATIVE_KIND, birth_date_columns, birthday_notices, next_birthday
from niro.office import Entry, OfficeStore, roster
from niro.record_fields import date_from_text
from niro.state import Store, namespace
from niro.workbook import read_workbook


class BirthdayTests(unittest.TestCase):
    def test_calendar_leap_and_year_boundaries(self):
        self.assertEqual(next_birthday("2000-02-29", QDate(2025, 2, 28)), QDate(2025, 2, 28))
        self.assertEqual(next_birthday("2000-02-29", QDate(2028, 2, 28)), QDate(2028, 2, 29))
        self.assertEqual(next_birthday("1990-01-02", QDate(2026, 12, 31)), QDate(2027, 1, 2))
        jalali_today = date_from_text("۱۴۰۰/۱۲/۲۹")
        self.assertEqual(next_birthday("۱۳۹۹/۱۲/۳۰", jalali_today), jalali_today)
        self.assertEqual(next_birthday("۱۳۸۰/۰۱/۰۱", jalali_today), date_from_text("۱۴۰۱/۰۱/۰۱"))

    def test_invalid_or_future_birth_date(self):
        today = QDate(2026, 2, 28)
        for value in ("", "2026-02-29", "۱۴۰۰/۱۲/۳۰", "2026-03-01", "3026-02-28", None, 123):
            with self.subTest(value=value):
                self.assertFalse(next_birthday(value, today).isValid())

    def test_linked_relatives_and_employee_notices(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "staff.xlsx"
            with xlsxwriter.Workbook(path) as book:
                tab = book.add_worksheet()
                tab.write_row(0, 0, ("Full name", "Personnel ID", "تاریخ تولد", "Spouse date of birth"))
                tab.write_row(1, 0, ("Employee", "001", "1990-02-28", "1990-02-28"))
                tab.write_row(2, 0, ("Second employee", "002", "", "1990-02-28"))
            store = Store(root / "local")
            office = OfficeStore(store)
            view = store.view(read_workbook(path))
            scope = namespace(view.snapshot)
            person, _ = roster(view)
            spouse = Entry(RELATIVE_KIND, person.tokens[0], "2000-02-29", {
                "name": "Spouse", "relation": "spouse",
            })
            daughter = Entry(RELATIVE_KIND, person.tokens[0], "2015-03-04", {
                "name": "Daughter", "relation": "daughter",
            })
            unlinked = Entry(RELATIVE_KIND, "unknown", "2005-02-28", {
                "name": "Unlinked", "relation": "child",
            })
            invalid = Entry(RELATIVE_KIND, person.tokens[0], "2005-02-28", {
                "name": "Invalid birth date", "relation": "son", "birth_date": "bad",
            })
            office.save(scope, (spouse, daughter, unlinked, invalid), "Test profile", "relative_saved")
            relatives = office.entries(scope, RELATIVE_KIND)

            self.assertEqual([col.label for col in birth_date_columns(view)], ["تاریخ تولد"])
            today = QDate(2026, 2, 28)
            notices = birthday_notices(view, relatives, today, 4)
            self.assertEqual([(n.name, n.relation, n.due, n.days_left) for n in notices], [
                ("Employee", "employee", "2026-02-28", 0), ("Spouse", "spouse", "2026-02-28", 0),
                ("Daughter", "daughter", "2026-03-04", 4),
            ])
            self.assertTrue(all(n.person.ref == person.ref for n in notices))
            earlier = birthday_notices(view, relatives, today.addDays(-1), 5)
            self.assertEqual([n.key for n in notices], [n.key for n in earlier])
            self.assertTrue(all(len(n.key) == 64 for n in notices))
            self.assertEqual(len(birthday_notices(view, relatives, today, 3)), 2)
