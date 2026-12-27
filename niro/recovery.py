"""Private profile archives and recovery of local case records."""

from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from struct import pack, unpack
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from . import __version__
from .access import Access
from .audit import details
from .bank import SCHEMA as BANK_SCHEMA
from .family import FamilyStore
from .state import _protect, namespace
from .tasks import TaskSource, TaskStore
from .workbook import stamp

BACKUP_SUFFIX = ".nirobackup"
_PROFILE = "profile.sqlite"
_MANIFEST = "manifest.json"
_WORKBOOK = "workbook.xlsx"
_PENDING = ".pending-recovery"
_PREFS = "preferences.json"
_STORAGE = "dpapi" if os.name == "nt" else "local"
_CHUNK = 4 * 1024 * 1024
_FORMAT = 1
_SETTING_KEYS = frozenset(("name", "language", "theme", "font", "bank/source", "ui/reducedmotion"))
_SETTING_PREFIXES = ("analytics/", "dashboard/", "formfields/", "office/")
_SCHEMA = {
    **BANK_SCHEMA,
    "report_templates": {"scope", "owner", "uid", "payload"},
    "overlays": {"workbook", "uid", "payload"},
    "audit": {"id", "created", "actor", "scope", "operation", "detail"},
    "accounts": {"key", "name", "role", "sensitive", "exports", "salt", "verifier"},
    "office": {"scope", "kind", "subject", "entry_key", "day", "data", "attachment"},
    "family_cases": {"case_key", "revision", "payload"},
    "family_receipts": {"case_key", "receipt_key", "payload"},
    "followup_tasks": {"task_key", "source_key", "revision", "payload"},
    "import_batches": {"workbook", "after_revision", "before_revision", "before_payload"},
}
_OPTIONAL_COLUMNS = {
    "accounts": {"supervisor", "enabled", "editing", "workbook_write", "deletion", "is_primary"},
    "import_batches": {"sheet_scope", "local_signature"},
}


class RecoveryError(Exception):
    """The operation could not safely read, create, or restore an archive."""


def can_backup(account):
    return account.controls_source and account.exports and (account.primary or not account.key)


def can_restore_records(account):
    return can_backup(account) and account.edits


def can_restore_profile(account):
    return can_restore_records(account) and account.deletes


def _authorize(store, account, permission):
    with store._connection() as db:
        _require(permission(Access.require_session(db, account)))


def _require(allowed):
    if not allowed:
        raise PermissionError


