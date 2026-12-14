"""Private, linked follow-up work for the local personnel profile."""

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from uuid import uuid4

from .access import Access
from .audit import details, field_changes, message
from .state import _protect
from .workbook import WorkbookError, normalize


STATUSES = ("open", "in_progress", "done", "cancelled")
SOURCE_KINDS = frozenset(("manual", "employee", "contract", "reminder", "birthday", "family", "request", "visit"))
_SOURCE_GROUPS = {
    "employee": frozenset(("employee", "contract", "reminder", "birthday")),
    "family": frozenset(("family", "request", "visit")),
}


@dataclass(frozen=True, slots=True)
class TaskSource:
    kind: str = "manual"
    scope: str = ""
    subject: str = ""
    reference: str = ""

    def __post_init__(self):
        if self.kind not in SOURCE_KINDS or any(not isinstance(value, str) or len(value) > 1024
                                               for value in (self.scope, self.subject, self.reference)):
            raise WorkbookError("invalid_task")
        if self.kind == "manual" and (self.scope or self.subject or self.reference):
            raise WorkbookError("invalid_task")
        if self.kind != "manual" and not self.subject:
            raise WorkbookError("invalid_task")

    def index_key(self):
        if self.reference:
            fields = (self.kind, self.scope, self.subject, self.reference)
            return sha256(json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        return None

    def includes(self, link):
        kinds = _SOURCE_GROUPS.get(self.kind, (self.kind,)) if not self.reference else (self.kind,)
        return (link.kind in kinds and self.scope == link.scope and self.subject == link.subject
                and (not self.reference or link.reference == self.reference))


@dataclass(frozen=True, slots=True)
class FollowUp:
    id: str
    title: str
    source: TaskSource
    assignee: str
    due: str
    status: str
    notes: str
    outcome: str
    revision: int
    creator: str
    created: str
    updated: str


def _validate(title, due, status, notes, outcome):
    if any(not isinstance(item, str) for item in (title, due, status, notes, outcome)):
        raise WorkbookError("invalid_task")
    title, due, notes, outcome = (text.strip() for text in (title, due, notes, outcome))
    if (not 0 < len(title) <= 200 or status not in STATUSES
            or len(notes) > 32767 or len(outcome) > 32767):
        raise WorkbookError("invalid_task")
    if due:
        try:
            if date.fromisoformat(due).isoformat() != due:
                raise ValueError
        except ValueError as error:
            raise WorkbookError("invalid_task") from error
    return title, due, status, notes, outcome


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _can_view(actor, accounts, task):
    if actor.manages or actor.key == task.creator or actor.key == task.assignee:
        return True
    if not actor.manages_accounts:
        return False
    return any(key in accounts and actor.can_manage(accounts[key]) for key in (task.creator, task.assignee))


class TaskStore:
    """Store tasks and their activity history in the profile database."""

    def __init__(self, store, access=None):
        self.store = store
        self.access = access if access is not None else Access(store)
        with store._connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS followup_tasks (
                task_key TEXT PRIMARY KEY, source_key TEXT UNIQUE, revision INTEGER NOT NULL,
                payload BLOB NOT NULL
            ) WITHOUT ROWID""")

    def _context(self, db, actor, *, edit=False):
        accounts = self.access._accounts(db)
        current = accounts.get(actor.key)
        if not accounts and not actor.key and actor.manages:
            current = actor
        if not current or not current.sees_sensitive or (edit and not current.edits):
            raise WorkbookError("access_denied")
        return current, accounts

    @staticmethod
    def _assignees(actor, accounts):
        return tuple(sorted((account for account in accounts.values()
                             if account.sees_sensitive and account.edits
                             and (actor.key == account.key or actor.can_manage(account))),
                            key=lambda account: normalize(account.name)))

    def assignees(self, actor):
        with self.store._connection() as db:
            current, accounts = self._context(db, actor)
        return self._assignees(current, accounts) if current.edits else ()

    def list(self, actor, *, source=None, status=None, assignee=None):
        if status is not None and status not in STATUSES:
            raise WorkbookError("invalid_task")
        with self.store._connection() as db:
            current, accounts = self._context(db, actor)
            tasks = (self._decode(*row) for row in db.execute(
                "SELECT task_key, revision, payload FROM followup_tasks"))
            visible = [task for task in tasks if _can_view(current, accounts, task)
                       and (source is None or source.includes(task.source))
                       and (status is None or status == task.status)
                       and (assignee is None or assignee == task.assignee)]
        return tuple(sorted(visible, key=lambda task: (task.due or "9999-12-31", task.created, task.id)))

    def get(self, actor, task_id):
        with self.store._connection() as db:
            current, accounts = self._context(db, actor)
            task = self._read(db, "task_key", task_id)
            return task if task is not None and _can_view(current, accounts, task) else None

    def lookup(self, actor, source):
        index = source.index_key()
        with self.store._connection() as db:
            current, accounts = self._context(db, actor)
            task = self._read(db, "source_key", index) if index is not None else None
            return task if task is not None and _can_view(current, accounts, task) else None

    def create(self, actor, title, *, source=None, assignee="", due="", notes=""):
        source = source if source is not None else TaskSource()
        title, due, status, notes, outcome = _validate(title, due, "open", notes, "")
        index = source.index_key()
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current, accounts = self._context(db, actor, edit=True)
            if index is not None and (existing := self._read(db, "source_key", index)):
                if not _can_view(current, accounts, existing):
                    raise WorkbookError("access_denied")
                return existing
            self._check_assignment(current, accounts, assignee)
            timestamp = _now()
            task = FollowUp(uuid4().hex, title, source, assignee, due, status, notes, outcome,
                            1, current.key, timestamp, timestamp)
            db.execute("INSERT INTO followup_tasks VALUES (?, ?, ?, ?)",
                       (task.id, index, task.revision, self._encode(task)))
            self._audit(db, current, accounts, task)
        return task

    def save(self, actor, task, *, title, assignee, due, status, notes, outcome):
        title, due, status, notes, outcome = _validate(title, due, status, notes, outcome)
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current, accounts = self._context(db, actor, edit=True)
            prior = self._read(db, "task_key", task.id)
            if prior is not None and not _can_view(current, accounts, prior):
                raise WorkbookError("access_denied")
            if prior is None or prior.revision != task.revision:
                raise WorkbookError("task_conflict")
            if assignee != prior.assignee:
                self._check_assignment(current, accounts, assignee)
            result = replace(prior, title=title, assignee=assignee, due=due, status=status,
                             notes=notes, outcome=outcome)
            if result == prior:
                return prior
            result = replace(result, revision=prior.revision + 1, updated=_now())
            db.execute("UPDATE followup_tasks SET revision=?, payload=? WHERE task_key=?",
                       (result.revision, self._encode(result), prior.id))
            self._audit(db, current, accounts, result, prior)
        return result

    @classmethod
    def _check_assignment(cls, actor, accounts, assignee):
        if assignee != "" and assignee not in {account.key for account in cls._assignees(actor, accounts)}:
            raise WorkbookError("invalid_task_assignee")

    @staticmethod
    def _encode(task):
        data = asdict(task)
        del data["id"], data["revision"]
        return _protect(json.dumps(data, ensure_ascii=False).encode())

    @staticmethod
    def _decode(key, revision, payload):
        data = json.loads(_protect(payload, decrypt=True))
        data["source"] = TaskSource(**data["source"])
        return FollowUp(id=key, revision=revision, **data)

    @classmethod
    def _read(cls, db, column, value):
        row = db.execute(f"SELECT task_key, revision, payload FROM followup_tasks WHERE {column}=?",
                         (value,)).fetchone()
        return cls._decode(*row) if row else None

    def _audit(self, db, actor, accounts, task, prior=None):
        def fields(item):
            if item is None:
                return {}
            assignee = accounts.get(item.assignee)
            return {
                "task_title": item.title,
                "task_assignee": assignee.name if assignee else item.assignee,
                "task_due": item.due,
                "task_status": message("task_status_" + item.status),
                "task_notes": item.notes,
                "task_outcome": item.outcome,
            }

        changes = field_changes(task.id, fields(prior), fields(task))
        self.store.write_audit(db, actor.name, task.source.scope, "task_saved" if prior else "task_added",
                               details(changes, location="workdesk"))
