"""Transactional SQLite personnel bank and reviewed Excel ingestion."""

from collections import Counter
from dataclasses import dataclass, replace
from hashlib import sha256
import hmac
import json
from uuid import uuid4

from .audit import details, row_changes
from .import_batch import CellChange, ImportRow, _identity_kind, allowed_mapping, suggest_mapping
from .schema import COMPANION_SHEETS, FIELDS
from .state import Record, View, _protect, namespace
from .workbook import COLUMN_KEY, MAX_COL, Column, Sheet, Snapshot, SourceRow, WorkbookError, label_key, normalize


PEOPLE = "people"
NEW_COLUMN = "@new"
DB_LABEL = "بانک پایگاه داده"

SCHEMA = {
    "bank_meta": {"id", "scope", "revision", "sheet_key", "secret"},
    "bank_sheets": {"sheet", "columns", "next_number"},
    "bank_rows": {"sheet", "number", "payload"},
    "bank_ids": {"digest", "number"},
    "bank_undo": {"id", "revision", "audit_id", "fields"},
    "bank_undo_rows": {"number", "payload"},
}


def _encode(value):
    return _protect(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def _decode(data):
    return json.loads(_protect(data, decrypt=True))


def _labels(headings):
    return tuple(Column(label_key(title), title, index) for index, title in enumerate(headings, 1))


def _pack_columns(columns):
    return _encode([(col.key, col.label, col.index) for col in columns])


def _column_aliases(columns, source):
    mapped = {incoming: target for target, incoming in suggest_mapping(columns, source).items()}
    # A newly imported header remains a separate field if there is no unambiguous fit.
    return {col.key: mapped.get(col.key, NEW_COLUMN) for col in source}


def _id_fields(columns):
    return tuple((col.key, _identity_kind(col)) for col in columns if col.identity)


def _codes(values, fields):
    return {(kind, normalize(value)) for key, kind in fields if (value := values.get(key, "").strip())}


def _identity_conflict(initial, incoming):
    for kind, value in incoming:
        known = {previous for existing, previous in initial if kind == existing}
        if known and value not in known:
            return True
    return False


@dataclass(frozen=True, slots=True)
class BankPlan:
    revision: str
    columns: tuple[Column, ...]
    rows: tuple[ImportRow, ...]
    filename: str
    worksheet: str


class PersonnelBank:
    def __init__(self, store):
        self.store = store
        with store._connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS bank_meta (
                    id INTEGER PRIMARY KEY CHECK(id=1), scope TEXT NOT NULL, revision TEXT NOT NULL,
                    sheet_key TEXT NOT NULL, secret BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bank_sheets (
                    sheet TEXT PRIMARY KEY, columns BLOB NOT NULL, next_number INTEGER NOT NULL
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS bank_rows (
                    sheet TEXT NOT NULL, number INTEGER NOT NULL, payload BLOB NOT NULL,
                    PRIMARY KEY(sheet, number)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS bank_ids (
                    digest BLOB NOT NULL, number INTEGER NOT NULL, PRIMARY KEY(digest, number)
                ) WITHOUT ROWID;
                CREATE INDEX IF NOT EXISTS bank_ids_number ON bank_ids(number);
                CREATE TABLE IF NOT EXISTS bank_undo (
                    id INTEGER PRIMARY KEY CHECK(id=1), revision TEXT NOT NULL, audit_id INTEGER NOT NULL, fields BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bank_undo_rows (
                    number INTEGER PRIMARY KEY, payload BLOB
                );
            """)

    @staticmethod
    def _meta(db):
        return db.execute("SELECT scope, revision, sheet_key, secret FROM bank_meta WHERE id=1").fetchone()

    @staticmethod
    def _columns(db, sheet=PEOPLE):
        row = db.execute("SELECT columns FROM bank_sheets WHERE sheet=?", (sheet,)).fetchone()
        return tuple(Column(*col) for col in _decode(row[0])) if row else ()

    def header(self):
        with self.store._connection() as db:
            meta = self._meta(db)
            return (meta[1], self._columns(db)) if meta else ("", _labels(fa for fa, _ in FIELDS))

    def exists(self):
        with self.store._connection() as db:
            return self._meta(db) is not None

    def _create(self, db, columns, scope=None, sheet_key=None):
        revision = uuid4().hex
        db.execute("INSERT INTO bank_meta VALUES (1, ?, ?, ?, ?)",
                   (scope or sha256(uuid4().bytes).hexdigest(),
                    revision, sheet_key or "niro:people", _protect(uuid4().bytes + uuid4().bytes)))
        self._create_sheet(db, PEOPLE, columns)

    @staticmethod
    def _create_sheet(db, name, columns):
        db.execute("INSERT INTO bank_sheets VALUES (?, ?, 1)", (name, _pack_columns(columns)))

    @staticmethod
    def _require_revision(db, expected):
        meta = PersonnelBank._meta(db)
        if (meta[1] if meta else "") != expected:
            raise WorkbookError("source_changed")
        return meta

    @staticmethod
    def _touch(db):
        revision = uuid4().hex
        db.execute("UPDATE bank_meta SET revision=? WHERE id=1", (revision,))
        return revision

    @staticmethod
    def _data(values, links=()):
        return {"values": values, "links": links}

    @staticmethod
    def _digest(secret, code):
        kind, value = code
        return hmac.digest(secret, (kind + "\0" + value).encode(), "sha256")

    def _ids(self, db, secret, code):
        digest = self._digest(secret, code)
        return {row[0] for row in db.execute("SELECT number FROM bank_ids WHERE digest=?", (digest,))}

    @staticmethod
    def _next_number(db, sheet):
        row = db.execute("UPDATE bank_sheets SET next_number=next_number+1 WHERE sheet=? RETURNING next_number-1",
                         (sheet,)).fetchone()
        if row is None:
            raise WorkbookError("source_changed")
        return row[0]

    @staticmethod
    def _record(db, sheet, number):
        row = db.execute("SELECT payload FROM bank_rows WHERE sheet=? AND number=?", (sheet, number)).fetchone()
        if row is None:
            raise WorkbookError("source_changed")
        return row[0]

    def _put(self, db, sheet, number, value, id_fields, secret):
        db.execute("INSERT OR REPLACE INTO bank_rows VALUES (?, ?, ?)", (sheet, number, _encode(value)))
        if sheet == PEOPLE:
            db.execute("DELETE FROM bank_ids WHERE number=?", (number,))
            db.executemany("INSERT INTO bank_ids VALUES (?, ?)",
                           ((self._digest(secret, code), number) for code in _codes(value["values"], id_fields)))

    @staticmethod
    def _drop(db, sheet, number):
        db.execute("DELETE FROM bank_rows WHERE sheet=? AND number=?", (sheet, number))
        if sheet == PEOPLE:
            db.execute("DELETE FROM bank_ids WHERE number=?", (number,))

    @staticmethod
    def _audit_sequence(db, scope):
        return db.execute("SELECT coalesce(max(id), 0) FROM audit WHERE scope=?", (scope,)).fetchone()[0]

    def _view(self, db):
        meta = self._meta(db)
        if meta is None:
            raise WorkbookError("bank_missing")
        scope, revision, sheet_key, _ = meta
        primary = Sheet(sheet_key, DB_LABEL, PEOPLE)
        related = []

        def snapshot(sheet):
            columns = self._columns(db, sheet.part)
            rows = []
            for number, payload in db.execute("SELECT number, payload FROM bank_rows WHERE sheet=? ORDER BY number", (sheet.part,)):
                data = _decode(payload)
                values = data["values"]
                rows.append(SourceRow(number, tuple(values.get(col.key, "") for col in columns),
                                      links=tuple(data.get("links", ()))))
            return Snapshot(self.store.path, (), revision, sheet, (sheet,), columns, tuple(rows), scope)

        sheets = {row[0] for row in db.execute("SELECT sheet FROM bank_sheets")}
        for name in COMPANION_SHEETS:
            if name in sheets:
                related.append(snapshot(Sheet("niro:" + name, name, name)))
        main = replace(snapshot(primary), related=tuple(related))
        positions = [(i, col.key) for i, col in enumerate(main.columns) if col.identity]
        counts = Counter((key, value) for row in main.rows for i, key in positions if (value := normalize(row.values[i])))
        return View(main, tuple(Record(row.values, row) for row in main.rows), 0, 0, 0, counts)

    def view(self):
        with self.store._connection() as db:
            db.execute("BEGIN")
            return self._view(db)

    def create_empty(self, actor):
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_revision(db, "")
            self._create(db, _labels(fa for fa, _ in FIELDS))
            self.store.write_audit(db, actor, self._meta(db)[0], "bank_created", details(location="bank_database"))
        return self.view()

    def migrate(self, view, staff, related, actor):
        """Keep case links and snapshot effective Excel values into a new bank."""
        snapshot = view.snapshot
        if snapshot.bank_scope:
            raise WorkbookError("bank_wrong_source")
        link_counts = Counter(token for person in staff for token in person.tokens)
        links = {person.ref: tuple(value for value in person.tokens if link_counts[value] == 1) for person in staff}
        columns = snapshot.columns
        id_fields = _id_fields(columns)
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_revision(db, "")
            scope = namespace(snapshot)
            self._create(db, columns, scope, snapshot.sheet.key)
            secret = _protect(self._meta(db)[3], decrypt=True)
            for number, record in enumerate(view.records, 1):
                values = {col.key: val for col, val in zip(columns, record.values) if val}
                self._put(db, PEOPLE, number, self._data(values, links.get(record.token, ())), id_fields, secret)
            db.execute("UPDATE bank_sheets SET next_number=? WHERE sheet=?", (len(view.records) + 1, PEOPLE))
            for label, part in related.items():
                self._create_sheet(db, label, part.columns)
                db.executemany("INSERT INTO bank_rows VALUES (?, ?, ?)", (
                    (label, row.number, _encode(self._data({col.key: val for col, val in zip(part.columns, row.values) if val})))
                    for row in part.rows
                ))
                db.execute("UPDATE bank_sheets SET next_number=? WHERE sheet=?",
                           (max((row.number for row in part.rows), default=0) + 1, label))
            self.store.write_audit(db, actor, scope, "bank_migrated",
                                   details(location="bank_database", note=f"{snapshot.path.name} / {snapshot.sheet.label} / {len(view.records)}"))
        return self.view()

    def mapping(self, source):
        return _column_aliases(self.header()[1], source.columns)

    def plan(self, source, mapping, *, allow_unidentified=False):
        with self.store._connection() as db:
            db.execute("BEGIN")
            meta = self._meta(db)
            existing = self._columns(db) if meta else _labels(fa for fa, _ in FIELDS)
            existing_ids = _id_fields(existing)
            by_key = {col.key: col for col in existing}
            all_columns = list(existing)
            known = {col.key for col in source.columns}
            if set(mapping) - known:
                raise WorkbookError("bank_mapping_invalid")
            mapped = []
            used = set()
            for position, col in enumerate(source.columns):
                destination = mapping.get(col.key, "")
                if not destination:
                    continue
                if destination == NEW_COLUMN:
                    key = label_key(col.label)
                    if key in by_key:
                        key += COLUMN_KEY + "xlsx"
                    while key in by_key:
                        key += COLUMN_KEY + "xlsx"
                    target = Column(key, col.label, len(all_columns) + 1)
                    all_columns.append(target)
                    by_key[key] = target
                else:
                    target = by_key.get(destination)
                    if not target or not allowed_mapping(target, col):
                        raise WorkbookError("bank_mapping_invalid")
                if target.key in used:
                    raise WorkbookError("bank_mapping_invalid")
                used.add(target.key)
                mapped.append((position, col, target))
            if not mapped or len(all_columns) > MAX_COL:
                raise WorkbookError("bank_mapping_invalid")
            if not any(target.identity for _, _, target in mapped) and not allow_unidentified:
                raise WorkbookError("bank_id_column")

            identity_fields = tuple((index, col, dest) for index, col, dest in mapped if dest.identity)
            identifiers = [{(_identity_kind(dest), normalize(row.values[i])) for i, col, dest in identity_fields
                            if row.values[i].strip() and col.key not in row.formulas} for row in source.rows]
            repeated = Counter(code for ids in identifiers for code in ids)
            secret = _protect(meta[3], decrypt=True) if meta else b""
            matches = Counter()
            result = []
            for row, codes in zip(source.rows, identifiers):
                visible_ids = tuple(value for _, value in sorted(codes))
                if not codes and not allow_unidentified:
                    result.append(ImportRow(row.number, None, visible_ids, "conflict", reason="missing_id"))
                    continue
                if any(repeated[code] > 1 for code in codes):
                    result.append(ImportRow(row.number, None, visible_ids, "conflict", reason="duplicate_input"))
                    continue
                hits = set()
                for code in codes:
                    if meta:
                        hits.update(self._ids(db, secret, code))
                if len(hits) > 1 or len({kind for kind, _ in codes}) < len(codes):
                    result.append(ImportRow(row.number, None, visible_ids, "conflict", reason="ambiguous_match"))
                    continue
                number = next(iter(hits), None)
                before = _decode(self._record(db, PEOPLE, number))["values"] if number is not None else {}
                if number is not None:
                    matches[number] += 1
                if _identity_conflict(_codes(before, existing_ids), codes):
                    result.append(ImportRow(row.number, number, visible_ids, "conflict", reason="id_conflict"))
                    continue
                changes = []
                for index, col, target in mapped:
                    value = row.values[index]
                    original = before.get(target.key, "")
                    if not value.strip() or value == original:
                        continue
                    if target.identity and col.key in row.formulas:
                        changes.append(CellChange(target.key, original, value, "source_formula"))
                        continue
                    if target.identity and original:
                        continue
                    changes.append(CellChange(target.key, original, value))
                status = ("edit" if number is not None else "add") if any(cell.allowed for cell in changes) else "unchanged"
                result.append(ImportRow(row.number, number, visible_ids, status, tuple(changes)))
            rows = tuple(replace(row, status="conflict", reason="duplicate_target")
                         if row.target is not None and matches[row.target] > 1 and row.actionable else row for row in result)
            return BankPlan(meta[1] if meta else "", tuple(all_columns), rows, source.path.name, source.sheet.label)

    def apply(self, plan, selected, actor):
        chosen = [row for row in plan.rows if row.number in selected and row.actionable]
        if not chosen or len(chosen) != len(selected):
            raise WorkbookError("bank_mapping_invalid")
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            meta = self._require_revision(db, plan.revision)
            old_columns = self._columns(db) if meta else _labels(fa for fa, _ in FIELDS)
            touched = {cell.key for row in chosen for cell in row.changes if cell.allowed}
            present = {col.key for col in old_columns}
            fields = tuple(col for col in plan.columns if col.key in present or col.key in touched)
            id_fields = _id_fields(fields)
            if meta is None:
                self._create(db, old_columns)
                meta = self._meta(db)
            scope, _, _, protected_secret = meta
            secret = _protect(protected_secret, decrypt=True)
            db.execute("DELETE FROM bank_undo_rows")
            db.execute("UPDATE bank_sheets SET columns=? WHERE sheet=?", (_pack_columns(fields), PEOPLE))
            for row in chosen:
                number = row.target if row.target is not None else self._next_number(db, PEOPLE)
                stored = self._record(db, PEOPLE, number) if row.target is not None else None
                data = _decode(stored) if stored is not None else self._data({})
                partial = {cell.key: cell.after for cell in row.changes if cell.allowed}
                data["values"].update(partial)
                db.execute("INSERT INTO bank_undo_rows VALUES (?, ?)", (number, stored))
                self._put(db, PEOPLE, number, data, id_fields, secret)
            revision = self._touch(db)
            note = f"{plan.filename} / {plan.worksheet} / {len(chosen)}"
            self.store.write_audit(db, actor, scope, "bank_import_saved", details(location="bank_database", note=note))
            audit_id = self._audit_sequence(db, scope)
            db.execute("INSERT OR REPLACE INTO bank_undo VALUES (1, ?, ?, ?)",
                       (revision, audit_id, _pack_columns(old_columns)))
        return self.view()

    def can_undo(self):
        with self.store._connection() as db:
            meta = self._meta(db)
            status = db.execute("SELECT revision, audit_id FROM bank_undo WHERE id=1").fetchone()
            return bool(meta and status and status == (meta[1], self._audit_sequence(db, meta[0])))

    def undo(self, revision, actor):
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            meta = self._require_revision(db, revision)
            stored = db.execute("SELECT revision, audit_id, fields FROM bank_undo WHERE id=1").fetchone()
            if not meta or not stored or stored[:2] != (meta[1], self._audit_sequence(db, meta[0])):
                raise WorkbookError("bank_undo_unavailable")
            columns = tuple(Column(*col) for col in _decode(stored[2]))
            id_fields = _id_fields(columns)
            db.execute("UPDATE bank_sheets SET columns=? WHERE sheet=?", (stored[2], PEOPLE))
            secret = _protect(meta[3], decrypt=True)
            for number, payload in db.execute("SELECT number, payload FROM bank_undo_rows"):
                if payload is None:
                    self._drop(db, PEOPLE, number)
                else:
                    self._put(db, PEOPLE, number, _decode(payload), id_fields, secret)
            db.execute("DELETE FROM bank_undo")
            db.execute("DELETE FROM bank_undo_rows")
            self._touch(db)
            self.store.write_audit(db, actor, meta[0], "bank_import_undone", details(location="bank_database"))
        return self.view()

    def change(self, snapshot, operation, number, values, actor):
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            meta = self._require_revision(db, snapshot.revision)
            sheet = snapshot.sheet.part
            columns = self._columns(db, sheet)
            if not columns or set(values) - {col.key for col in columns}:
                raise WorkbookError("source_changed")
            if operation == "add":
                number = self._next_number(db, sheet)
                data = self._data({})
            else:
                data = _decode(self._record(db, sheet, number))
            previous = data["values"].copy()
            current = None
            if operation == "delete":
                self._drop(db, sheet, number)
            else:
                current = data["values"]
                current.update(values)
                secret = _protect(meta[3], decrypt=True)
                id_fields = _id_fields(columns) if sheet == PEOPLE else ()
                if sheet == PEOPLE:
                    for code in _codes(current, id_fields) - _codes(previous, id_fields):
                        if self._ids(db, secret, code) - {number}:
                            raise WorkbookError("bank_id_exists")
                self._put(db, sheet, number, data, id_fields, secret)
            self._touch(db)
            before = tuple(previous.get(col.key, "") for col in columns) if operation != "add" else None
            after = tuple(current.get(col.key, "") for col in columns) if current is not None else None
            changes = row_changes(columns, before, after, number)
            self.store.write_audit(db, actor, meta[0], "logged_" + operation, details(changes, location="bank_database"))
        return self.view()

    def bulk_edit(self, revision, edits, actor):
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            meta = self._require_revision(db, revision)
            columns = self._columns(db)
            allowed = {col.key for col in columns if not col.identity}
            changes = []
            if not edits or any(set(values) - allowed for values in edits.values()):
                raise WorkbookError("bank_mapping_invalid")
            for number, edited in edits.items():
                data = _decode(self._record(db, PEOPLE, number))
                previous = data["values"].copy()
                data["values"].update(edited)
                db.execute("UPDATE bank_rows SET payload=? WHERE sheet=? AND number=?", (_encode(data), PEOPLE, number))
                before, after = (tuple(values.get(col.key, "") for col in columns) for values in (previous, data["values"]))
                changes.extend(row_changes(columns, before, after, number))
            self._touch(db)
            self.store.write_audit(db, actor, meta[0], "batch_saved", details(changes, location="bank_database"))
        return self.view()

    def create_companion(self, revision, name, headings, values, actor):
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            meta = self._require_revision(db, revision)
            if name not in COMPANION_SHEETS or self._columns(db, name):
                raise WorkbookError("source_changed")
            columns = _labels(headings)
            self._create_sheet(db, name, columns)
            db.executemany("INSERT INTO bank_rows VALUES (?, ?, ?)", (
                (name, index, _encode(self._data({col.key: val for col, val in zip(columns, row) if val})))
                for index, row in enumerate(values, 1)
            ))
            db.execute("UPDATE bank_sheets SET next_number=? WHERE sheet=?", (len(values) + 1, name))
            self._touch(db)
            self.store.write_audit(db, actor, meta[0], "logged_profile", details(location="bank_database", note=name))
        return self.view()
