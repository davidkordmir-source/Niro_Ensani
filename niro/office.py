"""Local personnel dossiers, deadline queries and workbook quality checks."""

from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
import json
from uuid import uuid4

from PySide6.QtCore import QDate

from .access import Access, Account
from .audit import details, field_changes, message
from .record_fields import date_from_text, is_date_column
from .state import _protect
from .workbook import WorkbookError, normalize


EVENT_TYPES = ("transfer", "promotion", "training", "contract", "document", "note", "loan", "housing", "project", "stay", "family", "score")
_ENTRY_FIELDS = {
    "profile": {
        "title": "field_title", "type": "field_kind", "notes": "field_note", "due": "expiry", "file": "attachment",
    },
    "punch": {"in": "clock_in", "out": "clock_out"},
    "shift": {
        "start": "shift_start", "end": "shift_end", "grace": "grace",
        "weekdays": "working_days", "holidays": "audit_holidays",
    },
    "leave": {"end": "date_last", "minutes": "leave_minutes", "note": "field_note"},
    "allowance": {"end": "date_last", "minutes": "allowance_minutes"},
    "birthday_relative": {"name": "birthday_person_name", "relation": "birthday_relation",
                          "birth_date": "birthday_birth_date"},
}


def _entry_values(kind, day, data):
    values = {"form_date": day} if day else {}
    for key, value in data.items():
        if kind == "profile" and key == "type":
            value = message("event_" + value)
        elif kind == "birthday_relative" and key == "relation":
            value = message("birthday_" + value)
        elif value is not None and (kind, key) in (("punch", "in"), ("punch", "out"), ("shift", "start"), ("shift", "end")):
            hour, minute = divmod(value % 1440, 60)
            time = f"{hour:02}:{minute:02}"
            value = message("audit_next_day", time=time) if value >= 1440 else time
        elif kind == "leave" and key == "minutes" and value == 0:
            value = message("leave_day")
        elif kind == "shift" and key == "weekdays":
            value = [message("audit_weekday_" + str(day)) for day in value]
        values[_ENTRY_FIELDS.get(kind, {}).get(key, key)] = value
    return values


def iso_day(day):
    return day.toString("yyyy-MM-dd")


