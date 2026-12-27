"""Per-bank report designs and permission-checked offline export jobs."""

from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .access import Access, visible_view
from .audit import details, field_changes, message
from .catalog import report_filename
from .filters import NO_VALUE, OPERATORS, Rule, filter_records
from .locale import translate
from .reports import DOC_TYPES, PALETTES, Report, export
from .state import _protect, namespace
from .workbook import WorkbookError

BATCH_TYPES = (".docx", ".xlsx", ".pdf")


@dataclass(frozen=True, slots=True)
class Design:
    title: str
    keys: tuple[str, ...]
    rules: tuple[Rule, ...] = ()
    any_rule: bool = False
    style: str = "formal"
    extension: str = ".xlsx"

    def validate(self, allowed):
        if (not self.title.strip() or len(self.title) > 160 or self.style not in PALETTES
                or self.extension not in DOC_TYPES or type(self.any_rule) is not bool):
            raise ValueError("Invalid report template")
        if not self.keys or len(set(self.keys)) != len(self.keys):
            raise WorkbookError("select_columns_error")
        if not set(self.keys) <= allowed or any(rule.key not in allowed for rule in self.rules):
            # A missing rule must never turn a restricted report into an unrestricted one.
            raise WorkbookError("missing_rule_column")
        for rule in self.rules:
            if (rule.operator not in OPERATORS or not isinstance(rule.value, str) or not isinstance(rule.upper, str)
                    or rule.operator not in NO_VALUE and not rule.value.strip()
                    or rule.operator in ("between", "calendar_between") and not rule.upper.strip()):
                raise WorkbookError("need_filter")


class ReportStudio:
    """Bind designs to an authenticated session and immutable source snapshot."""

    def __init__(self, store, account, view, language, private_columns):
        self.store = store
        self.account = account
        self.view = view
        self.scope = namespace(view.snapshot)
        self.language = language
        # Apply the standard projection without copying every record on the UI thread.
        schema = replace(view, snapshot=replace(view.snapshot, rows=()), records=(), identity_counts=Counter())
        permitted = visible_view(schema, account, private_columns)
        self.allowed = {column.key for column in permitted.snapshot.columns}
        self.actor = account.name or translate(language, "local_guest")

    def _authorize(self, db, *, writing=False):
        Access.require_session(db, self.account)
        if writing and not self.account.exports:
            raise PermissionError

    @staticmethod
    def _init(db):
        db.execute("""CREATE TABLE IF NOT EXISTS report_templates (
            scope TEXT NOT NULL, owner TEXT NOT NULL, uid TEXT NOT NULL, payload BLOB NOT NULL,
            PRIMARY KEY (scope, owner, uid)
        ) WITHOUT ROWID""")

    def saved(self):
        designs = {}
        with self.store._connection() as db:
            self._authorize(db)
            self._init(db)
            for uid, blob in db.execute("SELECT uid,payload FROM report_templates WHERE scope=? AND owner=?",
                                        (self.scope, self.account.key)):
                try:
                    value = json.loads(_protect(blob, decrypt=True))
                    if (value["scope"], value["owner"], value["uid"]) != (self.scope, self.account.key, uid):
                        continue
                    data = value["design"]
                    data["keys"] = tuple(data["keys"])
                    data["rules"] = tuple(Rule(**item) for item in data["rules"])
                    design = Design(**data)
                    design.validate(self.allowed)
                except (KeyError, TypeError, AttributeError, ValueError, WorkbookError, OSError):
                    # Keep inaccessible or outdated designs intact, but hide all of their contents.
                    continue
                designs[uid] = design
        return dict(sorted(designs.items(), key=lambda pair: pair[1].title.casefold()))

    def save(self, design, uid=None):
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._authorize(db)
            self._init(db)
            design.validate(self.allowed)
            if uid and not db.execute("SELECT 1 FROM report_templates WHERE scope=? AND owner=? AND uid=?",
                                      (self.scope, self.account.key, uid)).fetchone():
                raise PermissionError
            uid = uid or uuid4().hex
            data = {"scope": self.scope, "owner": self.account.key, "uid": uid, "design": asdict(design)}
            blob = _protect(json.dumps(data, ensure_ascii=False).encode())
            db.execute("INSERT OR REPLACE INTO report_templates VALUES (?,?,?,?)",
                       (self.scope, self.account.key, uid, blob))
            self.store.write_audit(db, self.actor, self.scope, "template_saved", details(location="reports", note=uid))
        return uid

    def delete(self, uid):
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._authorize(db)
            self._init(db)
            cursor = db.execute("DELETE FROM report_templates WHERE scope=? AND owner=? AND uid=?",
                                (self.scope, self.account.key, uid))
            if not cursor.rowcount:
                raise PermissionError
            self.store.write_audit(db, self.actor, self.scope, "template_deleted", details(location="reports", note=uid))

    def _report(self, design):
        columns = self.view.snapshot.columns
        positions = {column.key: index for index, column in enumerate(columns)}
        indexes = tuple(positions[key] for key in design.keys)
        headers = tuple(columns[index].title(self.language) for index in indexes)
        matched = filter_records(self.view.records, columns, rules=design.rules, any_rule=design.any_rule)
        rows = tuple(tuple(record.values[index] for index in indexes) for record in matched)
        return Report(design.title, headers, rows, self.language, design.style)

    def export_one(self, design, path):
        return self._write((design,), (design.extension,), Path(path), batch=False)

    def export_batch(self, designs, formats, folder):
        if not formats or not designs or not set(formats) <= set(BATCH_TYPES):
            raise ValueError("Select reports and output formats")
        name = "Niro-" + datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:6]
        return self._write(tuple(designs), tuple(dict.fromkeys(formats)), Path(folder) / name, batch=True)

    def _write(self, designs, formats, target, *, batch):
        with self.store._connection() as db:
            self._authorize(db, writing=True)
        for design in designs:
            design.validate(self.allowed)
        if not batch and target.suffix.lower() != formats[0]:
            raise ValueError("Mismatched extension")
        if target.resolve().is_relative_to(self.store.directory.resolve()):
            raise WorkbookError("protected_destination")
        source = self.view.snapshot.path
        if target.resolve() == source.resolve() or source.exists() and target.exists() and target.samefile(source):
            raise WorkbookError("cannot_overwrite_source")

        # Complete every writer first. A failed batch never replaces an existing report.
        with TemporaryDirectory(dir=target.parent, prefix=".niro-") as directory:
            stage = Path(directory) / "reports"
            stage.mkdir(mode=0o700)
            log = []
            for index, design in enumerate(designs, 1):
                report = self._report(design)
                for suffix in formats:
                    # Leave room for the staging path on older Windows installations.
                    name = f"{index:02} " + report_filename(design.title[:80], suffix, "Report") if batch else target.name
                    export(report, stage / name)
                    log.append(details(field_changes(design.title, {}, {"save_copy": name}), location="reports",
                                       note=message("audit_written_rows", count=len(report.rows))))
                del report
            with self.store._connection() as db:
                db.execute("BEGIN IMMEDIATE")
                self._authorize(db, writing=True)
                for event in log:
                    self.store.write_audit(db, self.actor, self.scope, "logged_export", event)
                if batch:
                    stage.rename(target)
                else:
                    os.replace(stage / target.name, target)
        return target
