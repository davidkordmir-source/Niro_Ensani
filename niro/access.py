"""Offline accounts and workbook projections for the active session."""

from dataclasses import dataclass, replace
from hashlib import pbkdf2_hmac
from hmac import compare_digest
from os import urandom

from .audit import details, field_changes, message
from .schema import FIELDS
from .workbook import WorkbookError, normalize


ROLES = ("admin", "manager", "editor", "reader")
_ACCOUNT_COLUMNS = (
    "key, name, role, sensitive, exports, supervisor, enabled, editing, workbook_write, deletion, is_primary"
)
_PRIVATE = {"کد ملی", "تاریخ تولد", "محل تولد", "محل سکونت", "نام پدر", "تاهل و فرزند", "شماره موبایل",
            "شماره موبایل داخلی", "شماره تماس ضروری", "شماره گذرنامه", "تاریخ انقضاء گذرنامه", "هزینه اضافه کاری",
            "هزینه ماموریت", "هزینه شیفت", "شماره حساب", "شماره شبا", "سطح دسترسی", "تاریخ سطح دسترسی",
            "وضعیت مسکن", "پروژه ملکی", "بیماری خاص", "توضیحات"}
SENSITIVE = frozenset(normalize(label) for fa, en in FIELDS if fa in _PRIVATE for label in (fa, en)) | frozenset(
    map(normalize, ("حقوق", "آدرس", "نشانی", "کد پستی", "موبایل", "national number", "salary", "address",
                    "personal email", "bank account", "health", "medical", "رضایت شغلی")))


@dataclass(frozen=True, slots=True)
class Account:
    key: str = ""
    name: str = ""
    role: str = "admin"
    sensitive: bool = True
    export: bool = True
    supervisor: str = ""
    enabled: bool = True
    editing: bool = True
    workbook_write: bool = True
    deletion: bool = True
    primary: bool = False

    @property
    def manages(self):
        return self.enabled and self.role == "admin"

    @property
    def manages_accounts(self):
        return self.enabled and self.role in ("admin", "manager")

    @property
    def controls_source(self):
        return self.manages and self.sees_sensitive

    @property
    def reviews_history(self):
        return self.manages and self.sees_sensitive

    @property
    def edits(self):
        return self.enabled and (self.primary or self.role != "reader" and self.editing)

    @property
    def sees_sensitive(self):
        return self.enabled and (self.primary or self.sensitive)

    @property
    def exports(self):
        return self.enabled and (self.primary or self.export)

    @property
    def writes_workbook(self):
        return self.edits and (self.primary or self.workbook_write)

    @property
    def deletes(self):
        return self.edits and self.sees_sensitive and (self.primary or self.deletion)

    @property
    def grants(self):
        return self.edits, self.sees_sensitive, self.exports, self.writes_workbook, self.deletes

    @property
    def assignable_roles(self):
        if self.manages:
            return ROLES if self.primary or not self.key else ROLES[1:]
        return ("editor", "reader") if self.manages_accounts else ()

    def can_manage(self, target):
        if not self.manages_accounts or self.key == target.key or target.primary:
            return False
        if self.manages:
            return self.primary or target.role != "admin"
        return target.role in self.assignable_roles and target.supervisor == self.key


