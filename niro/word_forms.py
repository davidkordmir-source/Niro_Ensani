"""Generate editable, offline Word forms from the locally selected case."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
import re
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.enum.table import WD_TABLE_DIRECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.parts.hdrftr import FooterPart, HeaderPart
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from lxml import etree

from .family import CASE_FIELDS, SECTIONS
from .workbook import normalize


PERSONNEL_FORMS = ("promotion", "renewal", "custom")
FAMILY_FORMS = ("visit", "payments", "custom")
TEMPLATE_LIMIT = 25 * 1024 * 1024
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z_0-9]*)\s*\}\}")
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_ACTIVE_FIELDS = re.compile(r"\b(?:DDEAUTO|DDE|INCLUDETEXT|INCLUDEPICTURE|LINK|HYPERLINK|DATABASE|IMPORT|RD)\b", re.I)
_DOCUMENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_PERSONNEL_ALIASES = {
    "full_name": ("نام و نام خانوادگی", "full name", "employee name"),
    "personnel_id": ("کد پرسنلی", "شماره پرسنلی", "شماره پرسنل", "personnel id", "employee id", "staff id"),
    "national_id": ("کد ملی", "شماره ملی", "national id", "national number"),
    "father_name": ("نام پدر", "father's name"),
    "rank": ("درجه", "رتبه", "rank"),
    "position": ("سمت", "سمت سازمانی", "عنوان شغلی", "position", "job title", "job position"),
    "department": ("واحد", "واحد سازمانی", "مدیریت", "یگان", "department", "unit"),
    "start_date": ("تاریخ ورود به سازمان", "تاریخ استخدام", "organization start date", "start date", "hire date"),
    "birth_date": ("تاریخ تولد", "date of birth", "birth date", "birthday"),
    "mobile": ("شماره موبایل", "شماره تماس", "mobile phone", "mobile"),
}
_GENERAL_LABELS = {
    "organization": ("سازمان", "Organization"),
    "case_organization": ("سازمان ثبت‌شده در پرونده", "Organization recorded in the case"),
    "issue_date": ("تاریخ تنظیم", "Issue date"),
    "reference_number": ("شماره نامه", "Reference number"),
    "recipient": ("گیرنده", "Recipient"),
    "subject": ("موضوع", "Subject"),
    "effective_date": ("تاریخ اجرا", "Effective date"),
    "new_position": ("سمت جدید", "New position"),
    "new_rank": ("رتبهٔ جدید", "New rank"),
    "contract_duration": ("مدت تمدید", "Renewal term"),
    "extra_notes": ("توضیحات تکمیلی", "Additional notes"),
    "full_name": ("نام و نام خانوادگی", "Full name"),
    "personnel_id": ("کد پرسنلی", "Personnel ID"),
    "national_id": ("کد ملی", "National ID"),
    "father_name": ("نام پدر", "Father’s name"),
    "rank": ("رتبه", "Rank"),
    "position": ("سمت", "Position"),
    "department": ("واحد", "Department"),
    "start_date": ("تاریخ استخدام", "Employment start date"),
    "birth_date": ("تاریخ تولد", "Date of birth"),
    "mobile": ("همراه", "Mobile phone"),
    "event_type": ("نوع سابقه", "Record type"),
    "event_title": ("عنوان سابقه", "Record title"),
    "event_date": ("تاریخ سابقه", "Record date"),
    "event_due": ("تاریخ سررسید", "Record deadline"),
    "event_notes": ("شرح سابقه", "Record notes"),
    "payment_total": ("جمع پرداختی (ریال)", "Payment total (IRR)"),
}
_FAMILY_PREFIX = {
    "survivors": "survivor",
    "payments": "payment",
    "gifts": "gift",
    "requests": "request",
    "visits": "visit",
}
FORM_NAMES = {
    "promotion": ("پیش‌نویس حکم ارتقا", "Promotion draft"),
    "renewal": ("پیش‌نویس نامهٔ تمدید قرارداد", "Contract renewal draft"),
    "visit": ("فرم سرکشی خانواده", "Family visit form"),
    "payments": ("فرم پرداختی‌های سازمانی", "Organizational payment form"),
    "custom": ("قالب Word سازمان", "Organization Word template"),
}

OFFICE_INPUTS = (
    "organization", "issue_date", "reference_number", "recipient", "subject",
    "effective_date", "new_position", "new_rank", "contract_duration", "extra_notes",
)
_FRONT_MATTER = ("issue_date", "reference_number", "recipient", "subject")
_BUILTIN_FIELDS = {
    "promotion": ("full_name", "personnel_id", "department", "position", "rank",
                  "new_position", "new_rank", "effective_date", "event_title", "event_date", "event_notes"),
    "renewal": ("full_name", "personnel_id", "department", "position", "effective_date",
                "contract_duration", "event_title", "event_date", "event_due", "event_notes"),
    "visit": ("full_name", "personnel_id", "visit_date", "visit_visited_person", "visit_national_id", "visit_team_members",
              "visit_actions", "visit_notes"),
    "payments": ("full_name", "personnel_id", "payment_date",
                 *(f"payment_{field.key}" for field in SECTIONS["payments"] if field.key != "date"),
                 "payment_total"),
}


class TemplateError(ValueError):
    """The selected organization template cannot be filled safely."""


class UnknownPlaceholders(TemplateError):
    def __init__(self, names):
        self.names = tuple(sorted(names))
        super().__init__(", ".join(self.names))


@dataclass(frozen=True)
class Value:
    label: str
    text: str = ""


def general_label(key, language):
    return _GENERAL_LABELS[key][language == "en"]


def _value(key, language, text=""):
    return Value(general_label(key, language), str(text or ""))


def personnel_values(columns, person, language, event=None, event_type=""):
    """Build bindings only from the effective values visible in this session."""
    values = {key: _value(key, language) for key in _PERSONNEL_ALIASES}
    aliases = {normalize(label): key for key, labels in _PERSONNEL_ALIASES.items() for label in labels}
    for index, (column, text) in enumerate(zip(columns, person.values), 1):
        values[f"column_{index:03d}"] = Value(column.title(language), text)
        key = aliases.get(normalize(column.label)) or aliases.get(normalize(column.title("en")))
        if key and text and not values[key].text:
            values[key] = _value(key, language, text)
    if person.name:
        values["full_name"] = _value("full_name", language, person.name)
    fields = event.data if event else {}
    extras = {
        "event_type": event_type if event else "",
        "event_title": fields.get("title", ""),
        "event_date": event.day if event else "",
        "event_due": fields.get("due", ""),
        "event_notes": fields.get("notes", ""),
    }
    values.update((key, _value(key, language, text)) for key, text in extras.items())
    return values


def family_values(case, language, section="", record=None):
    """Expose the case and an explicitly selected row, if one is selected."""
    values = {field.key: Value(field.label(language), case.fields.get(field.key, ""))
              for field in CASE_FIELDS}
    values["case_organization"] = _value("case_organization", language, case.fields.get("organization", ""))
    for key, fields in SECTIONS.items():
        data = record if section == key and record is not None else {}
        prefix = _FAMILY_PREFIX[key]
        for field in fields:
            values[f"{prefix}_{field.key}"] = Value(field.label(language), data.get(field.key, ""))
    payment = record if section == "payments" and record else {}
    amounts = [int(payment[field.key]) for field in SECTIONS["payments"]
               if field.kind == "amount" and payment.get(field.key, "").isdigit()]
    values["payment_total"] = _value("payment_total", language, str(sum(amounts)) if amounts else "")
    return values


def add_inputs(values, inputs, language):
    return {**values, **{
        key: _value(key, language, inputs.get(key) or values.get(key, Value("")).text)
        for key in OFFICE_INPUTS
    }}


def _template_document(data):
    if not data or len(data) > TEMPLATE_LIMIT:
        raise TemplateError("size")
    try:
        with ZipFile(BytesIO(data)) as archive:
            parts = archive.infolist()
            if len(parts) > 2500 or sum(info.file_size for info in parts) > 120 * 1024 * 1024:
                raise TemplateError("size")
            seen = set()
            main_document = False
            for part in parts:
                name = part.filename
                path = PurePosixPath(name)
                lowered = name.casefold()
                if (path.is_absolute() or "\\" in name or ".." in path.parts or lowered in seen
                        or lowered.startswith(("word/embeddings/", "word/activex/"))
                        or "vbaproject" in lowered or "vbadata" in lowered):
                    raise TemplateError("unsupported")
                seen.add(lowered)
                if not lowered.endswith((".xml", ".rels")):
                    continue
                parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
                root = etree.fromstring(archive.read(part), parser)
                if root.getroottree().docinfo.doctype:
                    raise TemplateError("unsupported")
                if lowered == "[content_types].xml":
                    types = {element.get("ContentType", "").casefold() for element in root}
                    if any(part in kind for kind in types for part in ("macroenabled", "vbaproject", "activex")):
                        raise TemplateError("unsupported")
                    main_document = _DOCUMENT_TYPE in types
                if lowered.endswith(".rels"):
                    for link in root:
                        kind = link.get("Type", "").rsplit("/", 1)[-1].casefold()
                        if (link.get("TargetMode", "").casefold() == "external" or kind.startswith("vba")
                                or kind in {"attachedtemplate", "oleobject", "afchunk", "package", "control"}):
                            raise TemplateError("unsupported")
                if lowered.startswith("word/"):
                    for paragraph in root.iter(qn("w:p")):
                        instructions = "".join(node.text or "" for node in paragraph.iter(qn("w:instrText")))
                        if _ACTIVE_FIELDS.search(instructions):
                            raise TemplateError("unsupported")
                    for field in root.iter(qn("w:fldSimple")):
                        if _ACTIVE_FIELDS.search(field.get(qn("w:instr"), "")):
                            raise TemplateError("unsupported")
            if not main_document:
                raise TemplateError("unsupported")
        return Document(BytesIO(data))
    except TemplateError:
        raise
    except (BadZipFile, etree.XMLSyntaxError, ValueError, OSError, KeyError, TypeError, RuntimeError) as error:
        raise TemplateError("invalid") from error


def _run_groups(paragraph):
    """Replace prose without discarding fields, drawings, or hyperlink structure."""
    text_elements = {qn("w:" + name) for name in ("rPr", "t", "br", "cr", "tab")}
    runs = []
    for element in paragraph._p:
        if element.tag == qn("w:r") and all(child.tag in text_elements for child in element):
            runs.append(Run(element, paragraph))
        else:
            if runs:
                yield runs
                runs = []
            if element.tag == qn("w:hyperlink"):
                for child in element:
                    if child.tag == qn("w:r") and all(x.tag in text_elements for x in child):
                        yield [Run(child, paragraph)]
    if runs:
        yield runs


def _replace_runs(runs, values, unknown):
    ends = []
    total = 0
    for run in runs:
        total += len(run.text)
        ends.append(total)
    original = "".join(run.text for run in runs)
    count = 0
    for match in reversed(list(_PLACEHOLDER.finditer(original))):
        key = match[1]
        if key not in values:
            unknown.add(key)
            continue
        first = bisect_right(ends, match.start())
        last = bisect_left(ends, match.end())
        start = match.start() - (ends[first - 1] if first else 0)
        end = match.end() - (ends[last - 1] if last else 0)
        replacement = _ILLEGAL_XML.sub("", values[key].text)
        if first == last:
            run = runs[first]
            run.text = run.text[:start] + replacement + run.text[end:]
        else:
            runs[first].text = runs[first].text[:start] + replacement
            for run in runs[first + 1:last]:
                run.text = ""
            runs[last].text = runs[last].text[end:]
        count += 1
    return count


def fill_template(data, values):
    document = _template_document(data)
    unknown = set()
    count = 0
    regions = [document.element]
    regions.extend(part.element for part in document.part.package.parts if isinstance(part, (HeaderPart, FooterPart)))
    for region in regions:
        for node in region.iter(qn("w:p")):
            for runs in _run_groups(Paragraph(node, document)):
                count += _replace_runs(runs, values, unknown)
    if unknown:
        raise UnknownPlaceholders(unknown)
    if not count:
        raise TemplateError("no_placeholders")
    return _serialize(document)


def _paragraph_style(paragraph, rtl=False, *, heading=False):
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT if rtl else WD_ALIGN_PARAGRAPH.LEFT
    if rtl:
        properties = paragraph._p.get_or_add_pPr()
        properties.append(OxmlElement("w:bidi"))
    for run in paragraph.runs:
        run.font.name = "Tahoma" if rtl else "Arial"
        run.font.size = Pt(19 if heading else 11)
        run.bold = heading
        if heading:
            run.font.color.rgb = RGBColor.from_string("143D51")
        if rtl:
            properties = run._r.get_or_add_rPr()
            properties.rFonts.set(qn("w:cs"), "Tahoma")
            properties.append(OxmlElement("w:rtl"))
            size = OxmlElement("w:szCs")
            size.set(qn("w:val"), str(38 if heading else 22))
            properties.append(size)
            if heading:
                properties.append(OxmlElement("w:bCs"))


def _serialize(document):
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def form_document(form, values, language):
    if form not in _BUILTIN_FIELDS:
        raise ValueError(form)
    document = Document()
    fa = language == "fa"
    document.core_properties.title = FORM_NAMES[form][not fa]
    section = document.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.top_margin = section.bottom_margin = Cm(2)
    section.left_margin = section.right_margin = Cm(2.2)
    organization = values.get("organization", Value("")).text
    if organization:
        _paragraph_style(document.add_paragraph(_ILLEGAL_XML.sub("", organization)), fa)
    _paragraph_style(document.add_paragraph(FORM_NAMES[form][not fa]), fa, heading=True)
    subtitle = ("پیش‌نویس برای بررسی و امضا" if fa else "Draft for review and signature")
    _paragraph_style(document.add_paragraph(subtitle), fa)
    table = document.add_table(rows=0, cols=2)
    table.style = "Table Grid"
    table.table_direction = WD_TABLE_DIRECTION.RTL if fa else WD_TABLE_DIRECTION.LTR
    for key in (*_FRONT_MATTER, *_BUILTIN_FIELDS[form], "extra_notes"):
        item = values.get(key, Value(general_label(key, language) if key in _GENERAL_LABELS else key))
        left, right = table.add_row().cells
        left.text = _ILLEGAL_XML.sub("", item.label)
        right.text = _ILLEGAL_XML.sub("", item.text)
        for cell in (left, right):
            for paragraph in cell.paragraphs:
                _paragraph_style(paragraph, fa)
        shade = OxmlElement("w:shd")
        shade.set(qn("w:fill"), "EDF5F7")
        left._tc.get_or_add_tcPr().append(shade)
    signature = "نام و امضا: ____________________" if fa else "Name and signature: ____________________"
    _paragraph_style(document.add_paragraph(signature), fa)
    return _serialize(document)