@contextmanager
def _temporary_file(path):
    with NamedTemporaryFile(dir=path.parent, prefix=".niro-", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _reader(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        yield db


def _check_profile(path):
    with _reader(path) as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise RecoveryError("invalid_backup")
        schema = tuple(db.execute("SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
        tables = {name for kind, name, _ in schema if kind == "table"}
        if not {"overlays", "audit"} <= tables <= _SCHEMA.keys():
            raise RecoveryError("invalid_backup")
        if any(kind not in ("table", "index") or sql.upper().startswith("CREATE VIRTUAL") for kind, _, sql in schema):
            raise RecoveryError("invalid_backup")
        for table in tables:
            columns = db.execute("SELECT name, hidden FROM pragma_table_xinfo(?)", (table,)).fetchall()
            names = {name for name, _ in columns}
            optional = _OPTIONAL_COLUMNS.get(table, set())
            if any(hidden for _, hidden in columns) or not _SCHEMA[table] <= names <= _SCHEMA[table] | optional:
                raise RecoveryError("invalid_backup")


def _preference_key(key):
    return key.casefold() in _SETTING_KEYS or key.casefold().startswith(_SETTING_PREFIXES)


def _check_settings(preferences):
    if not isinstance(preferences, dict) or len(preferences) > 50000:
        raise RecoveryError("invalid_backup")
    for key, value in preferences.items():
        if (not isinstance(key, str) or not _preference_key(key) or len(key) > 4096
                or "\x00" in key or type(value) not in (str, int, bool)):
            raise RecoveryError("invalid_backup")
    return preferences


def capture_settings(settings):
    """Capture app settings without device-specific workbook connections."""
    preferences = {}
    for key in settings.allKeys():
        if _preference_key(key):
            value = settings.value(key)
            if type(value) in (str, int, bool):
                preferences[key] = value
    return _check_settings(preferences)


def _copy_db(source, path):
    with _reader(source) as origin, closing(sqlite3.connect(path)) as destination:
        origin.backup(destination)
        destination.execute("PRAGMA journal_mode=DELETE")
    _check_profile(path)


def _pack_file(bundle, name, path):
    digest = sha256()
    with bundle.open(name, "w", force_zip64=True) as entry, path.open("rb") as source:
        while chunk := source.read(_CHUNK):
            digest.update(chunk)
            protected = _protect(chunk)
            entry.write(pack(">I", len(protected)))
            entry.write(protected)
    return digest.hexdigest()


def _unpack_file(bundle, name, path, digest):
    check = sha256()
    with bundle.open(name) as entry, path.open("wb") as target:
        while header := entry.read(4):
            if len(header) != 4:
                raise RecoveryError("invalid_backup")
            length, = unpack(">I", header)
            if not 0 < length <= _CHUNK + 65536:
                raise RecoveryError("invalid_backup")
            protected = entry.read(length)
            if len(protected) != length:
                raise RecoveryError("invalid_backup")
            data = _protect(protected, decrypt=True)
            if not 0 < len(data) <= _CHUNK:
                raise RecoveryError("invalid_backup")
            check.update(data)
            target.write(data)
    if check.hexdigest() != digest:
        raise RecoveryError("invalid_backup")


def _write_archive(source, path, snapshot=None, include_workbook=False, settings=None):
    with _temporary_file(path) as archive, TemporaryDirectory() as work:
        database = Path(work) / _PROFILE
        _copy_db(source, database)
        with ZipFile(archive, "w", ZIP_STORED, allowZip64=True) as bundle:
            manifest = {
                "format": _FORMAT,
                "storage": _STORAGE,
                "version": __version__,
                "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "profile": _pack_file(bundle, _PROFILE, database),
            }
            if settings is not None:
                preferences = Path(work) / _PREFS
                preferences.write_text(json.dumps(_check_settings(settings), ensure_ascii=False), encoding="utf-8")
                if preferences.stat().st_size > 32 * 1024 * 1024:
                    raise RecoveryError("invalid_backup")
                manifest["settings"] = _pack_file(bundle, _PREFS, preferences)
            if snapshot:
                manifest.update(scope=namespace(snapshot), workbook_name=snapshot.path.name)
            if include_workbook and snapshot:
                if stamp(snapshot.path) != snapshot.stamp:
                    raise RecoveryError("source_changed")
                manifest["workbook"] = _pack_file(bundle, _WORKBOOK, snapshot.path)
                if stamp(snapshot.path) != snapshot.stamp or manifest["workbook"] != snapshot.revision:
                    raise RecoveryError("source_changed")
            bundle.writestr(_MANIFEST, _protect(json.dumps(manifest, ensure_ascii=False).encode()))
        # Do not replace an older, usable copy until the new archive has passed
        # decryption, all payload digests, SQLite quick_check and schema checks.
        with BackupArchive(archive):
            pass
        with archive.open("r+b") as output:
            os.fsync(output.fileno())
        os.replace(archive, path)


def make_backup(store, account, path, snapshot=None, *, include_workbook=False, settings=None):
    _authorize(store, account, can_backup)
    path = Path(path)
    if path.resolve().is_relative_to(store.directory.resolve()):
        raise RecoveryError("protected_destination")
    if snapshot and (path.resolve() == snapshot.path.resolve() or (path.exists() and path.samefile(snapshot.path))):
        raise RecoveryError("cannot_overwrite_source")
    _write_archive(store.path, path, snapshot, include_workbook and not (snapshot and snapshot.bank_scope), settings)
    store.audit(account.name, "", "profile_backup_created", details(location="profile_recovery"))


def _version_parts(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,6}(?:[.][0-9]{1,6}){2}", value):
        raise RecoveryError("invalid_backup")
    return tuple(int(part) for part in value.split("."))


class BackupArchive:
    """Hold verified archive contents in a private temporary directory."""

    def __init__(self, path):
        self._workspace = TemporaryDirectory(prefix="niro-recovery-")
        folder = Path(self._workspace.name)
        self.database = folder / _PROFILE
        self.workbook = folder / _WORKBOOK
        self.settings = None
        try:
            with ZipFile(path) as bundle:
                entries = bundle.infolist()
                names = {entry.filename for entry in entries}
                if (len(entries) != len(names) or not {_MANIFEST, _PROFILE} <= names <= {_MANIFEST, _PROFILE, _WORKBOOK, _PREFS}
                        or any(entry.compress_type != ZIP_STORED for entry in entries)
                        or bundle.getinfo(_MANIFEST).file_size > 65536
                        or _PREFS in names and bundle.getinfo(_PREFS).file_size > 33 * 1024 * 1024):
                    raise RecoveryError("invalid_backup")
                manifest = json.loads(_protect(bundle.read(_MANIFEST), decrypt=True))
                if manifest["format"] != _FORMAT or manifest["storage"] != _STORAGE:
                    raise RecoveryError("incompatible_backup")
                if _version_parts(manifest["version"]) > _version_parts(__version__):
                    raise RecoveryError("incompatible_backup")
                if (("workbook" in manifest) != (_WORKBOOK in names)
                        or ("settings" in manifest) != (_PREFS in names)):
                    raise RecoveryError("invalid_backup")
                _unpack_file(bundle, _PROFILE, self.database, manifest["profile"])
                if _WORKBOOK in names:
                    _unpack_file(bundle, _WORKBOOK, self.workbook, manifest["workbook"])
                if _PREFS in names:
                    preferences = folder / _PREFS
                    _unpack_file(bundle, _PREFS, preferences, manifest["settings"])
                    self.settings = _check_settings(json.loads(preferences.read_text(encoding="utf-8")))
                self.created = datetime.fromisoformat(manifest["created"])
                self.scope = manifest.get("scope", "")
                self.workbook_name = manifest.get("workbook_name", "")
                if (self.scope and not re.fullmatch(r"[a-f0-9]{64}", self.scope)
                        or not isinstance(self.workbook_name, str) or len(self.workbook_name) > 1024
                        or any(char in self.workbook_name for char in "\x00/\\")):
                    raise RecoveryError("invalid_backup")
            _check_profile(self.database)
        except (BadZipFile, KeyError, TypeError, ValueError, UnicodeError, OSError, sqlite3.Error) as error:
            self.close()
            raise RecoveryError("invalid_backup") from error
        except BaseException:
            self.close()
            raise

    @classmethod
    def open_for(cls, store, account, path):
        _authorize(store, account, can_backup)
        archive = cls(path)
        try:
            store.audit(account.name, "", "profile_backup_opened", details(location="profile_recovery"))
            return archive
        except BaseException:
            archive.close()
            raise

    def export_workbook(self, store, account, path, snapshot):
        _authorize(store, account, can_backup)
        dest = Path(path).resolve()
        if dest.is_relative_to(store.directory.resolve()):
            raise RecoveryError("protected_destination")
        if snapshot and (dest == snapshot.path.resolve() or dest.exists() and dest.samefile(snapshot.path)):
            raise RecoveryError("cannot_overwrite_source")
        self.copy_workbook(dest)
        store.audit(account.name, "", "profile_backup_extracted", details(location="profile_recovery"))

    def close(self):
        self._workspace.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def copy_workbook(self, path):
        path = Path(path)
        if not self.workbook.is_file():
            raise RecoveryError("missing_workbook")
        with _temporary_file(path) as output:
            shutil.copyfile(self.workbook, output)
            os.replace(output, path)

    def families(self):
        with _reader(self.database) as source:
            if not _has_table(source, "family_cases"):
                return ()
            return tuple(FamilyStore._decode(*row) for row in source.execute(
                "SELECT case_key, revision, payload FROM family_cases ORDER BY case_key"
            ))


def _has_table(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def pending_restore(root):
    return (Path(root) / _PENDING).exists()


def stage_profile_restore(store, account, archive):
    _authorize(store, account, can_restore_profile)
    pending = store.directory / _PENDING
    if pending.exists():
        raise RecoveryError("restore_pending")
    with TemporaryDirectory(dir=store.directory, prefix=".restore-") as directory:
        staged = Path(directory) / "pending"
        staged.mkdir(mode=0o700)
        _copy_db(archive.database, staged / _PROFILE)
        # Write the event to the incoming profile so it survives the swap.
        with closing(sqlite3.connect(staged / _PROFILE)) as incoming, incoming:
            incoming.execute("PRAGMA trusted_schema=OFF")
            store.write_audit(incoming, account.name, "", "profile_replaced", details(location="profile_recovery"))
        if archive.settings is not None:
            value = json.dumps(_check_settings(archive.settings), ensure_ascii=False).encode()
            (staged / _PREFS).write_bytes(_protect(value))
        os.rename(staged, pending)


def apply_pending_restore(root, settings=None):
    """Install a staged profile once, under the application's startup lock."""
    root = Path(root)
    pending = root / _PENDING
    if not pending.exists():
        return None
    original = root / "local.sqlite"
    staged = pending / _PROFILE
    preferences = pending / _PREFS
    safety = None
    values = None
    if preferences.is_file():
        if settings is None:
            raise RecoveryError("settings_restore_failed")
        try:
            values = _check_settings(json.loads(_protect(preferences.read_bytes(), decrypt=True)))
        except (OSError, ValueError, UnicodeError) as error:
            raise RecoveryError("invalid_backup") from error
    if staged.is_file():
        _check_profile(staged)
        safety = root / ("before-restore-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + BACKUP_SUFFIX)
        _write_archive(original, safety, settings=capture_settings(settings) if settings is not None else None)
        with closing(sqlite3.connect(original)) as db:
            if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise RecoveryError("source_changed")
        os.replace(staged, original)
    if values is not None:
        for key in settings.allKeys():
            if _preference_key(key):
                settings.remove(key)
        for key, value in values.items():
            settings.setValue(key, value)
        settings.sync()
        if settings.status() != settings.Status.NoError:
            raise RecoveryError("settings_restore_failed")
    preferences.unlink(missing_ok=True)
    pending.rmdir()
    return safety


def _restore_linked_tasks(source, destination, scopes):
    if not (_has_table(source, "followup_tasks") and _has_table(destination, "followup_tasks")):
        return 0
    owners = {""}
    if _has_table(source, "accounts") and _has_table(destination, "accounts"):
        previous = {key: (salt, verifier) for key, salt, verifier in source.execute(
            "SELECT key, salt, verifier FROM accounts"
        )}
        owners.update(key for key, salt, verifier in destination.execute(
            "SELECT key, salt, verifier FROM accounts WHERE enabled = 1 AND (sensitive = 1 OR is_primary = 1)"
        ) if previous.get(key) == (salt, verifier))
    count = 0
    for row in source.execute("SELECT task_key, source_key, revision, payload FROM followup_tasks"):
        key, reference, revision, payload = row
        task = TaskStore._decode(key, revision, payload)
        if (task.creator in owners and task.assignee in owners and reference == task.source.index_key()
                and any(scope.includes(task.source) for scope in scopes)):
            count += destination.execute("INSERT OR IGNORE INTO followup_tasks VALUES (?,?,?,?)", row).rowcount
    return count


def restore_employee(store, account, archive, scope, people, person):
    """Restore missing local office entries already scoped to a matching employee."""
    _authorize(store, account, can_restore_records)
    if pending_restore(store.directory):
        raise RecoveryError("restore_pending")
    if archive.scope != scope or not scope:
        raise RecoveryError("recovery_scope_mismatch")
    counts = Counter(token for employee in people for token in employee.tokens)
    tokens = tuple(token for token in person.tokens if counts[token] == 1) if person in people else ()
    if not tokens:
        raise RecoveryError("unmatched_staff")
    placeholders = ",".join("?" for _ in tokens)
    with _reader(archive.database) as source, store._connection() as destination:
        destination.execute("BEGIN IMMEDIATE")
        Access.require_session(destination, account)
        inserted = 0
        if _has_table(source, "office"):
            rows = source.execute(
                "SELECT scope, kind, subject, entry_key, day, data, attachment FROM office "
                f"WHERE scope=? AND subject IN ({placeholders})", (scope, *tokens)
            )
            inserted = destination.executemany("INSERT OR IGNORE INTO office VALUES (?,?,?,?,?,?,?)", rows).rowcount
        inserted += _restore_linked_tasks(source, destination, tuple(TaskSource("employee", scope, token) for token in tokens))
        if inserted:
            store.write_audit(destination, account.name, scope, "profile_employee_restored",
                              details(location="profile_recovery", note=str(inserted)))
    return inserted


def restore_family(store, account, archive, case_key):
    """Restore a missing family and payslips from the archive as one transaction."""
    _authorize(store, account, can_restore_records)
    if pending_restore(store.directory):
        raise RecoveryError("restore_pending")
    with _reader(archive.database) as source, store._connection() as destination:
        if not _has_table(source, "family_cases"):
            raise RecoveryError("family_missing")
        row = source.execute("SELECT case_key, revision, payload FROM family_cases WHERE case_key=?",
                             (case_key,)).fetchone()
        if row is None:
            raise RecoveryError("family_missing")
        destination.execute("BEGIN IMMEDIATE")
        Access.require_session(destination, account)
        case = FamilyStore._decode(*row)
        identity = case.fields.get("national_id")
        existing = destination.execute("SELECT case_key, revision, payload FROM family_cases")
        for key, revision, payload in existing:
            if key == case_key or (identity and FamilyStore._decode(key, revision, payload).fields.get("national_id") == identity):
                raise RecoveryError("family_already_exists")
        destination.execute("INSERT INTO family_cases VALUES (?,?,?)", row)
        if _has_table(source, "family_receipts"):
            files = source.execute("SELECT case_key, receipt_key, payload FROM family_receipts WHERE case_key=?",
                                   (case_key,))
            destination.executemany("INSERT INTO family_receipts VALUES (?,?,?)", files)
        _restore_linked_tasks(source, destination, (TaskSource("family", subject=case_key),))
        store.write_audit(destination, account.name, "", "profile_family_restored",
                          details(location="profile_recovery", note=case_key))
    return case
