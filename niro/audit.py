"""Structured, language-independent details for local activity entries."""

from collections import Counter

from .workbook import normalize


def message(key, **values):
    return {"key": key, **values}


def field_changes(subject, before, after):
    return [
        (subject, field, before.get(field), after.get(field))
        for field in dict.fromkeys((*before, *after))
        if before.get(field) != after.get(field)
    ]


def details(changes=(), *, location="", note=""):
    return {"location": location, "note": note, "changes": list(changes)}


def column_names(columns):
    counts = Counter(normalize(column.label) for column in columns)
    return tuple(
        column.label if counts[normalize(column.label)] == 1
        else f"{column.label} ({column.index})"
        for column in columns
    )


def row_changes(columns, previous, current, number=None, *, names=None):
    if previous == current:
        return []
    values = previous or current or ()
    labels = {normalize(column.title("en")): value for column, value in zip(columns, values) if value.strip()}
    name = (
        labels.get("full name") or labels.get("نام و نام خانوادگی") or labels.get("employee name")
        or labels.get("name") or " ".join(filter(None, (labels.get("first name"), labels.get("last name"))))
    )
    identifier = next((labels[key] for key in ("personnel id", "employee id", "staff id", "employee number")
                       if key in labels), "")
    reference = identifier or (f"#{number}" if number else "")
    subject = " · ".join(filter(None, (name, reference)))
    names = column_names(columns) if names is None else names

    def fields(row):
        return {key: value for key, value in zip(names, row or ()) if value or previous is not None and current is not None}

    return field_changes(subject, fields(previous), fields(current))


def reset_changes(view):
    columns = view.snapshot.columns
    names = column_names(columns)
    visible = {record.source.number: record.values for record in view.records if record.source}
    changes = []
    for row in view.snapshot.rows:
        changes.extend(row_changes(columns, visible.get(row.number), row.values, row.number, names=names))
    for record in view.records:
        if record.source is None:
            changes.extend(row_changes(columns, record.values, None, names=names))
    return changes
