from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import xlsxwriter

from niro.access import Access, Account, visible_view
from niro.state import Store, namespace
from niro.workbook import WorkbookError, normalize, read_workbook, update_workbook_cells


class LocalAccessTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = Store(self.root / "data")
        self.book = self.root / "test.xlsx"
        with xlsxwriter.Workbook(self.book) as file:
            page = file.add_worksheet("Roster")
            page.write_row(0, 0, ("Name", "National ID", "Custom private", "Department"))
            page.write_row(1, 0, ("Test staff", "0012345678", "SHOULD-WITHHOLD", "Finance"))
            page.write_row(2, 0, ("Second staff", "0034567890", "CLASSIFIED", "HR"))
        self.view = self.store.view(read_workbook(self.book))

    def test_passwords_role_changes_and_reviewable_projection(self):
        access = Access(self.store)
        owner = access.save(Account(), "Owner", "owner-test-password", "reader", False, False)
        self.assertTrue(owner.manages)
        editor = access.save(owner, "Desk", "desk-test-password", "editor", False, True)
        self.assertIsNone(access.authenticate("Desk", "wrong"))
        self.assertEqual(access.authenticate("desk", "desk-test-password"), editor)
        self.assertNotIn(b"desk-test-password", self.store.path.read_bytes())
        private = self.view.snapshot.columns[2].key
        masked = visible_view(self.view, editor, {private})
        self.assertEqual(tuple(col.label for col in masked.snapshot.columns), ("Name", "Department"))
        self.assertEqual(masked.records[0].source.values, ("Test staff", "Finance"))
        self.assertNotIn("CLASSIFIED", repr(masked))
        self.assertTrue(editor.edits and editor.exports and not editor.sees_sensitive)
        with self.assertRaisesRegex(WorkbookError, "access_denied"):
            access.save(editor, "Ghost", "test-long-password", "admin", True, True)
        with self.assertRaisesRegex(WorkbookError, "last_admin"):
            access.save(owner, owner.name, "", "reader", True, False, key=owner.key)
        access.remove(owner, editor)
        self.assertIsNone(access.authenticate("Desk", "desk-test-password"))
        self.assertIn("account_removed", tuple(entry[2] for entry in self.store.audit_entries(namespace(self.view.snapshot))))

    def test_batch_change_and_dated_recovery_are_atomic(self):
        initial = self.book.read_bytes()
        snapshot = self.view.snapshot
        field = snapshot.columns[-1].key
        original_backup = lambda data: self.store.backup(self.book, data)
        updated = update_workbook_cells(snapshot, {2: {field: "Sales"}, 3: {field: "Sales"}}, original_backup)
        self.assertEqual([record.values[-1] for record in updated.rows], ["Sales", "Sales"])
        changed = self.book.read_bytes()
        with self.assertRaisesRegex(WorkbookError, "source_changed"):
            update_workbook_cells(snapshot, {2: {field: "Blocked"}}, original_backup)
        self.assertEqual(self.book.read_bytes(), changed)
        with self.assertRaisesRegex(WorkbookError, "source_changed"):
            update_workbook_cells(updated, {2: {field: "Blocked"}, 550: {field: "Missing"}}, original_backup)
        self.assertEqual(self.book.read_bytes(), changed)
        versions = self.store.versions(self.book)
        self.assertEqual(len(versions), 1)
        recovery = self.root / "recovered.xlsx"
        self.store.copy_version(self.book, versions[0], recovery)
        self.assertEqual(recovery.read_bytes(), initial)

    def test_managers_can_only_delegate_to_their_own_users_within_their_grants(self):
        access = Access(self.store)
        primary = access.save(Account(), "Primary", "primary-test-password", "admin", True, True)
        admin = access.save(primary, "Limited admin", "admin-test-password", "admin", False, False,
                            workbook_write=False)
        manager = access.save(primary, "Finance manager", "manager-test-password", "manager", False, True,
                              workbook_write=False, deletion=False)
        other = access.save(primary, "Other user", "other-test-password", "editor", True, True)
        member = access.save(manager, "Assigned editor", "member-test-password", "editor", False, False,
                             workbook_write=False, deletion=False)
        self.assertTrue(primary.primary and primary.deletes)
        self.assertTrue(admin.manages and not admin.reviews_history and not admin.exports and not admin.writes_workbook)
        self.assertEqual(member.supervisor, manager.key)
        self.assertEqual({item.key for item in access.managed_accounts(manager)}, {manager.key, member.key})
        self.assertTrue(member.edits and not member.writes_workbook and not member.deletes)
        with self.assertRaisesRegex(WorkbookError, "access_denied"):
            access.save(manager, member.name, "", "editor", True, False, key=member.key)
        with self.assertRaisesRegex(WorkbookError, "access_denied"):
            access.save(manager, other.name, "another-test-password", "reader", False, False, key=other.key)
        with self.assertRaisesRegex(WorkbookError, "access_denied"):
            access.save(admin, "Higher privilege", "another-test-password", "admin", False, False)
        with self.assertRaisesRegex(WorkbookError, "access_denied"):
            access.remove(admin, primary)
        access.save(manager, member.name, "", member.role, False, False, key=member.key, enabled=False)
        self.assertIsNone(access.authenticate(member.name, "member-test-password"))
        access.save(manager, member.name, "", member.role, False, False, key=member.key, enabled=True)
        with self.assertRaisesRegex(WorkbookError, "current_password_invalid"):
            access.change_password(member, "wrong", "changed-test-password")
        access.change_password(member, "member-test-password", "changed-test-password")
        self.assertIsNone(access.authenticate(member.name, "member-test-password"))
        self.assertEqual(access.authenticate(member.name, "changed-test-password"), member)
        events = self.store.audit_entries(namespace(self.view.snapshot))
        self.assertEqual(events[0][3]["changes"], [[member.name, "password", None, {"key": "audit_password_changed"}]])
        self.assertNotIn("changed-test-password", repr(events))
        self.assertNotIn(b"changed-test-password", self.store.path.read_bytes())

    def test_legacy_accounts_and_history_still_open(self):
        salt = b"fixture-salt"
        secret = "original-test-password"
        with self.store._connection() as db:
            db.execute("""CREATE TABLE accounts (
                key TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, sensitive INTEGER NOT NULL,
                exports INTEGER NOT NULL, salt BLOB NOT NULL, verifier BLOB NOT NULL
            ) WITHOUT ROWID""")
            for name, role in (("Z first admin", "admin"), ("A later admin", "admin"), ("Original editor", "editor")):
                db.execute("INSERT INTO accounts VALUES (?,?,?,?,?,?,?)",
                           (normalize(name), name, role, 0, 0, salt, Access._verifier(secret, salt)))
                self.store.write_audit(db, "Z first admin", "", "account_saved", name)
        access = Access(self.store)
        self.assertTrue(access.authenticate("Z first admin", secret).primary)
        self.assertTrue(access.authenticate("A later admin", secret).sees_sensitive)
        editor = access.authenticate("Original editor", secret)
        self.assertTrue(editor.writes_workbook and not editor.sees_sensitive)
        scope = namespace(self.view.snapshot)
        latest, middle = self.store.audit_page(scope, limit=2)
        self.assertEqual(self.store.audit_detail(scope, latest[0]), "Original editor")
        self.assertEqual(len(self.store.audit_page(scope, before=middle[0], limit=2)), 1)

    def test_personnel_history_contains_exact_cell_values_for_local_changes(self):
        department = self.view.snapshot.columns[-1].key
        record = self.view.records[0]
        after = self.store.change(self.view, "edit", record, {department: "Operations"}, actor="Test editor")
        self.assertEqual(after.records[0].values[-1], "Operations")
        self.store.clear_record(after.snapshot, after.records[0], actor="Test admin")
        restored, edited = self.store.audit_entries(namespace(self.view.snapshot))
        self.assertEqual(edited[1:3], ("Test editor", "logged_edit"))
        self.assertEqual(edited[3]["changes"], [["Test staff · #2", "Department", "Finance", "Operations"]])
        self.assertEqual(restored[3]["changes"], [["Test staff · #2", "Department", "Operations", "Finance"]])