class Access:
    def __init__(self, store):
        self.store = store
        with store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS accounts (
                key TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, sensitive INTEGER NOT NULL,
                exports INTEGER NOT NULL, salt BLOB NOT NULL, verifier BLOB NOT NULL
            ) WITHOUT ROWID""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(accounts)")}
            for name, definition in (
                ("supervisor", "TEXT NOT NULL DEFAULT ''"), ("enabled", "INTEGER NOT NULL DEFAULT 1"),
                ("editing", "INTEGER NOT NULL DEFAULT 1"), ("workbook_write", "INTEGER NOT NULL DEFAULT 1"),
                ("deletion", "INTEGER NOT NULL DEFAULT 1"), ("is_primary", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE accounts ADD COLUMN {name} {definition}")
            if "is_primary" not in columns:
                self._migrate_administrators(db)

    @staticmethod
    def _migrate_administrators(db):
        admins = {key for key, in db.execute("SELECT key FROM accounts WHERE role='admin'")}
        if admins:
            creators = db.execute("SELECT actor FROM audit WHERE operation='account_saved' ORDER BY id")
            primary = next((key for actor, in creators if (key := normalize(actor)) in admins), min(admins))
            db.execute("UPDATE accounts SET sensitive=1, exports=1, is_primary=(key=?) WHERE role='admin'", (primary,))

    @staticmethod
    def _accounts(db):
        return {row[0]: Account(*row) for row in db.execute(f"SELECT {_ACCOUNT_COLUMNS} FROM accounts ORDER BY role, name")}

    def accounts(self):
        with self.store._connection() as db:
            return tuple(self._accounts(db).values())

    @classmethod
    def require_session(cls, db, actor):
        """Refuse stale grants, disabled logins and guest access after first setup."""
        if not actor or not actor.enabled:
            raise PermissionError("access_denied")
        configured = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='accounts'").fetchone()
        accounts = cls._accounts(db) if configured else {}
        if (accounts or actor.key) and accounts.get(actor.key) != actor:
            raise PermissionError("access_denied")
        return actor

    def sign_in(self, username, password):
        """Audit interactive sign-ins without storing attempted names or secrets."""
        account = self.authenticate(username, password)
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if account:
                self.require_session(db, account)
            self.store.write_audit(db, account.name if account else "", "",
                                   "session_opened" if account else "session_rejected", details(location="access"))
        return account

    def managed_accounts(self, actor):
        with self.store._connection() as db:
            accounts = self._accounts(db)
        current = accounts.get(actor.key)
        if current is None or not current.manages_accounts:
            return ()
        return tuple(target for target in accounts.values() if current.key == target.key or current.can_manage(target))

    @staticmethod
    def _verifier(password, salt):
        return pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 600_000)

    def authenticate(self, username, password):
        with self.store._connection() as db:
            row = db.execute(f"SELECT {_ACCOUNT_COLUMNS}, salt, verifier FROM accounts WHERE key=? AND enabled=1",
                             (normalize(username),)).fetchone()
        if row and compare_digest(self._verifier(password, row[-2]), row[-1]):
            return Account(*row[:-2])
        return None

    def save(self, actor, name, password, role, sensitive, export, *, key=None, supervisor=None,
             enabled=None, editing=None, workbook_write=None, deletion=None):
        name = name.strip()
        login = normalize(name)
        if not login or role not in ROLES or (key is None or password) and not 8 <= len(password) <= 256:
            raise WorkbookError("invalid_account")
        salt = urandom(24) if password else None
        verifier = self._verifier(password, salt) if salt else None
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            accounts = self._accounts(db)
            current = accounts.get(actor.key) if accounts else actor if actor.manages and not actor.key else None
            if not current or not current.manages_accounts:
                raise WorkbookError("access_denied")
            prior = accounts.get(key) if key is not None else None
            if key is not None and (not prior or login != key):
                raise WorkbookError("invalid_account")
            if key is None and login in accounts:
                raise WorkbookError("duplicate_account")
            if prior and prior.primary and (role != "admin" or enabled is not None and not enabled):
                raise WorkbookError("last_admin")
            if prior and not current.can_manage(prior):
                raise WorkbookError("access_denied")

            if not accounts:
                target = Account(login, name, primary=True)
            else:
                if role not in current.assignable_roles:
                    raise WorkbookError("access_denied")
                base = prior or Account()
                parent = base.supervisor if supervisor is None else supervisor
                if current.role == "manager":
                    if supervisor not in (None, current.key):
                        raise WorkbookError("access_denied")
                    parent = current.key
                if role in ("admin", "manager"):
                    parent = ""
                if parent and (parent not in accounts or accounts[parent].role != "manager"):
                    raise WorkbookError("access_denied")
                target = Account(
                    login, name, role, bool(sensitive), bool(export), parent,
                    base.enabled if enabled is None else bool(enabled),
                    base.editing if editing is None else bool(editing),
                    base.workbook_write if workbook_write is None else bool(workbook_write),
                    base.deletion if deletion is None else bool(deletion),
                )
                if any(wants and not allowed for wants, allowed in zip(replace(target, enabled=True).grants, current.grants)):
                    raise WorkbookError("access_denied")

            if prior:
                db.execute("""UPDATE accounts SET name=?, role=?, sensitive=?, exports=?, supervisor=?, enabled=?,
                           editing=?, workbook_write=?, deletion=? WHERE key=?""",
                           (target.name, target.role, target.sensitive, target.export, target.supervisor, target.enabled,
                            target.editing, target.workbook_write, target.deletion, key))
                if salt:
                    db.execute("UPDATE accounts SET salt=?, verifier=? WHERE key=?", (salt, verifier, key))
            else:
                db.execute(f"""INSERT INTO accounts ({_ACCOUNT_COLUMNS}, salt, verifier)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (target.key, target.name, target.role, target.sensitive, target.export, target.supervisor,
                     target.enabled, target.editing, target.workbook_write, target.deletion, target.primary, salt, verifier))

            changes = field_changes(name, self._settings(prior, accounts), self._settings(target, accounts))
            if prior and prior.role == "manager" and target.role != "manager":
                changes.extend(self._detach(db, accounts, prior))
            if password:
                changes.append((name, "password", None, message("audit_password_changed" if prior else "audit_password_set")))
            if changes:
                self.store.write_audit(db, current.name or name, "", "account_saved", details(changes, location="access"))
        return target

    def remove(self, actor, account):
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            accounts = self._accounts(db)
            current, target = accounts.get(actor.key), accounts.get(account.key)
            if not current or not target or not current.can_manage(target):
                raise WorkbookError("access_denied")
            changes = field_changes(target.name, self._settings(target, accounts), {})
            changes.extend(self._detach(db, accounts, target))
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='report_templates'").fetchone():
                db.execute("DELETE FROM report_templates WHERE owner=?", (target.key,))
            db.execute("DELETE FROM accounts WHERE key=?", (target.key,))
            self.store.write_audit(db, current.name, "", "account_removed", details(changes, location="access"))

    @staticmethod
    def _settings(account, accounts):
        if account is None:
            return {}
        return {
            "login_name": account.name, "role": message("role_primary" if account.primary else "role_" + account.role),
            "account_supervisor": accounts[account.supervisor].name if account.supervisor in accounts else "",
            "account_enabled": bool(account.enabled),
            **dict(zip(("allow_edit", "read_private", "allow_export", "allow_workbook", "allow_deletion"),
                       map(bool, replace(account, enabled=True).grants))),
        }

    @staticmethod
    def _detach(db, accounts, manager):
        if manager.role != "manager":
            return []
        db.execute("UPDATE accounts SET supervisor='' WHERE supervisor=?", (manager.key,))
        return [(item.name, "account_supervisor", manager.name, "")
                for item in accounts.values() if item.supervisor == manager.key]

    def change_password(self, actor, current, new):
        if not 8 <= len(new) <= 256:
            raise WorkbookError("invalid_account")
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT name, salt, verifier FROM accounts WHERE key=? AND enabled=1", (actor.key,)).fetchone()
            if not row or not compare_digest(self._verifier(current, row[1]), row[2]):
                raise WorkbookError("current_password_invalid")
            salt = urandom(24)
            db.execute("UPDATE accounts SET salt=?, verifier=? WHERE key=?", (salt, self._verifier(new, salt), actor.key))
            changes = [(row[0], "password", None, message("audit_password_changed"))]
            self.store.write_audit(db, row[0], "", "account_saved", details(changes, location="access"))


def visible_view(view, account, private_columns=()):
    """Keep private fields out of data models, exported records and search catalogs."""
    if not account.enabled:
        raise PermissionError("access_denied")
    if view is None or account.sees_sensitive:
        return view
    private = set(private_columns) | SENSITIVE
    snapshot = view.snapshot
    indices = tuple(index for index, column in enumerate(snapshot.columns)
                    if column.key not in private and normalize(column.label) not in private)
    columns = tuple(snapshot.columns[index] for index in indices)
    keys = {column.key for column in columns}

    def values(row):
        return tuple(row[index] for index in indices)

    rows = {row.number: replace(row, values=values(row.values), formulas=row.formulas & keys) for row in snapshot.rows}
    def overlay(record):
        item = record.overlay
        return replace(item, anchor={key: text for key, text in item.anchor.items() if key in keys},
                       changes={key: text for key, text in item.changes.items() if key in keys},
                       unique_ids={key: text for key, text in item.unique_ids.items() if key in keys}) if item else None

    records = tuple(replace(person, values=values(person.values), source=rows[person.source.number] if person.source else None,
                            overlay=overlay(person)) for person in view.records)
    counts = type(view.identity_counts)({item: count for item, count in view.identity_counts.items() if item[0] in keys})
    return replace(view, snapshot=replace(snapshot, columns=columns, rows=tuple(rows.values()), related=()),
                   records=records, identity_counts=counts)
