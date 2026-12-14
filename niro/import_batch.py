"""Plan and apply an identity-based Excel update, with revision-checked undo."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from hashlib import sha256
import json

from .state import View, _protect, namespace
from .workbook import (
    Column, Snapshot, WorkbookError, normalize, restore_workbook_revision, update_workbook_batch,
)


_PERSONNEL = {
    "کد پرسنلی", "شماره پرسنلی", "شناسه پرسنلی", "personnel id", "employee id",
    "employee number", "employee code", "personnel number", "staff id",
}


def _identity_kind(column: Column):
    name = normalize(column.label)
    if name in {"کد ملی", "national id"}:
        return "national"
    if name in _PERSONNEL:
        return "personnel"
    return "generic" if column.identity else ""


def allowed_mapping(target, source):
    if target.identity:
        destination, incoming = _identity_kind(target), _identity_kind(source)
        return not incoming or destination == incoming or "generic" in (destination, incoming)
    return not source.identity


def suggest_mapping(target_columns, source_columns):
    """Match unambiguous headers, including the built-in Persian and English aliases."""
    proposals = {}
    for target in target_columns:
        labels = {normalize(target.label), normalize(target.title("en"))}
        matches = [source for source in source_columns
                   if labels & {normalize(source.label), normalize(source.title("en"))}
                   and allowed_mapping(target, source)]
        kind = _identity_kind(target)
        if not matches and kind in {"national", "personnel"}:
            matches = [source for source in source_columns if _identity_kind(source) == kind]
        if len(matches) == 1:
            proposals[target.key] = matches[0].key
    counts = Counter(proposals.values())
    return {key: value for key, value in proposals.items() if counts[value] == 1}


@dataclass(frozen=True)
class CellChange:
    key: str
    before: str
    after: str
    reason: str = ""

    @property
    def allowed(self):
        return not self.reason


@dataclass(frozen=True)
class ImportRow:
    number: int
    target: int | None
    identifiers: tuple[str, ...]
    status: str
    changes: tuple[CellChange, ...] = ()
    reason: str = ""

    @property
    def actionable(self):
        return self.status in {"add", "edit"}


@dataclass(frozen=True)
class ImportPlan:
    target: Snapshot
    rows: tuple[ImportRow, ...]


def plan_import(view: View, source: Snapshot, mapping: dict[str, str]) -> ImportPlan:
    """Compare by mapped identifiers. Blanks, formula cells and local edits are preserved."""
    target = view.snapshot
    dest_keys = {col.key: col for col in target.columns}
    incoming_keys = {col.key: col for col in source.columns}
    ids = {key for key in mapping if key in dest_keys and dest_keys[key].identity}
    if (not ids or len(set(mapping.values())) != len(mapping) or mapping.keys() - dest_keys.keys()
            or set(mapping.values()) - incoming_keys.keys()
            or any(not allowed_mapping(dest_keys[key], incoming_keys[value]) for key, value in mapping.items())):
        raise ValueError("Invalid column mapping")
    dest_positions = {col.key: index for index, col in enumerate(target.columns)}
    src_positions = {col.key: index for index, col in enumerate(source.columns)}
    current = {row.number: row for row in target.rows}
    visible = {record.source.number: record for record in view.records if record.source}
    index = defaultdict(set)
    for row in target.rows:
        for key in ids:
            value = normalize(row.values[dest_positions[key]])
            if value:
                index[key, value].add(row.number)
    for record in view.records:
        if record.overlay:
            identity = record.source.number if record.source else record.token
            for key in ids:
                value = normalize(record.values[dest_positions[key]])
                if value:
                    index[key, value].add(identity)

    def identifiers(row):
        return {key: normalize(row.values[src_positions[other]]) for key, other in mapping.items()
                if key in ids and other not in row.formulas and row.values[src_positions[other]].strip()}

    incoming_ids = {row.number: identifiers(row) for row in source.rows}
    duplicates = Counter(pair for values in incoming_ids.values() for pair in values.items())
    planned = []
    matched = Counter()
    for row in source.rows:
        codes = incoming_ids[row.number]
        display = tuple(codes.values())
        hits = set().union(*(index[pair] for pair in codes.items()))
        matched.update(number for number in hits if number in current)
        target_row = None
        if not codes:
            reason = "missing_id"
        elif any(duplicates[pair] > 1 for pair in codes.items()):
            reason = "duplicate_input"
        elif len(hits) > 1:
            reason = "ambiguous_match"
        else:
            match = next(iter(hits), None)
            target_row = current.get(match)
            if match is not None and (target_row is None or match not in visible):
                reason = "local_record"
            elif target_row and any(
                key in target_row.formulas
                or any(recorded and recorded != value for recorded in (
                    normalize(target_row.values[dest_positions[key]]),
                    normalize(visible[match].values[dest_positions[key]]),
                ))
                for key, value in codes.items()
            ):
                reason = "id_conflict"
            else:
                reason = ""
        number = target_row.number if target_row else None
        if reason:
            planned.append(ImportRow(row.number, number, display, "conflict", reason=reason))
            continue
        record = visible.get(number)
        changes = []
        for key, incoming in mapping.items():
            value = row.values[src_positions[incoming]]
            before = target_row.values[dest_positions[key]] if target_row else ""
            if not value.strip() and incoming not in row.formulas:
                continue
            if incoming in row.formulas:
                skip = "source_formula"
            elif key in ids and target_row:
                if normalize(before) == normalize(value):
                    continue
                skip = "keep_identity"
            elif value == before:
                continue
            elif target_row and key in target_row.formulas:
                skip = "target_formula"
            elif record and record.overlay and key in record.overlay.changes:
                skip = "local_value"
            else:
                skip = ""
            changes.append(CellChange(key, before, value, skip))
        allowed = any(change.allowed for change in changes)
        status = ("edit" if target_row else "add") if allowed else "unchanged"
        planned.append(ImportRow(row.number, number, display, status, tuple(changes)))
    rows = (replace(row, status="conflict", reason="duplicate_target")
            if row.actionable and row.target is not None and matched[row.target] > 1 else row for row in planned)
    return ImportPlan(target, tuple(rows))


class ImportBatches:
    """The undo record is durable before Excel is replaced and usable only for its resulting hash."""

    def __init__(self, store):
        self.store = store
        with store._connection() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS import_batches (
                    workbook TEXT NOT NULL, after_revision TEXT NOT NULL,
                    before_revision TEXT NOT NULL, before_payload BLOB NOT NULL,
                    sheet_scope TEXT NOT NULL, local_signature BLOB NOT NULL,
                    PRIMARY KEY (workbook, after_revision)
                ) WITHOUT ROWID
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(import_batches)")}
            if "sheet_scope" not in columns:
                db.execute("ALTER TABLE import_batches ADD COLUMN sheet_scope TEXT NOT NULL DEFAULT ''")
            if "local_signature" not in columns:
                db.execute("ALTER TABLE import_batches ADD COLUMN local_signature BLOB NOT NULL DEFAULT X''")

    def _local_signature(self, scope):
        # Workbook synchronization can refresh overlay anchors, which does not represent a new local edit.
        overlays = sorted((item.uid, item.kind, item.changes) for item in self.store._load(scope))
        return sha256(json.dumps(overlays, ensure_ascii=False, sort_keys=True).encode()).digest()

    def available(self, snapshot):
        key = self.store.backup_path(snapshot.path).stem
        scope = namespace(snapshot)
        with self.store._connection() as db:
            row = db.execute(
                "SELECT local_signature FROM import_batches WHERE workbook = ? AND after_revision = ? AND sheet_scope = ?",
                (key, snapshot.revision, scope),
            ).fetchone()
        return bool(row and self._local_signature(scope) == _protect(row[0], decrypt=True))

    def apply(self, plan: ImportPlan, selected: set[int]):
        snapshot = plan.target
        chosen = tuple(item for item in plan.rows if item.number in selected and item.actionable)
        if not chosen or len(chosen) != len(selected):
            raise ValueError("Unreviewed or ineligible rows")
        edits, additions = {}, []
        for item in chosen:
            changes = {change.key: change.after for change in item.changes if change.allowed}
            if item.target is None:
                additions.append(changes)
            else:
                edits[item.target] = changes
        workbook = self.store.backup_path(snapshot.path).stem
        scope = namespace(snapshot)

        def stage(payload, after):
            protected = _protect(payload)
            signature = _protect(self._local_signature(scope))
            with self.store._connection() as db:
                db.execute("DELETE FROM import_batches WHERE workbook = ? AND after_revision != ?",
                           (workbook, snapshot.revision))
                db.execute("INSERT OR REPLACE INTO import_batches VALUES (?, ?, ?, ?, ?, ?)",
                           (workbook, after.revision, snapshot.revision, protected, scope, signature))

        return update_workbook_batch(snapshot, edits, additions,
                                     lambda payload: self.store.backup(snapshot.path, payload), stage=stage)

    def undo(self, snapshot):
        key = self.store.backup_path(snapshot.path).stem
        scope = namespace(snapshot)
        with self.store._connection() as db:
            saved = db.execute(
                """SELECT before_revision, before_payload, local_signature FROM import_batches
                   WHERE workbook = ? AND after_revision = ? AND sheet_scope = ?""",
                (key, snapshot.revision, scope),
            ).fetchone()
        if saved is None or self._local_signature(scope) != _protect(saved[2], decrypt=True):
            raise WorkbookError("source_changed")
        previous, payload, _ = saved
        raw = _protect(payload, decrypt=True)
        if sha256(raw).hexdigest() != previous:
            raise WorkbookError("invalid_workbook")
        return restore_workbook_revision(snapshot, raw, lambda data: self.store.backup(snapshot.path, data))
