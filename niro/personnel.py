"""Conservative matching for portraits and read-only workbook consolidation."""
from collections import defaultdict
from pathlib import Path
from io import BytesIO

import xlsxwriter

from .workbook import normalize, read_workbook


def portraits(people, folder):
    names = defaultdict(list)
    for person in people:
        names[normalize(person.name)].append(person)
    files = defaultdict(list)
    for path in Path(folder).iterdir():
        if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
            files[normalize(path.stem)].append(path)
    matches, skipped = [], []
    for name, paths in files.items():
        candidates = names[name]
        if name and len(paths) == len(candidates) == 1 and candidates[0].tokens:
            matches.append((candidates[0], paths[0]))
        else:
            skipped.extend(path.name for path in paths)
    return matches, skipped


def read_tables(paths):
    headers, records = {}, []
    for path in paths:
        sheet = read_workbook(Path(path))
        keys = [normalize(col.label) for col in sheet.columns]
        if len(set(keys)) != len(keys) or not all(keys):
            raise ValueError(f"{path} • عنوان تکراری یا خالی")
        headers.update(zip(keys, (col.label for col in sheet.columns)))
        for row in sheet.rows:
            records.append((f"{path} / {sheet.sheet.label} / {row.number}",
                            dict(zip(keys, row.values))))
    return headers, records


def consolidate(records, identity, decide):
    result, known = [], {}
    for source, row in records:
        code = normalize(row.get(identity, ""))
        if not code or code not in known:
            if code:
                known[code] = len(result)
            result.append((source, row))
            continue
        index = known[code]
        previous, base = result[index]
        choice = decide(code, previous, base, source, row)
        if choice == "both":
            result.append((source, row))
        elif choice == "replace":
            result[index] = source, row
        elif choice == "merge":
            merged = dict(base)
            merged.update({k: v for k, v in row.items() if not base.get(k, "").strip()})
            result[index] = previous + " + " + source, merged
        elif choice != "skip":
            return None
    return result


def workbook_bytes(headers, records):
    output = BytesIO()
    with xlsxwriter.Workbook(output, {"in_memory": True}) as book:
        sheet = book.add_worksheet()
        origin = "منبع و ردیف"
        while normalize(origin) in headers:
            origin += " اصلی"
        for index, title in enumerate([*headers.values(), origin]):
            if sheet.write_string(0, index, title) != 0:
                raise ValueError("عنوان یا تعداد ستون‌ها بیش از ظرفیت اکسل است")
        sheet.freeze_panes(1, 0)
        sheet.right_to_left()
        sheet.set_column(0, len(headers), 22)
        for i, (source, row) in enumerate(records, 1):
            for j, value in enumerate([*(row.get(k, "") for k in headers), source]):
                if sheet.write_string(i, j, value) != 0:
                    raise ValueError("خروجی بیش از ظرفیت اکسل است")
    return output.getvalue()
