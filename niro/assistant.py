"""Small, closed Persian/English grammar over an authorized, immutable personnel view."""

from collections import Counter
from dataclasses import dataclass
import re

from .access import Access, visible_view
from .audit import details
from .filters import Rule, filter_records
from .locale import translate
from .office import iso_day
from .state import namespace
from .workbook import WorkbookError, group_key


# Only organisational dimensions are supported. Never infer a field by scanning
# personal values, use arbitrary column names, or treat a partial match as success.
DIMENSIONS = {
    "unit": ("واحد", "بخش", "مدیریت", "اداره", "واحد سازمانی", "محل خدمت",
             "department", "unit", "division", "team"),
    "status": ("وضعیت اشتغال", "وضعیت استخدام", "وضعیت شغلی", "employment status", "status"),
    "membership": ("عضویت", "نوع عضویت", "نوع استخدام", "membership", "employment type"),
    "education": ("سطح تحصیلات", "تحصیلات", "مدرک تحصیلی", "education", "education level"),
    "specialty": ("تخصص", "رسته", "شغل", "specialty", "job category", "job title"),
    "contract": ("پایان قرارداد", "تاریخ پایان قرارداد", "اتمام قرارداد", "تاریخ اتمام قرارداد",
                 "تاریخ انقضای قرارداد", "انقضای قرارداد", "انقضا قرارداد", "سررسید قرارداد",
                 "contract end", "contract end date", "contract expiry", "contract expiration"),
}
STAFF = r"(?:پرسنل|کارکنان|کارمندان|نفرات|نیروهای|نیروها|افراد|نیرو|نفر|staff|employees|people)"
COUNT = rf"(?:چند نفر|چند (?:کارمند|نیرو)|تعداد(?: کل)?(?: {STAFF})?|آمار(?: {STAFF})?|how many(?: {STAFF})?|count(?: of)?(?: {STAFF})?)"
REPORT = rf"(?:گزارش(?: از)?(?: {STAFF})?|(?:prepare |create )?(?:a )?report(?: (?:of|for))?(?: {STAFF})?)"
ENDING = r" (?:داریم|هستند|است|هست|مشغولند|وجود دارد|چقدر است|چند (?:نفر )?است|چند نفرند|را نشان بده|را آماده کن|آماده کن|را بساز|بساز|بده|are there)$"
RELATIVE = re.compile(
    r"(?:قرارداد(?:ها| های)?(?:یی که|ی که)?|قراردادشان|پایان قرارداد|سررسید قرارداد) (?:تا|در) "
    r"(\d{1,3}) روز(?: آینده| دیگر)?(?: (?:تمام|منقضی) می شود| به پایان می رسد)?"
    r"|contracts? (?:expiring |ending |due )?(?:in )?(?:the )?next (\d{1,3}) days?"
)


@dataclass(frozen=True, slots=True)
class Answer:
    intent: str
    count: int
    rules: tuple[Rule, ...]
    group: str = ""
    groups: tuple[tuple[str, int], ...] = ()


def _unsupported():
    raise WorkbookError("assistant_unknown")


def _match_column(text, columns):
    candidates = []
    for kind, terms in DIMENSIONS.items():
        for term in terms:
            if text == term or text.startswith(term + " "):
                candidates.append((len(term), term, kind))
    if not candidates:
        _unsupported()
    _, term, kind = max(candidates)
    return _column(kind, term, columns), text[len(term):].strip()


def _column(kind, term, columns):
    matching = [column for column in columns if group_key(column.label) in DIMENSIONS[kind]]
    exact = [column for column in matching if group_key(column.label) == term]
    found = exact or matching
    if len(found) != 1:
        raise WorkbookError("assistant_column")
    return found[0]


def _rule(clause, columns, records, today):
    clause = re.sub(r"^(?:(?:در|با|از|برای|که|in|with|for|from|of) )+", "", clause)
    if match := RELATIVE.fullmatch(clause):
        days = int(match[1] or match[2])
        if not 1 <= days <= 365:
            _unsupported()
        column = _column("contract", "", columns)
        return Rule(column.key, "calendar_between", iso_day(today), iso_day(today.addDays(days)))
    column, value = _match_column(clause, columns)
    value = re.sub(r"^(?:برابر با|is|of) ", "", value)
    if value in ("خالی", "نامشخص", "ثبت نشده", "empty", "missing"):
        return Rule(column.key, "blank")
    if value in ("تکمیل شده", "پر", "not empty", "present"):
        return Rule(column.key, "not_blank")
    if not value:
        _unsupported()
    index = columns.index(column)
    found = next((row.values[index] for row in records if group_key(row.values[index]) == value), None)
    if found is None:
        _unsupported()
    return Rule(column.key, "group", found)


def _answer(question, view, today):
    if not isinstance(question, str) or not 1 <= len(question) <= 240 or not today.isValid():
        _unsupported()
    text = group_key(question).removeprefix("لطفا ").rstrip("؟?. ")
    text = re.sub(r"^(?:کارکنان|پرسنل|نیروهای) (.+) چند نفرند$", r"تعداد \1", text)
    text = re.sub(ENDING, "", text)
    text = re.sub(r"^(?:چند|تعداد) قرارداد(?:ها)? (?:در|تا) ", "تعداد قراردادها تا ", text)
    if not re.fullmatch(r"[\w \-]+", text):
        _unsupported()
    columns = view.snapshot.columns
    match = re.fullmatch(rf"(?:(?P<count>{COUNT})|(?P<report>{REPORT}))(?: (?P<rest>.+))?", text)
    if match is None:
        _unsupported()
    intent = "count" if match["count"] else "report"
    rest = match["rest"] or ""
    if rest in ("کل", "همه", "در کل", "in total"):
        rest = ""
    group = ""
    split = re.fullmatch(r"(?:(.+) )?(?:به تفکیک|بر اساس|برای هر|by|grouped by) (.+)", rest)
    if split:
        column, extra = _match_column(split[2], columns)
        if extra or group_key(column.label) in DIMENSIONS["contract"]:
            _unsupported()
        group = column.key
        rest = split[1] or ""
    clauses = re.split(" و | and ", rest) if rest else ()
    if len(clauses) > 3:
        _unsupported()
    rules = tuple(_rule(clause, columns, view.records, today) for clause in clauses)
    if len({r.key for r in rules}) != len(rules):
        _unsupported()
    result = filter_records(view.records, columns, rules=rules) if rules else view.records
    groups = ()
    if group:
        index = next(i for i, c in enumerate(columns) if c.key == group)
        counts, labels = Counter(), {}
        for record in result:
            value = record.values[index].strip()
            key = group_key(value)
            counts[key] += 1
            labels.setdefault(key, value)
        groups = tuple((labels[key], counts[key]) for key in sorted(counts))
    return Answer(intent, len(result), rules, group, groups)


class Assistant:
    """No networking, history, executable input, direct writes to the bank or file exports."""

    def __init__(self, store, account, view, private_columns, language):
        self.store, self.account = store, account
        self.view, self.private_columns = view, tuple(private_columns)
        self.actor = account.name or translate(language, "local_guest")

    def require_session(self):
        with self.store._connection() as db:
            Access.require_session(db, self.account)

    def ask(self, question, today):
        self.require_session()
        view = visible_view(self.view, self.account, self.private_columns)
        if not view or not view.snapshot.columns:
            raise PermissionError("access_denied")
        answer = _answer(question, view, today)
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            Access.require_session(db, self.account)
            self.store.write_audit(db, self.actor, namespace(view.snapshot),
                                   "assistant_" + answer.intent, details(location="query"))
        return answer
