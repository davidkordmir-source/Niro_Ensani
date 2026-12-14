"""Word form generation from an authorized personnel or family case."""

from __future__ import annotations

from pathlib import Path
import sqlite3

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit, QPlainTextEdit, QScrollArea,
    QTabWidget, QVBoxLayout, QWidget,
)

from .audit import details
from .insights import date_label
from .office import roster
from .record_fields import DateField, date_from_text
from .state import atomic_file, namespace
from .widgets import ComboBox, button, fill_options, label
from .word_forms import (
    FAMILY_FORMS, FORM_NAMES, OFFICE_INPUTS, PERSONNEL_FORMS, TEMPLATE_LIMIT, TemplateError,
    UnknownPlaceholders, add_inputs, family_values, fill_template, form_document, general_label, personnel_values,
)


COPY = {
    "title": ("نامه و فرم Word", "Word letters and forms"),
    "form": ("نوع فرم", "Form"),
    "setup": ("تنظیم فرم", "Form setup"),
    "bindings": ("کلیدهای قالب", "Template fields"),
    "subject": ("پروندهٔ انتخاب‌شده", "Selected case"),
    "record": ("سابقهٔ مرتبط", "Related record"),
    "empty": ("هیچ سابقه‌ای انتخاب نشده", "No record selected"),
    "template": ("قالب سازمانی (.docx)", "Organization template (.docx)"),
    "choose": ("انتخاب فایل", "Choose file"),
    "placeholder": ("فایل Word خود را انتخاب کنید", "Choose your Word file"),
    "save": ("ذخیرهٔ فایل Word", "Save Word file"),
    "saved": ("فایل Word ذخیره شد.", "Word file saved."),
    "guide": ("کلیدها را با آکولادهای دوتایی در متن یا جدول قالب بنویسید. کلیدهای هر ستون اکسل کنار نام آن ستون آمده‌اند.",
              "Place each field in double braces in the template text or table. Excel field keys are listed beside their column labels."),
    "invalid": ("فایل انتخاب‌شده یک سند Word قابل‌خواندن نیست.", "The selected file is not a readable Word document."),
    "unsupported": ("از قالب DOCX معمولی و بدون ماکرو، پیوند خارجی یا محتوای توکار استفاده کنید.",
                    "Use a standard DOCX template without macros, external links or embedded objects."),
    "size": ("قالب باید حداکثر ۲۵ مگابایت باشد.", "The template must be no larger than 25 MB."),
    "unknown": ("این کلیدها در پرونده موجود نیستند: {names}", "These fields are unavailable: {names}"),
    "no_placeholders": ("هیچ کلید قالبی پیدا نشد. در سند کلیدی مثل {example} بگذارید.",
                        "No template fields were found. Add a field such as {example} to the document."),
    "same": ("فایل خروجی را در مسیر دیگری از قالب ذخیره کنید.", "Save the output at a different path than the template."),
    "stale_family": ("پرونده تغییر کرده است. فرم را دوباره از پرونده باز کنید.", "This case has changed. Open the form again from the case."),
    "date_invalid": ("تاریخ «{field}» معتبر نیست.", "Enter a valid {field}."),
}
DATE_INPUTS = {"issue_date", "effective_date"}
FORM_INPUTS = {
    "new_position": {"promotion", "custom"},
    "new_rank": {"promotion", "custom"},
    "effective_date": {"promotion", "renewal", "custom"},
    "contract_duration": {"renewal", "custom"},
}


def word_forms_title(language):
    return COPY["title"][language == "en"]


