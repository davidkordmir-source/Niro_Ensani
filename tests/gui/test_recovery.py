"""Profile backup and selective restoration of sensitive local records."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import QSettings

from niro.access import Access, Account
from niro.family import FamilyStore
from niro.office import Entry, OfficeStore, Staff
from niro.recovery import (
    BackupArchive, RecoveryError, apply_pending_restore, capture_settings, make_backup,
    pending_restore, restore_employee, restore_family, stage_profile_restore,
)
from niro.state import Store, namespace
from niro.tasks import TaskSource, TaskStore
from niro.workbook import make_template, read_workbook


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = Store(self.root / "source")
        self.target = Store(self.root / "target")
        self.account = Account()

    def test_full_archive_restores_accounts_and_preferences_after_restart(self):
        admin = Access(self.source).save(Account(), "Admin", "password123", "admin", True, True)
        self.source.audit("Admin", "", "older")
        self.target.audit("Guest", "", "newer")
        settings = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        settings.setValue("language", "fa")
        settings.setValue("dashboard/compact", True)
        settings.setValue("workbook", "active.xlsx")
        destination = self.root / "archive.nirobackup"
        with self.assertRaises(PermissionError):
            make_backup(self.source, self.account, destination, settings=capture_settings(settings))
        make_backup(self.source, admin, destination, settings=capture_settings(settings))
        settings.setValue("language", "en")
        settings.setValue("dashboard/replaced", 42)
        settings.setValue("workbook", "new-active.xlsx")

        with BackupArchive(destination) as backup:
            stage_profile_restore(self.target, self.account, backup)
        self.assertTrue(pending_restore(self.target.directory))
        self.assertEqual(self.target.audit_entries("")[0][2], "newer")
        previous = apply_pending_restore(self.target.directory, settings)
        self.assertFalse(pending_restore(self.target.directory))
        self.assertTrue(previous.is_file())
        self.assertIsNone(apply_pending_restore(self.target.directory, settings))
        self.assertIsNotNone(Access(self.target).authenticate("Admin", "password123"))
        self.assertEqual(settings.value("language"), "fa")
        self.assertFalse(settings.contains("dashboard/replaced"))
        self.assertEqual(settings.value("workbook"), "new-active.xlsx")
        with BackupArchive(previous) as backup:
            self.assertEqual(backup.settings["language"], "en")

    def test_restore_one_case_or_staff_preserves_others_and_copies_attachments(self):
        make_template(self.root / "book.xlsx")
        snapshot = read_workbook(self.root / "book.xlsx")
        scope = namespace(snapshot)
        office = OfficeStore(self.source)
        source_families = FamilyStore(self.source)
        target_office = OfficeStore(self.target)
        target_families = FamilyStore(self.target)
        source_tasks = TaskStore(self.source)
        target_tasks = TaskStore(self.target)
        staff = Staff("row:2", "Person", 2, ("employee_a",), (), ())
        another = Staff("row:3", "Another", 3, ("employee_b",), (), ())
        entry = Entry("notes", staff.tokens[0], "2026-10-10", {"title": "Letter"})
        office.save(scope, (entry,), "Admin", "saved", attachment=b"private letter")
        office.save(scope, (Entry("notes", another.tokens[0], entry.day, {"title": "Unrelated"}),), "Admin", "saved")
        receipt = "9" * 32
        case = source_families.save(self.account, {"full_name": "Family", "national_id": "0012345678"},
                                    {"payments": [{"receipt_id": receipt, "receipt_name": "payslip.pdf"}]},
                                    receipts={receipt: b"mock payslip"})
        employee_task = source_tasks.create(self.account, "Employee follow-up",
                                            source=TaskSource("employee", scope, staff.tokens[0]))
        family_task = source_tasks.create(self.account, "Family follow-up",
                                          source=TaskSource("family", subject=case.key))
        existing_link = TaskSource("reminder", scope, staff.tokens[0], reference="date")
        source_tasks.create(self.account, "Older calculation", source=existing_link)
        saved = target_tasks.create(self.account, "Current calculation", source=existing_link)
        source_tasks.create(self.account, "Unrelated work",
                            source=TaskSource("employee", scope, another.tokens[0]))
        destination = self.root / "archive.nirobackup"
        make_backup(self.source, self.account, destination, snapshot, include_workbook=True)
        with BackupArchive(destination) as backup:
            copy = self.root / "copy.xlsx"
            backup.copy_workbook(copy)
            self.assertEqual(copy.read_bytes(), snapshot.path.read_bytes())
            with self.assertRaises(PermissionError):
                restore_employee(self.target, Account(key="delegated"), backup, scope, (staff,), staff)
            with self.assertRaises(RecoveryError):
                restore_employee(self.target, self.account, backup, scope, (staff, staff), staff)
            self.assertEqual(restore_employee(self.target, self.account, backup, scope, (staff, another), staff), 2)
            self.assertEqual(restore_employee(self.target, self.account, backup, scope, (staff, another), staff), 0)
            self.assertEqual(target_office.entries(scope, "notes"), (entry,))
            self.assertEqual(target_office.attachment(scope, entry), b"private letter")
            restored = restore_family(self.target, self.account, backup, case.key)
            self.assertEqual(target_families.receipt(self.account, restored, receipt), b"mock payslip")
            self.assertCountEqual(target_tasks.list(self.account), (employee_task, family_task, saved))
            with self.assertRaises(RecoveryError):
                restore_family(self.target, self.account, backup, case.key)

    def test_archive_roundtrip_failure_keeps_previous_copy(self):
        path = self.root / "archive.nirobackup"
        make_backup(self.source, self.account, path)
        previous = path.read_bytes()
        with patch("niro.recovery._unpack_file", side_effect=RecoveryError("invalid_backup")):
            with self.assertRaises(RecoveryError):
                make_backup(self.source, self.account, path)
        self.assertEqual(path.read_bytes(), previous)
        with BackupArchive.open_for(self.source, self.account, path) as verified:
            self.assertTrue(verified.database.exists())
        self.assertEqual(self.source.audit_entries("")[0][2], "profile_backup_opened")
        path.write_bytes(previous[:len(previous) // 2])
        with self.assertRaises(RecoveryError):
            BackupArchive.open_for(self.source, self.account, path)
        self.assertFalse(pending_restore(self.source.directory))

    def test_rejects_bad_archive_and_reserved_destination(self):
        broken = self.root / "bad.nirobackup"
        broken.write_bytes(b"not an archive")
        with self.assertRaises(RecoveryError):
            BackupArchive(broken)
        with self.assertRaises(RecoveryError):
            make_backup(self.source, self.account, self.source.path)
