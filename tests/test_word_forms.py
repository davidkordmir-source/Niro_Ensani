from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from docx import Document
from docx.enum.table import WD_TABLE_DIRECTION
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml.ns import qn
import xlsxwriter

from niro.access import Account
from niro.family import FamilyStore
from niro.state import Store
from niro.word_forms import (
    FORM_NAMES, TemplateError, UnknownPlaceholders, add_inputs, family_values,
    fill_template, form_document, personnel_values,
)
from niro.workbook import read_workbook


def docx_bytes(document):
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def form_cells(document):
    return {row.cells[0].text: row.cells[1].text for row in document.tables[0].rows}


class WordFormTests(unittest.TestCase):
    def test_staff_promotion_and_renewal_from_workbook(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "personnel.xlsx"
            with xlsxwriter.Workbook(path) as workbook:
                sheet = workbook.add_worksheet("People")
                sheet.write_row(0, 0, ("نام و نام خانوادگی", "کد پرسنلی", "واحد", "سمت", "رتبه"))
                sheet.write_row(1, 0, ("آرش احمدی", "۰۰۱۵", "امور پرسنل", "کارشناس", "۴"))
            workbook = read_workbook(path)

        staff = SimpleNamespace(name="آرش احمدی", values=workbook.rows[0].values)
        event = SimpleNamespace(day="2026-03-20", data={"title": "بررسی قرارداد", "due": "2026-09-20"})
        bindings = personnel_values(workbook.columns, staff, "fa", event, "قرارداد")
        self.assertEqual(bindings["column_002"].text, "۰۰۱۵")
        values = add_inputs(bindings, {"new_position": "کارشناس ارشد", "contract_duration": "یک سال"}, "fa")
        sample = (("promotion", "سمت جدید", "کارشناس ارشد"), ("renewal", "مدت تمدید", "یک سال"))
        for key, field, expected in sample:
            with self.subTest(key=key):
                result = Document(BytesIO(form_document(key, values, "fa")))
                self.assertEqual(result.core_properties.title, FORM_NAMES[key][0])
                self.assertIsNotNone(result.paragraphs[0]._p.pPr.find(qn("w:bidi")))
                self.assertEqual(result.tables[0].table_direction, WD_TABLE_DIRECTION.RTL)
                cells = form_cells(result)
                self.assertEqual(cells["نام و نام خانوادگی"], "آرش احمدی")
                self.assertEqual(cells["کد پرسنلی"], "۰۰۱۵")
                self.assertEqual(cells[field], expected)

    def test_selected_family_visit_and_payments(self):
        with TemporaryDirectory() as directory:
            store = FamilyStore(Store(Path(directory) / "profile"))
            case = store.save(Account(), {
                "full_name": "رضا نمونه", "organization": "سازمان نمونه",
            }, {
                "payments": [{"bonus": "۱٬۲۵۰٬۰۰۰", "extra_notes": "", "life_insurance": "۷۵۰۰۰۰"}, {"bonus": "۵۰۰۰"}],
                "visits": [{"date": "1405/01/01", "visited_person": "خانواده نمونه", "national_id": "۰۰۱۲۳۴۵۶۷۸",
                            "team_members": "تیم پرسنل"}],
            })

        payment = add_inputs(family_values(case, "fa", "payments", case.records["payments"][0]), {}, "fa")
        self.assertEqual(payment["organization"].text, "سازمان نمونه")
        self.assertEqual(payment["payment_total"].text, "2000000")
        self.assertEqual(payment["visit_visited_person"].text, "")
        paid = Document(BytesIO(form_document("payments", payment, "fa")))
        self.assertEqual(form_cells(paid)["جمع پرداختی (ریال)"], "2000000")

        visit = add_inputs(family_values(case, "fa", "visits", case.records["visits"][0]), {}, "fa")
        document = Document(BytesIO(form_document("visit", visit, "fa")))
        self.assertEqual(form_cells(document)["نام فرد ملاقات‌شده"], "خانواده نمونه")
        self.assertEqual(form_cells(document)["کد ملی فرد ملاقات‌شده"], "0012345678")
        self.assertEqual(visit["payment_bonus"].text, "")

    def test_custom_template_preserves_styles_and_fills_related_regions(self):
        staff = SimpleNamespace(name="آرش احمدی", values=())
        values = add_inputs(personnel_values((), staff, "fa"), {"reference_number": "۲۴"}, "fa")
        document = Document()
        first = document.add_paragraph()
        first.add_run("سلام {{full").bold = True
        first.add_run("_name}}! ").italic = True
        first.add_run("{{reference_number}}/{{reference_number}}")
        document.add_table(rows=1, cols=1).cell(0, 0).text = "{{full_name}}"
        document.sections[0].header.paragraphs[0].text = "شماره {{reference_number}}"

        filled = Document(BytesIO(fill_template(docx_bytes(document), values)))
        self.assertEqual(filled.paragraphs[0].text, "سلام آرش احمدی! ۲۴/۲۴")
        self.assertTrue(filled.paragraphs[0].runs[0].bold)
        self.assertTrue(filled.paragraphs[0].runs[1].italic)
        self.assertEqual(filled.tables[0].cell(0, 0).text, "آرش احمدی")
        self.assertEqual(filled.sections[0].header.paragraphs[0].text, "شماره ۲۴")

    def test_custom_template_rejects_bad_archive_and_unsupported_relationship(self):
        with self.assertRaisesRegex(TemplateError, "^invalid$"):
            fill_template(b"test", {})
        document = Document()
        document.add_paragraph("{{unrecognized}}")
        with self.assertRaises(UnknownPlaceholders) as error:
            fill_template(docx_bytes(document), {})
        self.assertEqual(error.exception.names, ("unrecognized",))
        document.part.relate_to("https://example.com", RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
        with self.assertRaisesRegex(TemplateError, "^unsupported$"):
            fill_template(docx_bytes(document), {})
