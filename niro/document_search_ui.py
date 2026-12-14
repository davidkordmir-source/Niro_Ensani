"""Find and open local document attachments from their original case."""

from pathlib import Path
from threading import Event

from PySide6.QtCore import QItemSelectionModel, QTimer, Qt
from PySide6.QtWidgets import QDialog, QFileDialog, QLineEdit, QPlainTextEdit, QSplitter, QVBoxLayout

from .audit import details
from .document_search import DocumentSearch
from .family import FamilyConflictError
from .office_ui import RowsTable, actions
from .state import atomic_file
from .widgets import button, label
from .workbook import WorkbookError


COPY = {
    "title": ("جست‌وجوی مدارک", "Document search"),
    "hint": ("نام، شماره نامه یا عبارتی از متن مدرک", "Name, reference number, or words from a document"),
    "search": ("جست‌وجو", "Search"),
    "scanning": ("در حال خواندن مدارک روی این دستگاه…", "Reading documents on this device…"),
    "stopping": ("در حال توقف جست‌وجو…", "Stopping the search…"),
    "stop": ("توقف جست‌وجو", "Stop search"),
    "counts": ("{hits} نتیجه از {scanned} مدرک", "{hits} results across {scanned} documents"),
    "cancelled": ("جست‌وجو متوقف شد. نتایج تا این مرحله نمایش داده می‌شوند.", "Search stopped. Results so far are shown."),
    "limits": ("متن {count} مدرک به‌طور کامل خوانده نشد. نام فایل و مشخصات پرونده همچنان قابل جست‌وجو هستند.",
               "Text could not be fully read in {count} documents. Their filenames and case details are still searchable."),
    "metadata_help": ("حساب شما می‌تواند در نام فایل و مشخصات پرونده جست‌وجو کند.",
                      "Your account can search filenames and case details."),
    "owner": ("نام پرونده", "Case"),
    "title_column": ("عنوان مدرک", "Document title"),
    "file": ("نام فایل", "Filename"),
    "source": ("بخش", "Section"),
    "state": ("خواندن متن", "Text extraction"),
    "office": ("پروندهٔ پرسنلی", "Personnel dossier"),
    "family": ("خانواده شهدا", "Martyrs’ families"),
    "ready": ("خوانده شد", "Read"),
    "metadata": ("مشخصات فایل", "File details"),
    "unsupported": ("قالب پشتیبانی نمی‌شود", "Unsupported format"),
    "oversize": ("بزرگ‌تر از سقف پردازش", "Over processing limit"),
    "partial": ("ناقص", "Partial"),
    "failed": ("خواندن ناموفق", "Read failed"),
    "empty": ("متنی پیدا نشد", "No text found"),
    "stale": ("فایل تغییر کرده", "File changed"),
    "preview": ("متن استخراج‌شده", "Extracted text"),
    "preview_empty": ("برای دیدن متن استخراج‌شده یک نتیجه را انتخاب کنید.", "Select a result to see its extracted text."),
    "open": ("باز کردن پرونده", "Open case"),
    "export": ("ذخیرهٔ اصل مدرک", "Save original"),
    "saved": ("اصل مدرک ذخیره شد.", "Original document saved."),
}


class DocumentSearchDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window, self.account = window, window.account
        self.service = DocumentSearch(window.store, window.office_store, window.family_store)
        self.view = window.view
        self.results = ()
        self.search_stop = None
        self.busy = False
        self.close_pending = False

        self.setWindowTitle(self.text("title"))
        self.resize(915, 665)
        body = QVBoxLayout(self)
        body.setContentsMargins(18, 16, 18, 16)
        body.setSpacing(9)
        self.query = QLineEdit()
        self.query.setAccessibleName(self.text("hint"))
        self.query.setPlaceholderText(self.text("hint"))
        self.query.setMaxLength(350)
        self.search_button = button(self.text("search"), "primary")
        self.stop_button = button(self.text("stop"))
        self.stop_button.hide()
        actions(body, self.query, self.search_button, self.stop_button)
        self.info = label("", "smallMuted", True)
        body.addWidget(self.info)
        panes = QSplitter(Qt.Orientation.Vertical)
        panes.setChildrenCollapsible(False)
        self.table = RowsTable(self.text(key) for key in ("owner", "title_column", "file", "source", "state"))
        self.table.horizontalHeader().setDefaultSectionSize(155)
        panes.addWidget(self.table)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName(self.text("preview"))
        self.preview.setPlaceholderText(self.text("preview_empty"))
        panes.addWidget(self.preview)
        panes.setSizes([280, 190])
        body.addWidget(panes, 1)
        self.notice = label("", "warning", True)
        self.notice.hide()
        body.addWidget(self.notice)
        self.open_button = button(self.text("open"))
        self.export_button = button(self.text("export"))
        self.export_button.setVisible(self.account.exports)
        self.close_button = button(window.t("close"))
        actions(body, self.open_button, self.export_button, self.close_button)

        self.query.returnPressed.connect(self.search)
        self.query.textChanged.connect(self.update_controls)
        self.search_button.clicked.connect(self.search)
        self.stop_button.clicked.connect(self.stop)
        self.table.selectionModel().selectionChanged.connect(self.selected)
        self.table.doubleClicked.connect(self.open_case)
        self.open_button.clicked.connect(self.open_case)
        self.export_button.clicked.connect(self.export_original)
        self.close_button.clicked.connect(self.reject)
        self.info.setText(self.text("metadata_help") if not self.account.exports else "")
        self.update_controls()
        self.query.setFocus()

    def text(self, key, **values):
        return COPY[key][self.window.language == "en"].format(**values)

    def allowed(self):
        return self.window.account == self.account and self.account.sees_sensitive and not self.window.closing

    def update_controls(self, *_):
        selected = self.table.chosen(self.results)
        self.query.setEnabled(not self.busy)
        self.search_button.setEnabled(not self.busy and bool(self.query.text().strip()) and self.allowed())
        self.stop_button.setVisible(self.search_stop is not None)
        self.stop_button.setEnabled(self.search_stop is not None and not self.search_stop.is_set())
        self.table.setEnabled(not self.busy)
        self.open_button.setEnabled(not self.busy and selected is not None and self.allowed())
        self.export_button.setEnabled(not self.busy and selected is not None and self.allowed() and self.account.exports)

    def message(self, text):
        self.notice.setText(text)
        self.notice.setVisible(bool(text))

    def stop(self):
        if self.search_stop is None:
            return
        self.search_stop.set()
        self.info.setText(self.text("stopping"))
        self.update_controls()

    def reject(self):
        if self.busy:
            self.close_pending = True
            self.stop()
            return
        super().reject()

    def closeEvent(self, event):
        if self.busy:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

    def finish(self):
        self.busy = False
        self.search_stop = None
        if self.close_pending or not self.allowed():
            super().reject()
            return False
        self.update_controls()
        return True

    def search(self):
        query = self.query.text().strip()
        if self.busy or not query or not self.allowed():
            return
        self.view = self.window.view
        self.results = ()
        self.table.replace(())
        self.preview.clear()
        self.message("")
        self.info.setText(self.text("scanning"))
        self.busy = True
        stop = self.search_stop = Event()
        self.update_controls()
        self.window.bus.submit(lambda: self.service.search(self.account, self.view, query, should_stop=stop.is_set),
                               self.show_results)

    def show_results(self, results, error):
        if not self.finish():
            return
        if error is not None or self.view is not self.window.view:
            self.info.clear()
            self.message(self.window._reason(error) if error is not None else self.window.t("source_changed"))
            return
        self.results = results.hits
        self.table.replace((hit.document.owner, hit.document.title, hit.document.filename,
                            self.text(hit.document.kind), self.text(hit.status)) for hit in self.results)
        status = self.text("counts", hits=self.window.n(len(self.results)), scanned=self.window.n(results.scanned))
        notes = [status]
        if results.cancelled:
            notes.append(self.text("cancelled"))
        if self.account.exports:
            incomplete = sum(count for key, count in results.status_counts.items() if key != "ready")
            if incomplete:
                notes.append(self.text("limits", count=self.window.n(incomplete)))
        else:
            notes.append(self.text("metadata_help"))
        self.info.setText("\n".join(notes))
        if self.results:
            flags = QItemSelectionModel.SelectionFlag
            self.table.selectionModel().setCurrentIndex(
                self.table.model().index(0, 0), flags.ClearAndSelect | flags.Rows
            )
        self.selected()

    def selected(self, *_):
        result = self.table.chosen(self.results)
        self.preview.setPlainText(result.text if result and self.account.exports else "")
        self.update_controls()

    def open_case(self, *_):
        hit = self.table.chosen(self.results)
        if self.busy or not hit or not self.allowed():
            return
        document = hit.document
        if document.kind == "office" and self.view is not self.window.view:
            self.message(self.window.t("source_changed"))
            return
        self.accept()
        if document.kind == "family":
            QTimer.singleShot(0, self.window, lambda: self.window.open_family_case(document.ref))
        else:
            QTimer.singleShot(0, self.window, lambda: self.window.open_dossier(document.ref))

    def export_original(self):
        hit = self.table.chosen(self.results)
        if self.busy or not hit or not self.allowed() or not self.account.exports:
            return
        document = hit.document
        filename, _ = QFileDialog.getSaveFileName(self, self.text("export"), Path(document.filename).name)
        if not filename or not self.allowed():
            return
        destination = Path(filename)
        if not self.window._destination_allowed(destination):
            return
        if document.kind == "office" and self.view is not self.window.view:
            self.message(self.window.t("source_changed"))
            return

        def write():
            try:
                payload = self.service.content(self.account, document, signature=hit.signature)
            except FamilyConflictError as error:
                raise WorkbookError("source_changed") from error
            atomic_file(destination, payload)

        def done(_, error):
            if self.finish():
                self.message(self.window._reason(error) if error else "")
                if not error:
                    self.info.setText(self.text("saved"))

        self.busy = True
        self.message("")
        self.update_controls()
        audit = details(location="document_search", note=destination.name)
        job = self.window.with_audit(write, "attachment_saved", self.view if document.kind == "office" else None, audit)
        self.window.bus.submit(job, done)
