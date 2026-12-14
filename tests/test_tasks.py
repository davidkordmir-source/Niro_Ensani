from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from niro.access import Access, Account
from niro.state import Store
from niro.tasks import TaskSource, TaskStore
from niro.workbook import WorkbookError


class TaskTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name))
        self.access = Access(self.store)
        self.tasks = TaskStore(self.store, self.access)

    def test_persistent_links_and_stale_changes(self):
        actor = Account()
        person = TaskSource("employee", "workbook-a", "employee-token")
        renewal = TaskSource("contract", person.scope, person.subject, "contract-reference")
        other = TaskSource("employee", "workbook-b", person.subject)
        task = self.tasks.create(actor, "تمدید قرارداد", source=renewal, due="2026-03-21")
        self.tasks.create(actor, "پروندهٔ دیگر", source=other)
        self.assertEqual(self.tasks.lookup(actor, renewal), task)
        self.assertEqual(self.tasks.create(actor, "عنوان تازه", source=renewal), task)

        new_owner = TaskStore(Store(self.store.directory))
        updated = new_owner.save(actor, task, title=task.title, assignee="", due="2026-03-21",
                                 status="done", notes="مدارک آماده شد", outcome="تمدید شد")
        self.assertEqual(updated.revision, task.revision + 1)
        self.assertEqual(self.tasks.list(actor, source=person, status="done"), (updated,))
        with self.assertRaisesRegex(WorkbookError, "^task_conflict$"):
            self.tasks.save(actor, task, title=task.title, assignee="", due="", status="open",
                            notes="", outcome="")
        when, _, action, payload = self.store.audit_entries(person.scope)[0]
        self.assertTrue(when)
        self.assertEqual(action, "task_saved")
        self.assertTrue(any(change[1] == "task_outcome" for change in payload["changes"]))

    def test_idempotent_creation_under_concurrency(self):
        source = TaskSource("request", "", "family-key", "request-key")
        with ThreadPoolExecutor(max_workers=2) as workers:
            pending = [workers.submit(self.tasks.create, Account(), f"Task {index}", source=source)
                       for index in range(2)]
            first, second = (item.result() for item in pending)
        self.assertEqual(first, second)
        self.assertEqual(self.tasks.list(Account(), source=TaskSource("family", "", source.subject)), (first,))
        self.assertEqual(len(self.store.audit_entries("")), 1)

    def test_permissions_use_live_accounts(self):
        owner = self.access.save(Account(), "Owner", "sample-owner-password", "admin", True, True)
        manager = self.access.save(owner, "Manager", "sample-manager-password", "manager", True, False)
        editor = self.access.save(manager, "Editor", "sample-editor-password", "editor", True, False)
        reader = self.access.save(owner, "Reader", "sample-reader-password", "reader", False, False)
        unrelated = self.access.save(owner, "Unrelated", "sample-unrelated-password", "editor", True, False)
        self.assertEqual({account.key for account in self.tasks.assignees(manager)}, {manager.key, editor.key})
        with self.assertRaisesRegex(WorkbookError, "^invalid_task_assignee$"):
            self.tasks.create(manager, "Invalid assignment", assignee=unrelated.key)
        task = self.tasks.create(manager, "متن خصوصی", assignee=editor.key)
        self.assertEqual(self.tasks.get(editor, task.id), task)
        self.assertEqual(self.tasks.list(unrelated), ())
        with self.assertRaisesRegex(WorkbookError, "^access_denied$"):
            self.tasks.list(reader)
        self.access.save(manager, editor.name, "", "editor", False, False, key=editor.key)
        with self.assertRaisesRegex(WorkbookError, "^access_denied$"):
            self.tasks.get(editor, task.id)
        self.assertEqual(self.tasks.get(owner, task.id), task)
