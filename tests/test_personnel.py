from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from niro.personnel import consolidate, portraits, read_tables, workbook_bytes
from niro.workbook import read_workbook


class PersonnelTests(unittest.TestCase):
    def test_portrait_ambiguity(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            for name in ("علي.png", "زهرا.jpg", "مریم.png", "مریم.jpg", "خالی.png"):
                (folder / name).touch()
            people = [SimpleNamespace(name=name, tokens=("id",)) for name in ("علی", "زهرا", "زهرا", "مریم")]
            matches, skipped = portraits(people, folder)
            self.assertEqual(matches, [(people[0], folder / "علي.png")])
            self.assertEqual(len(skipped), 4)

    def test_choices(self):
        records = [("a", {"id": "۰۱", "city": "x"}), ("b", {"id": "01", "city": "y", "name": "z"}),
                   ("c", {}), ("d", {"id": ""})]
        def run(choice):
            return consolidate(records, "id", lambda *args: choice)
        self.assertEqual(len(run("both")), 4)
        self.assertEqual(len(run("merge")), 3)
        self.assertEqual(run("merge")[0][1], {"id": "۰۱", "city": "x", "name": "z"})
        self.assertEqual(run("replace")[0], records[1])
        self.assertEqual(run("skip")[0], records[0])
        self.assertIsNone(run(None))

    def test_roundtrip(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "data.xlsx"
            path.write_bytes(workbook_bytes({"id": "ID", "name": "Name"},
                                            [("a", {"id": "001", "name": "=example"})]))
            headers, rows = read_tables([path])
            self.assertEqual(rows[0][1]["id"], "001")
            self.assertEqual(rows[0][1]["name"], "=example")
            self.assertFalse(read_workbook(path).rows[0].formulas)
