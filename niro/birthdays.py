"""Recurring birthday notices in the calendar of the recorded birth date."""

from collections import Counter
from dataclasses import dataclass

from PySide6.QtCore import QCalendar, QDate

from .office import Staff, _digest, iso_day, roster
from .record_fields import _read_date
from .workbook import normalize

RELATIVE_KIND = "birthday_relative"
RELATIONS = ("spouse", "daughter", "son", "child")

_BIRTH_LABELS = {
    "birthdate", "birthday", "dateofbirth", "dob", "employeebirthdate", "employeedateofbirth",
    "تولد", "تاریختولد", "تاریخولادت", "زادروز", "تاریختولدپرسنل", "تاریختولدکارمند",
}


def birth_date_columns(view):
    """Recognize employee birth dates without including relatives' columns."""
    def birth_label(label):
        return "".join(char for char in normalize(label) if char.isalnum())

    return tuple(column for column in view.snapshot.columns
                 if birth_label(column.label) in _BIRTH_LABELS or birth_label(column.title("en")) in _BIRTH_LABELS)


def next_birthday(value: str, today: QDate) -> QDate:
    """Return the next birthday on or after today, or an invalid date for unusable input."""
    if not today.isValid() or not isinstance(value, str):
        return QDate()
    birth = _read_date(value)
    if not birth or birth.day > today:
        return QDate()
    calendar = QCalendar(birth.system)
    parts = calendar.partsFromDate(birth.day)
    year = calendar.partsFromDate(today).year

    def occurrence(year):
        # A leap-day birth falls on the last day of the same month in a common year.
        day = min(parts.day, calendar.daysInMonth(parts.month, year))
        return calendar.dateFromParts(year, parts.month, day)

    due = occurrence(year)
    return occurrence(year + 1) if due.isValid() and due < today else due


@dataclass(frozen=True, slots=True)
class BirthdayNotice:
    person: Staff
    name: str
    relation: str
    birth_date: str
    due: str
    days_left: int
    key: str


def birthday_notices(view, relatives, today: QDate, lead: int):
    if not today.isValid() or lead < 0:
        return ()
    people = roster(view)
    columns = set(birth_date_columns(view))
    indices = [index for index, column in enumerate(view.snapshot.columns) if column in columns]
    token_counts = Counter(token for person in people for token in person.tokens)
    owners = {token: person for person in people for token in person.tokens if token_counts[token] == 1}
    notices = {}

    def add(person, name, relation, birth_date, due, identity):
        if not due.isValid():
            return
        days_left = today.daysTo(due)
        if 0 <= days_left <= lead:
            date = iso_day(due)
            key = _digest("birthday", *identity, date)
            notices[key] = BirthdayNotice(person, name, relation, birth_date, date, days_left, key)

    for person in people:
        for index in indices:
            value = person.values[index]
            due = next_birthday(value, today)
            if due.isValid():
                identity = next((token for token in person.tokens if token_counts[token] == 1), person.ref)
                add(person, person.name, "employee", value, due, ("employee", identity))
                break

    for entry in relatives:
        person = owners.get(entry.subject)
        if entry.kind != RELATIVE_KIND or person is None:
            continue
        name = entry.data.get("name")
        relation = entry.data.get("relation")
        if not isinstance(name, str) or not name.strip() or relation not in RELATIONS:
            continue
        value = entry.data.get("birth_date") or entry.day
        due = next_birthday(value, today)
        add(person, name.strip(), relation, value, due, (RELATIVE_KIND, entry.subject, entry.key))

    return tuple(sorted(notices.values(), key=lambda item: (
        item.days_left, normalize(item.person.name), normalize(item.name), item.key
    )))
