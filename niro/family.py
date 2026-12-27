"""Profile-wide, offline records for martyrs and their families."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import re
from uuid import uuid4

from .access import Access
from .audit import details, field_changes
from .state import _protect
from .workbook import DIGITS, normalize

FAMILY_SCOPE = ""
RECEIPT_LIMIT = 25 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Field:
    key: str
    fa: str
    en: str
    kind: str = "text"
    required: bool = False

    def label(self, language: str) -> str:
        return self.en if language == "en" else self.fa


FULL_NAME = Field("full_name", "نام و نام خانوادگی", "Full name", required=True)
NATIONAL_ID = Field("national_id", "کد ملی", "National ID", "national_id")
BIRTH_DATE = Field("birth_date", "تاریخ تولد", "Date of birth", "date")
EDUCATION = Field("education", "تحصیلات", "Education")
NOTES = Field("notes", "توضیحات", "Notes", "notes")
DATE = Field("date", "تاریخ", "Date", "date")
ACTIONS = Field("actions", "اقدامات انجام‌شده", "Actions taken", "notes")

CASE_FIELDS = (
    FULL_NAME,
    Field("father_name", "نام پدر", "Father’s name"),
    NATIONAL_ID,
    Field("personnel_id", "کد پرسنلی", "Personnel ID", "identifier"),
    BIRTH_DATE,
    Field("birth_place", "محل تولد", "Place of birth"),
    EDUCATION,
    Field("organization", "سازمان / یگان", "Organization / Unit"),
    Field("position", "سمت", "Position"),
    Field("rank", "درجه", "Rank"),
    Field("death_date", "تاریخ شهادت", "Date of martyrdom", "date"),
    Field("location", "محل شهادت", "Place of martyrdom"),
    Field("burial_place", "محل دفن", "Place of burial"),
    Field("address", "نشانی خانواده", "Family address", "notes"),
    Field("circumstances", "شرح شهادت", "Circumstances of martyrdom", "notes"),
    NOTES,
)

SECTIONS = {
    "survivors": (
        FULL_NAME, Field("relation", "نسبت با شهید", "Relationship", required=True),
        BIRTH_DATE, NATIONAL_ID, EDUCATION,
        Field("occupation", "شغل", "Occupation"),
        Field("account_number", "شماره حساب", "Account number", "identifier"),
        Field("iban", "شماره شبا", "IBAN", "iban"),
        Field("mobile", "شماره همراه", "Mobile number", "phone"),
        NOTES,
    ),
    "payments": (
        DATE,
        Field("leave_claim", "طلب مرخصی (ریال)", "Leave payout (IRR)", "amount"),
        Field("insurance_compensation", "غرامت بیمه (ریال)", "Insurance compensation (IRR)", "amount"),
        Field("internal_insurance_compensation", "غرامت بیمه داخلی (ریال)", "Internal insurance compensation (IRR)", "amount"),
        Field("life_insurance", "بیمه عمر (ریال)", "Life insurance (IRR)", "amount"),
        Field("bonus", "پاداش (ریال)", "Bonus (IRR)", "amount"),
        Field("parents_salary", "حقوق والدین (ریال)", "Parents’ salary (IRR)", "amount"),
        Field("payslip", "شماره یا مرجع فیش حقوقی", "Payslip reference"),
        NOTES,
    ),
    "gifts": (
        DATE,
        Field("title", "شرح هدیه", "Gift description", required=True),
        Field("recipient", "دریافت‌کننده", "Recipient"),
        Field("amount", "ارزش هدیه (ریال)", "Gift value (IRR)", "amount"),
        NOTES,
    ),
    "requests": (
        DATE,
        Field("request", "درخواست خانواده", "Family request", "notes", required=True),
        Field("status", "وضعیت پیگیری", "Status", "status"),
        Field("due_date", "موعد پیگیری", "Follow-up deadline", "date"),
        ACTIONS,
        NOTES,
    ),
    "visits": (
        Field("date", "تاریخ سرکشی", "Visit date", "date", required=True),
        Field("visited_person", "نام فرد ملاقات‌شده", "Person visited", required=True),
        Field("national_id", "کد ملی فرد ملاقات‌شده", "National ID of person visited", "national_id"),
        Field("team_members", "اعضای تیم سرکشی", "Visiting team members", "notes"),
        Field("follow_up_due", "موعد سرکشی بعدی", "Next visit deadline", "date"),
        Field("status", "وضعیت سرکشی بعدی", "Next visit status", "status"),
        ACTIONS,
        NOTES,
    ),
}


class FamilyConflictError(Exception):
    """The saved case changed while the editor held a copy."""


class FamilyValidationError(ValueError):
    def __init__(self, code: str, field: Field | None = None, section: str = "", row: int | None = None):
        super().__init__(code)
        self.code = code
        self.field = field
        self.section = section
        self.row = row


@dataclass(frozen=True, slots=True)
class FamilyCase:
    key: str
    revision: int
    fields: dict[str, str]
    records: dict[str, list[dict[str, str]]]


def _clean(data, schema, section="", row=None):
    cleaned = {}
    for spec in schema:
        value = data.get(spec.key, "").strip()
        if not value:
            if spec.required:
                raise FamilyValidationError("required", spec, section, row)
            continue
        if len(value) > (32767 if spec.kind == "notes" else 512):
            raise FamilyValidationError("too_long", spec, section, row)
        match spec.kind:
            case "national_id":
                value = re.sub(r"[\s-]", "", value.translate(DIGITS))
                valid = re.fullmatch(r"[0-9]{10}", value)
            case "identifier":
                value = value.translate(DIGITS)
                valid = True
            case "phone":
                value = re.sub(r"[\s()-]", "", value.translate(DIGITS))
                valid = re.fullmatch(r"\+?[0-9]{7,15}", value)
            case "iban":
                value = re.sub(r"[\s-]", "", value.translate(DIGITS)).upper()
                if not value.startswith("IR"):
                    value = "IR" + value
                valid = re.fullmatch(r"IR[0-9]{24}", value)
            case "amount":
                value = re.sub(r"[,٬\s]", "", value.translate(DIGITS))
                valid = re.fullmatch(r"[0-9]{1,18}", value)
                if valid:
                    value = str(int(value))
            case _:
                valid = True
        if not valid:
            raise FamilyValidationError("invalid_" + spec.kind, spec, section, row)
        cleaned[spec.key] = value
    return cleaned


def _receipt_refs(rows, cleaned_rows):
    seen = set()
    for index, (source, cleaned) in enumerate(zip(rows, cleaned_rows)):
        key = source.get("receipt_id", "")
        name = source.get("receipt_name", "").strip()
        if not key and not name:
            continue
        if (not re.fullmatch(r"[0-9a-f]{32}", key) or key in seen or not name
                or name in (".", "..") or len(name) > 255 or any(char in name for char in "\\/\x00")):
            raise FamilyValidationError("invalid_receipt", section="payments", row=index)
        seen.add(key)
        cleaned.update(receipt_id=key, receipt_name=name)
    return seen


class FamilyStore:
    """Keep family records in the same local profile as existing personnel data."""

    def __init__(self, store):
        self.store = store
        with self.store._connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS family_cases (
                case_key TEXT PRIMARY KEY, revision INTEGER NOT NULL, payload BLOB NOT NULL
            ) WITHOUT ROWID""")
            db.execute("""CREATE TABLE IF NOT EXISTS family_receipts (
                case_key TEXT NOT NULL, receipt_key TEXT NOT NULL, payload BLOB NOT NULL,
                PRIMARY KEY (case_key, receipt_key)
            ) WITHOUT ROWID""")

    @staticmethod
    def _decode(key, revision, payload):
        data = json.loads(_protect(payload, decrypt=True))
        for section in ("requests", "visits"):
            for index, row in enumerate(data["records"].get(section, ())):
                row.setdefault("_record_key", sha256(f"{key}:{section}:{index}".encode()).hexdigest()[:32])
        return FamilyCase(key, revision, data["fields"], data["records"])

    def cases(self, account):
        if not account.sees_sensitive:
            raise PermissionError
        with self.store._connection() as db:
            db.execute("BEGIN")
            Access.require_session(db, account)
            cases = [self._decode(*row) for row in db.execute("SELECT case_key, revision, payload FROM family_cases")]
        return tuple(sorted(cases, key=lambda case: (normalize(case.fields["full_name"]), case.key)))

    def save(self, account, fields, records, *, previous=None, receipts=None):
        if not account.sees_sensitive or not account.edits:
            raise PermissionError
        fields = _clean(fields, CASE_FIELDS)
        incoming = {section: list(records.get(section, ())) for section in SECTIONS}
        records = {section: [_clean(record, schema, section, index) for index, record in enumerate(incoming[section])]
                   for section, schema in SECTIONS.items()}
        for section in ("requests", "visits"):
            seen = set()
            for index, (source, row) in enumerate(zip(incoming[section], records[section])):
                key = source.get("_record_key") or uuid4().hex
                if key in seen or not re.fullmatch(r"[a-f0-9]{32}", key):
                    raise FamilyValidationError("invalid_record", section=section, row=index)
                seen.add(key)
                row["_record_key"] = key
        receipt_refs = _receipt_refs(incoming["payments"], records["payments"])
        receipts = receipts or {}
        for key, content in receipts.items():
            if key not in receipt_refs or not isinstance(content, bytes) or not 0 < len(content) <= RECEIPT_LIMIT:
                raise FamilyValidationError("invalid_receipt", section="payments")

        key = previous.key if previous else uuid4().hex
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            Access.require_session(db, account)
            before = self._current(db, previous) if previous else None
            if before and not account.deletes:
                if any(len(records[section]) < len(before.records.get(section, ())) for section in SECTIONS):
                    raise PermissionError
            self._check_identity(db, key, fields, before)
            revision = before.revision + 1 if before else 1
            payload = _protect(json.dumps({"fields": fields, "records": records}, ensure_ascii=False).encode())
            self._save_receipts(db, key, receipt_refs, receipts)
            db.execute("""INSERT INTO family_cases VALUES (?, ?, ?)
                ON CONFLICT(case_key) DO UPDATE SET revision=excluded.revision, payload=excluded.payload""",
                       (key, revision, payload))
            result = FamilyCase(key, revision, fields, records)
            self._audit(db, account, "family_saved" if before else "family_added", before, result)
        return result

    @staticmethod
    def _save_receipts(db, key, refs, receipts):
        stored = {row[0] for row in db.execute("SELECT receipt_key FROM family_receipts WHERE case_key=?", (key,))}
        if refs - stored - receipts.keys():
            raise FamilyValidationError("invalid_receipt", section="payments")
        db.executemany("DELETE FROM family_receipts WHERE case_key=? AND receipt_key=?",
                       ((key, removal) for removal in stored - refs))
        db.executemany("INSERT OR REPLACE INTO family_receipts VALUES (?, ?, ?)",
                       ((key, item, _protect(content)) for item, content in receipts.items()))

    def receipt(self, account, case, receipt_id):
        if not account.sees_sensitive or not account.exports:
            raise PermissionError
        with self.store._connection() as db:
            db.execute("BEGIN")
            Access.require_session(db, account)
            self._current(db, case)
            row = db.execute("SELECT payload FROM family_receipts WHERE case_key=? AND receipt_key=?",
                             (case.key, receipt_id)).fetchone()
            if not row:
                raise FileNotFoundError
            return _protect(row[0], decrypt=True)

    @staticmethod
    def _current(db, expected):
        row = db.execute("SELECT case_key, revision, payload FROM family_cases WHERE case_key=?",
                         (expected.key,)).fetchone()
        if not row or row[1] != expected.revision:
            raise FamilyConflictError
        return FamilyStore._decode(*row)

    def _check_identity(self, db, key, fields, before):
        identity = fields.get("national_id")
        if not identity or before and before.fields.get("national_id") == identity:
            return
        for row in db.execute("SELECT case_key, revision, payload FROM family_cases WHERE case_key<>?", (key,)):
            if self._decode(*row).fields.get("national_id") == identity:
                raise FamilyValidationError("duplicate_national_id", NATIONAL_ID)

    def delete(self, account, previous):
        if not account.deletes:
            raise PermissionError
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            Access.require_session(db, account)
            before = self._current(db, previous)
            db.execute("DELETE FROM family_receipts WHERE case_key=?", (before.key,))
            db.execute("DELETE FROM family_cases WHERE case_key=?", (before.key,))
            self._audit(db, account, "family_removed", before, None)

    def _audit(self, db, account, action, before, after):
        # Record counts and a case reference are sufficient for the activity log.
        def counts(case):
            return {"family_" + section: len(case.records.get(section, ())) for section in SECTIONS} if case else {}

        key = (after or before).key
        self.store.write_audit(db, account.name, FAMILY_SCOPE, action,
                               details(field_changes(key, counts(before), counts(after)), location="martyrs", note=key))