def _digest(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Staff:
    ref: str
    name: str
    row: int
    tokens: tuple[str, ...]
    codes: tuple[str, ...]
    values: tuple[str, ...]

    def label(self, row_text):
        return (self.name or row_text) + (" · " + self.codes[0] if self.codes else " · " + row_text if self.name else "")


def roster(view):
    columns = view.snapshot.columns
    names = {normalize(col.title("en")): i for i, col in enumerate(columns)}
    full = next((names[name] for name in ("full name", "نام و نام خانوادگی", "employee name", "name") if name in names), None)
    parts = tuple(names[name] for name in ("first name", "last name") if name in names)
    identifiers = sorted(((i, col.key, "national" if "ملی" in col.label or "national" in normalize(col.label) else "personnel")
                          for i, col in enumerate(columns) if col.identity), key=lambda item: item[2] != "personnel")

    def fingerprint(values):
        # Column order changes preserve the reference. Duplicate rows stay distinct from stored dossiers.
        return _digest("row", *sorted((col.key, normalize(value)) for col, value in zip(columns, values) if normalize(value)))

    managed = bool(view.snapshot.bank_scope)
    base = {} if managed else {row.number: fingerprint(row.values) for row in view.snapshot.rows}
    repeats = Counter(base.values())
    result = []
    for number, row in enumerate(view.records, 1):
        name = (row.values[full] if full is not None else "") or " ".join(row.values[i] for i in parts).strip()
        codes, keys = [], []
        if row.source:
            for i, column, kind in identifiers:
                raw = row.source.values[i].strip()
                value = normalize(raw)
                if value and view.identity_counts[column, value] == 1:
                    codes.append(raw)
                    if not managed:
                        keys.append(_digest(kind, value))
            if managed:
                keys.extend(row.source.links)
                keys.append(_digest("bank-person", view.snapshot.bank_scope, row.source.number))
            else:
                previous = base[row.source.number]
                if repeats[previous] == 1:
                    keys.append(previous)
        elif row.overlay:
            keys.append(_digest("local", row.overlay.uid))
        result.append(Staff(row.token, name, row.source.number if row.source else number,
                            tuple(dict.fromkeys(keys)), tuple(dict.fromkeys(codes)), row.values))
    return tuple(result)


@dataclass(frozen=True, slots=True)
class Entry:
    kind: str
    subject: str
    day: str
    data: dict
    key: str = field(default_factory=lambda: uuid4().hex)
    # Derived from SQLite without loading the file. Older entries did not always store a filename.
    has_attachment: bool | None = field(default=None, compare=False)


class OfficeStore:
    def __init__(self, store, *, account=None):
        self.store = store
        self._account = account
        with store._connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS office (
                scope TEXT NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL, entry_key TEXT NOT NULL,
                day TEXT NOT NULL, data BLOB NOT NULL, attachment BLOB,
                PRIMARY KEY (scope, kind, subject, entry_key)
            ) WITHOUT ROWID""")
            db.execute("CREATE INDEX IF NOT EXISTS office_dates ON office(scope, kind, day)")

    def _authorize(self, db, permission="sees_sensitive"):
        # Resolve the current account within the transaction. An unnamed local profile
        # is valid only until the first administrator has been configured.
        actor = self._account() if callable(self._account) else self._account
        try:
            current = Access.require_session(db, actor if self._account is not None else Account())
        except PermissionError as error:
            raise WorkbookError("access_denied") from error
        if not current or not current.sees_sensitive or not getattr(current, permission):
            raise WorkbookError("access_denied")
        return current

    def require_access(self):
        with self.store._connection() as db:
            return self._authorize(db)

    def entries(self, scope, kind, people=None, start="", end="9999-12-31"):
        with self.store._connection() as db:
            db.execute("BEGIN")
            self._authorize(db)
            query = """SELECT subject, entry_key, day, data, attachment IS NOT NULL FROM office
                WHERE scope=? AND kind=? AND day BETWEEN ? AND ?"""
            args = [scope, kind, start, end]
            if people is not None and len(people) <= 500:
                if not people:
                    return ()
                query += " AND subject IN (" + ",".join("?" for _ in people) + ")"
                args.extend(people)
            cursor = db.execute(query + " ORDER BY day DESC, entry_key DESC", args)
            return tuple(Entry(kind, subject, day, json.loads(_protect(data, decrypt=True)), key, bool(has_file))
                         for subject, key, day, data, has_file in cursor if people is None or subject in people)

    def save(self, scope, entries, actor, action, detail="", *, attachment=None, subjects=None, baseline=None):
        if not entries:
            return
        content = _protect(b"\x01" + attachment) if attachment is not None else None
        subjects = subjects or {}
        changes = []
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = self._authorize(db, "edits").name or actor
            for item in entries:
                identity = scope, item.kind, item.subject, item.key
                saved = self._saved(db, identity)
                previous = saved or ("", baseline or {})
                before = _entry_values(item.kind, *previous)
                after = _entry_values(item.kind, item.day, item.data)
                subject = subjects.get(item.subject) or item.subject
                if item.day and item.kind == "punch" and isinstance(subject, str):
                    subject = " · ".join(filter(None, (subject, item.day)))
                changes.extend(field_changes(subject, before, after))
                if attachment is not None and saved and before.get("attachment") == after.get("attachment"):
                    changes.append((subject, "attachment", before.get("attachment"), message("audit_attachment_replaced")))
                db.execute("""INSERT INTO office VALUES (?,?,?,?,?,?,?)
                    ON CONFLICT(scope,kind,subject,entry_key) DO UPDATE SET
                    day=excluded.day, data=excluded.data, attachment=coalesce(excluded.attachment,office.attachment)""",
                    (*identity, item.day, _protect(json.dumps(item.data, ensure_ascii=False).encode()), content))
            payload = details(changes, location="scope_local", note=detail)
            if len(entries) == 1 and entries[0].kind in ("profile", "photo", "birthday_relative"):
                payload["profile_token"] = entries[0].subject
            self.store.write_audit(db, actor, scope, action, payload)

    def remove(self, scope, entry, actor, action, *, subject=""):
        identity = scope, entry.kind, entry.subject, entry.key
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = self._authorize(db, "deletes").name or actor
            saved = self._saved(db, identity)
            if not saved:
                return
            db.execute("DELETE FROM office WHERE scope=? AND kind=? AND subject=? AND entry_key=?",
                       identity)
            changes = field_changes(subject or entry.subject, _entry_values(entry.kind, *saved), {})
            payload = details(changes, location="scope_local")
            if entry.kind in ("profile", "photo", "birthday_relative"):
                payload["profile_token"] = entry.subject
            self.store.write_audit(db, actor, scope, action, payload)

    def open_profile(self, scope, tokens, actor):
        """Record one intentional profile view, never background reminders or file contents."""
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._authorize(db)
            payload = details(location="dossiers")
            if tokens:
                payload["profile_token"] = tokens[0]
            self.store.write_audit(db, current.name or actor, scope, "dossier_opened", payload)
        people = set(tokens)
        photos = self.entries(scope, "photo", people)
        image = self.attachment(scope, photos[0]) if len(photos) == 1 else None
        return self.entries(scope, "profile", people), image, self.entries(scope, "birthday_relative", people)

    def profile_changes(self, scope, tokens, labels, *, before=None, limit=250):
        """Read a bounded page of the local audit, without crossing account or bank boundaries.

        Version 3.5.1 stored display subjects only. Match those records by exact unique
        coded labels, never by name alone, a row number or a substring.
        """
        rows = []
        with self.store._connection() as db:
            db.execute("BEGIN")
            self._authorize(db, "reviews_history")
            events = db.execute("""SELECT id, created, actor, operation, detail FROM audit
                WHERE scope=? AND id < ? AND operation IN
                ('dossier_saved','dossier_removed','birthday_relative_saved','birthday_relative_removed',
                 'logged_edit','logged_add','logged_restore','batch_saved','logged_reset')
                ORDER BY id DESC LIMIT ?""", (scope, before if before is not None else 2**63 - 1, limit + 1))
            for index, (key, when, actor, operation, data) in enumerate(events):
                if index == limit:
                    return tuple(rows), key + 1
                payload = json.loads(_protect(data, decrypt=True))
                if not isinstance(payload, dict):
                    continue
                token = payload.get("profile_token")
                for subject, field, previous, current in payload.get("changes", ()):
                    linked = token in tokens if token else isinstance(subject, str) and subject in labels
                    if linked:
                        rows.append((when, actor, operation, field, previous, current))
        return tuple(rows), None

    @staticmethod
    def _saved(db, identity):
        saved = db.execute("SELECT day, data FROM office WHERE scope=? AND kind=? AND subject=? AND entry_key=?",
                           identity).fetchone()
        return (saved[0], json.loads(_protect(saved[1], decrypt=True))) if saved else None

    def attachment(self, scope, entry):
        with self.store._connection() as db:
            db.execute("BEGIN")
            self._authorize(db, "sees_sensitive" if entry.kind == "photo" else "exports")
            row = db.execute("SELECT attachment FROM office WHERE scope=? AND kind=? AND subject=? AND entry_key=?",
                             (scope, entry.kind, entry.subject, entry.key)).fetchone()
        if not row or row[0] is None:
            raise WorkbookError("missing_attachment")
        return _protect(row[0], decrypt=True)[1:]


def deadline_column(column):
    caption = normalize(column.label)
    return (any(word in caption for word in ("پایان قرارداد", "اتمام قرارداد", "انقضا", "سررسید", "معتبر تا",
                                              "تاریخ ارتقا", "موعد ارتقا", "expiry", "expiration", "contract end",
                                              "promotion date", "promotion due", "due date", "valid until"))
            or "اعتبار" in caption and is_date_column(caption))


@dataclass(frozen=True, slots=True)
class Reminder:
    person: Staff
    title: str
    due: str
    reference: str
    kind: str = "reminder"
    missing_file: str = ""
    column: str = ""


def has_file(event):
    return event.has_attachment if event.has_attachment is not None else bool(event.data.get("file"))


def reminders(view, staff, events, today, lead, date_columns, required, required_files=()):
    limit = today.addDays(lead)
    since = tuple((i, column) for i, column in enumerate(view.snapshot.columns) if column.key in date_columns)
    mandatory = tuple((i, column) for i, column in enumerate(view.snapshot.columns) if column.key in required)
    counts = Counter(key for person in staff for key in person.tokens)
    people = {key: person for person in staff for key in person.tokens if counts[key] == 1}
    # Per-account choices require at least one actual attachment of a chosen type.
    # An ambiguous token must never satisfy another person's requirement.
    events = tuple(events)
    expected = frozenset(required_files) & {"document", "contract"}
    attached = {(people[event.subject].ref, event.data["type"]) for event in events
                if event.subject in people and event.data.get("type") in expected and has_file(event)}
    notices = []
    for person in staff:
        for kind in sorted(expected):
            if (person.ref, kind) not in attached:
                notices.append(Reminder(person, "", "", _digest("missing-file", kind), missing_file=kind))
        for i, column in since:
            day = date_from_text(person.values[i])
            if day.isValid() and day <= limit:
                title = normalize(column.label)
                kind = "contract" if "قرارداد" in title or "contract" in title else "reminder"
                notices.append(Reminder(person, column.label, iso_day(day), _digest("column", column.key), kind, column=column.key))
        for i, column in mandatory:
            if not person.values[i].strip():
                notices.append(Reminder(person, column.label, "", _digest("required", column.key), column=column.key))
    for event in events:
        due = date_from_text(event.data.get("due", ""))
        person = people.get(event.subject)
        if person and due.isValid() and due <= limit:
            kind = "contract" if event.data.get("type") == "contract" else "reminder"
            notices.append(Reminder(person, event.data["title"], iso_day(due), event.key, kind))
    return tuple(sorted(notices, key=lambda item: (not item.due, item.due, item.person.name, item.title)))


def workbook_issues(view):
    """Inspect raw workbook data while keeping row numbers useful in Excel."""
    snapshot = view.snapshot
    identities = tuple((i, field) for i, field in enumerate(snapshot.columns) if field.identity)
    dates = tuple((i, field) for i, field in enumerate(snapshot.columns) if is_date_column(field.label) or deadline_column(field))
    same_rows = Counter(tuple(map(normalize, row.values)) for row in snapshot.rows)
    issues = []
    for row in snapshot.rows:
        if identities and not any(row.values[i].strip() for i, _ in identities):
            issues.append((row.number, "missing_id", "", ""))
        for i, field in identities:
            value = normalize(row.values[i])
            if value and view.identity_counts[field.key, value] > 1:
                issues.append((row.number, "duplicate_id", field.label, row.values[i]))
        for i, field in dates:
            value = row.values[i].strip()
            if value and not date_from_text(value).isValid():
                issues.append((row.number, "bad_date", field.label, value))
        if same_rows[tuple(map(normalize, row.values))] > 1:
            issues.append((row.number, "duplicate_row", "", ""))
    return tuple(issues)


def preview_edits(snapshot, field, old, new, *, trim=False):
    found = next(((i, col.key) for i, col in enumerate(snapshot.columns) if col.key == field), None)
    if found is None:
        return ()
    index, key = found
    changes = []
    for item in snapshot.rows:
        current = item.values[index]
        if key in item.formulas or (not trim and normalize(current) != normalize(old)):
            continue
        planned = current.strip() if trim else new
        if planned != current:
            changes.append((item.number, current, planned))
    return tuple(changes)