class _WordFormsDialog(QDialog):
    def __init__(self, window, title, forms, parent):
        super().__init__(parent or window)
        self.window, self.account = window, window.account
        self.language, self.t = window.language, window.t
        self.busy = False
        self.template_path = None
        self.setWindowTitle(word_forms_title(self.language))
        self.resize(690, 650)

        body = QVBoxLayout(self)
        heading = label(self.text("subject") + " · " + title, "sectionTitle", True)
        body.addWidget(heading)
        self.tabs = QTabWidget()
        body.addWidget(self.tabs, 1)

        setup = QScrollArea()
        setup.setWidgetResizable(True)
        options = QWidget()
        setup.setWidget(options)
        self.form = QFormLayout(options)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.tabs.addTab(setup, self.text("setup"))

        self.kind = ComboBox()
        fill_options(self.kind, ((key, FORM_NAMES[key][self.language == "en"]) for key in forms))
        self.add_row(self.text("form"), self.kind)
        self.record = ComboBox()
        self.record.setMinimumContentsLength(12)
        self.record.setSizeAdjustPolicy(ComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.add_row(self.text("record"), self.record)
        self.template_row = QWidget()
        template_controls = QHBoxLayout(self.template_row)
        template_controls.setContentsMargins(0, 0, 0, 0)
        self.template = QLineEdit()
        self.template.setReadOnly(True)
        self.template.setPlaceholderText(self.text("placeholder"))
        self.choose_button = button(self.text("choose"))
        template_controls.addWidget(self.template, 1)
        template_controls.addWidget(self.choose_button)
        self.add_row(self.text("template"), self.template_row)

        today = date_label(QDate.currentDate(), self.language)
        self.inputs = {}
        for key in OFFICE_INPUTS:
            if key in DATE_INPUTS:
                control = DateField(today if key == "issue_date" else "", self.language)
            elif key == "extra_notes":
                control = QPlainTextEdit()
                control.setFixedHeight(90)
            else:
                control = QLineEdit()
                control.setMaxLength(300)
            self.inputs[key] = control
            self.add_row(general_label(key, self.language), control)

        binding_tab = QWidget()
        binding_layout = QVBoxLayout(binding_tab)
        binding_layout.addWidget(label(self.text("guide"), "smallMuted", True))
        self.reference = QPlainTextEdit()
        self.reference.setReadOnly(True)
        binding_layout.addWidget(self.reference, 1)
        self.tabs.addTab(binding_tab, self.text("bindings"))

        self.notice = label("", "warning", True)
        self.notice.hide()
        body.addWidget(self.notice)
        footer = QHBoxLayout()
        self.save_button = button(self.text("save"), "primary")
        close = button(window.t("close"))
        footer.addWidget(self.save_button)
        footer.addWidget(close)
        footer.addStretch(1)
        body.addLayout(footer)
        self.choose_button.clicked.connect(self.choose_template)
        self.kind.currentIndexChanged.connect(self.update_form)
        self.record.currentIndexChanged.connect(self.show_bindings)
        self.save_button.clicked.connect(self.save)
        close.clicked.connect(self.reject)

    def text(self, key, **values):
        value = COPY[key][self.language == "en"]
        return value.format(**values) if values else value

    def add_row(self, caption, control):
        title = label(caption, "smallMuted", True)
        title.setBuddy(control)
        control.setAccessibleName(caption)
        self.form.addRow(title, control)

    def row_visible(self, control, visible):
        self.form.labelForField(control).setVisible(visible)
        control.setVisible(visible)

    def allowed(self):
        account = self.window.account
        return account == self.account and account.sees_sensitive and account.exports

    def current(self):
        return self.allowed()

    def update_form(self, *_):
        kind = self.kind.currentData()
        options = self.related_records(kind) if self.allowed() else []
        fill_options(self.record, [(None, self.text("empty")), *options])
        self.row_visible(self.record, bool(options))
        self.row_visible(self.template_row, kind == "custom")
        for key, available in FORM_INPUTS.items():
            self.row_visible(self.inputs[key], kind in available)
        self.save_button.setEnabled(self.allowed() and (kind != "custom" or self.template_path is not None))
        self.show_bindings()

    def show_bindings(self, *_):
        if self.allowed():
            bindings = add_inputs(self.bindings(), {}, self.language)
            self.reference.setPlainText("\n".join(f"{{{{{key}}}}}   —   {item.label}" for key, item in bindings.items()))
        else:
            self.reference.clear()

    def choose_template(self):
        if not self.allowed():
            return
        filename, _ = QFileDialog.getOpenFileName(self, self.text("choose"), "", "Word (*.docx)")
        if not filename:
            return
        path = Path(filename)
        if path.suffix.casefold() != ".docx":
            self.message(self.text("unsupported"))
            return
        self.template_path = path
        self.template.setText(path.name)
        self.save_button.setEnabled(True)
        self.message("")

    def message(self, text):
        self.notice.setText(text)
        self.notice.setVisible(bool(text))

    def reject(self):
        if not self.busy:
            super().reject()

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
        else:
            super().closeEvent(event)

    def save(self):
        if self.busy or not self.current():
            return
        kind = self.kind.currentData()
        inputs = {}
        for key, control in self.inputs.items():
            if key in FORM_INPUTS and kind not in FORM_INPUTS[key]:
                continue
            value = (control.toPlainText() if isinstance(control, QPlainTextEdit) else control.text()).strip()
            if key in DATE_INPUTS and value and not date_from_text(value).isValid():
                self.message(self.text("date_invalid", field=general_label(key, self.language)))
                self.tabs.setCurrentIndex(0)
                control.setFocus()
                return
            inputs[key] = value
        custom = self.template_path if kind == "custom" else None
        if kind == "custom" and not custom:
            return
        filename, _ = QFileDialog.getSaveFileName(self, self.text("save"), f"{kind}.docx", "Word (*.docx)")
        if not filename:
            return
        destination = self.window._extension(Path(filename), ".docx")
        if not self.current() or not self.window._destination_allowed(destination):
            return
        if custom and custom.resolve() == destination.resolve():
            self.message(self.text("same"))
            return
        values = add_inputs(self.bindings(), inputs, self.language)
        language = self.language

        def write():
            if custom:
                with custom.open("rb") as stream:
                    data = stream.read(TEMPLATE_LIMIT + 1)
                payload = fill_template(data, values)
            else:
                payload = form_document(kind, values, language)
            atomic_file(destination, payload)

        work = self.window.with_audit(
            write, "logged_export", getattr(self, "view", None),
            details(location="scope_local", note=FORM_NAMES[kind][language == "en"]),
        )
        self.busy = True
        self.setEnabled(False)
        self.message(self.t("working"))

        def complete(_, error):
            self.setEnabled(True)
            self.busy = False
            if isinstance(error, UnknownPlaceholders):
                self.message(self.text("unknown", names=", ".join(error.names[:12])))
            elif isinstance(error, TemplateError):
                if str(error) == "no_placeholders":
                    self.message(self.text("no_placeholders", example="{{full_name}}"))
                else:
                    self.message(self.text(str(error)))
            elif error:
                self.message(self.window._reason(error))
            else:
                self.window.notify(self.text("saved"))
                self.accept()

        self.window.bus.submit(work, complete)


class PersonnelFormsDialog(_WordFormsDialog):
    def __init__(self, window, person, parent=None):
        self.view = window.view
        self.person = None
        self.events = ()
        if self.view and window.account.sees_sensitive and window.account.exports:
            staff = roster(self.view)
            self.person = next((item for item in staff if item.ref == person.ref), None)
            if self.person and self.person.tokens:
                selected = set(self.person.tokens)
                ambiguous = {token for item in staff if item.ref != self.person.ref for token in item.tokens}
                scope = namespace(self.view.snapshot)
                try:
                    self.events = window.office_store.entries(scope, "profile", selected - ambiguous)
                except (OSError, sqlite3.Error):
                    self.events = ()
        title = self.person.name if self.person else ""
        super().__init__(window, title, PERSONNEL_FORMS, parent)
        self.update_form()

    def allowed(self):
        return self.person is not None and super().allowed()

    def current(self):
        if not self.allowed():
            return False
        if self.window.view is not self.view:
            self.message(self.t("source_changed"))
            return False
        return True

    def related_records(self, kind):
        event_type = {"renewal": "contract", "promotion": "promotion"}.get(kind)
        return [(index, " · ".join(filter(None, (entry.day, entry.data.get("title", "")))))
                for index, entry in enumerate(self.events) if not event_type or entry.data.get("type") == event_type]

    def bindings(self):
        index = self.record.currentData()
        event = self.events[index] if index is not None else None
        localized_type = ""
        if event and event.data.get("type"):
            try:
                localized_type = self.t("event_" + event.data["type"])
            except KeyError:
                localized_type = ""
        return personnel_values(self.view.snapshot.columns, self.person, self.language, event, localized_type)


class FamilyFormsDialog(_WordFormsDialog):
    def __init__(self, window, case, parent=None):
        self.case = None
        if window.account.sees_sensitive and window.account.exports:
            self.case = self.latest(window, case.key)
        title = self.case.fields.get("full_name", "") if self.case else ""
        super().__init__(window, title, FAMILY_FORMS, parent)
        self.update_form()

    @staticmethod
    def latest(window, key):
        try:
            return next((case for case in window.family_store.cases(window.account) if case.key == key), None)
        except (OSError, sqlite3.Error, ValueError):
            return None

    def allowed(self):
        return self.case is not None and super().allowed()

    def current(self):
        if not self.allowed():
            return False
        latest = self.latest(self.window, self.case.key)
        if not latest or latest.revision != self.case.revision:
            self.message(self.text("stale_family"))
            return False
        return True

    def related_records(self, kind):
        sections = {"visit": ("visits",), "payments": ("payments",), "custom": tuple(self.case.records)}[kind]
        options = []
        for section in sections:
            for index, record in enumerate(self.case.records.get(section, ())):
                desc = next((record[key] for key in ("visited_person", "full_name", "title", "payslip", "request")
                             if record.get(key)), "")
                desc = " ".join(desc.split())[:55]
                title = " · ".join(filter(None, (self.t("family_" + section), self.window.n(index + 1),
                                                 record.get("date", ""), desc)))
                options.append((f"{section}:{index}", title))
        return options

    def bindings(self):
        selected = self.record.currentData()
        if selected:
            section, index = selected.split(":")
            return family_values(self.case, self.language, section, self.case.records[section][int(index)])
        return family_values(self.case, self.language)
