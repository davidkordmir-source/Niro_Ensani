"""Installed-runtime checks for the local workflow tools."""

from unittest.mock import patch

from PySide6.QtCore import QBuffer, QEventLoop, QIODevice, QItemSelectionModel, QPoint, QPointF, QSettings, QTimer
from PySide6.QtGui import QFont, QImage, QPainter, QPdfWriter
from PySide6.QtWidgets import QDialog, QFileDialog, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton

from .office import Entry, OfficeStore, iso_day, roster
from .state import Store, namespace
from .widgets import ComboBox


def _wait_for(ready, description, timeout=8000):
    if not ready():
        loop = QEventLoop()
        observer = QTimer()
        observer.timeout.connect(lambda: loop.quit() if ready() else None)
        observer.start(20)
        cutoff = QTimer()
        cutoff.setSingleShot(True)
        cutoff.timeout.connect(loop.quit)
        cutoff.start(timeout)
        loop.exec()
        cutoff.stop()
        observer.stop()
    assert ready(), description


def _visit_dialog(app, launch, expected, visit):
    outcome = []

    def run():
        dialog = app.activeModalWidget()
        try:
            assert isinstance(dialog, expected), f"Did not open {expected.__name__}"
            visit(dialog)
        except Exception as error:
            outcome.append(error)
        else:
            outcome.append(None)
        finally:
            if isinstance(dialog, QDialog) and dialog.isVisible():
                dialog.reject()

    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(run)
    timer.start(0)
    launch()
    timer.stop()
    assert outcome, f"Could not open {expected.__name__}"
    if outcome[0] is not None:
        raise outcome[0]


def _select(table, row):
    flags = QItemSelectionModel.SelectionFlag
    index = table.model().index(row, 0)
    assert index.isValid(), f"Table row {row} does not exist"
    table.selectionModel().setCurrentIndex(index, flags.ClearAndSelect | flags.Rows)


def _check_workdesk(app, window, today, family):
    nav = window.nav["workdesk"]
    nav.click()
    desk = window.workdesk
    assert window.stack.currentWidget() is desk
    desk.reload()
    _wait_for(lambda: any(item.kind == "birthday" for item in desk.items), "No birthday in the workdesk")
    row, item = next((index, item) for index, item in enumerate(desk.filtered)
                     if item.kind == "request" and item.source.subject == family.key)
    _select(desk.deadline_table, row)
    assert desk.open_button.isEnabled() and desk.create_button.isEnabled()

    def create_linked(editor):
        title = editor.findChild(QLineEdit, "task_title")
        assert title.text() == item.caption
        editor.findChild(QLineEdit, "task_due").setText(iso_day(today.addDays(7)))
        editor.findChild(QPlainTextEdit, "task_notes").setPlainText("Verify the synthetic request")
        editor.findChild(QPushButton, "task_save").click()
        assert editor.result() == QDialog.DialogCode.Accepted

    _visit_dialog(app, desk.create_button.click, QDialog, create_linked)
    saved = window.task_store.lookup(window.account, item.source)
    assert saved.source == item.source and saved.due == iso_day(today.addDays(7))
    assert saved.notes == "Verify the synthetic request"

    desk.tabs.setCurrentIndex(1)
    panel = desk.task_panel
    panel.reload()
    _select(panel.table, next(index for index, task in enumerate(panel.rows) if task.id == saved.id))

    def complete(editor):
        status = editor.findChild(ComboBox, "task_status")
        status.setCurrentIndex(status.findData("done"))
        editor.findChild(QPlainTextEdit, "task_outcome").setPlainText("Synthetic request handled")
        editor.findChild(QPushButton, "task_save").click()
        assert editor.result() == QDialog.DialogCode.Accepted

    _visit_dialog(app, panel.edit_button.click, QDialog, complete)
    assert saved.id not in {task.id for task in panel.rows}
    panel.status.setCurrentIndex(panel.status.findData("done"))
    _select(panel.table, next(index for index, task in enumerate(panel.rows) if task.id == saved.id))
    assert panel.table.chosen(panel.rows).outcome == "Synthetic request handled"
    panel.source_button.click()
    assert window.page_key == "martyrs" and window.family_page.case.key == family.key
    return saved.id


def _pdf_fixture():
    output = QBuffer()
    assert output.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QPdfWriter(output)
    painter = QPainter(writer)
    assert painter.isActive()
    painter.setFont(QFont("Arial", 35))
    painter.drawText(100, 800, "PDF ARCHIVE 7639")
    painter.end()
    del writer
    return bytes(output.data())


def _check_documents(app, window, today):
    from .document_search import extract_document, search_text
    from .document_search_ui import DocumentSearchDialog

    image = QImage(1200, 170, QImage.Format.Format_RGB32)
    image.fill(0xffffffff)
    painter = QPainter(image)
    font = QFont("Vazirmatn")
    font.setPixelSize(62)
    painter.setFont(font)
    painter.drawText(QPoint(45, 114), "این یک نامه رسمی است ۴۸۲۷")
    painter.end()
    payload = QBuffer()
    assert payload.open(QIODevice.OpenModeFlag.WriteOnly) and image.save(payload, "PNG")
    result = extract_document("archive-scan.png", bytes(payload.data()))
    assert result.status == "ready" and "نامه رسمی" in search_text(result.text), (
        f"Persian OCR smoke failed: {result.status}, {result.text!r}"
    )
    pdf = extract_document("archive.pdf", _pdf_fixture())
    assert pdf.status == "ready" and "7639" in pdf.text, f"PDF smoke failed: {pdf.status}, {pdf.text!r}"

    person = roster(window.view)[0]
    scope = namespace(window.view.snapshot)
    entry = Entry("profile", person.tokens[0], iso_day(today), {
        "type": "document", "title": "Archive fixture", "file": "archive-smoke.txt",
    })
    content = "بایگانی نامه آزمایشی ۴۶۸۲۹".encode()
    window.office_store.save(scope, (entry,), window.actor(), "dossier_saved", attachment=content)

    def search(dialog):
        dialog.query.setText("نامه 46829")
        dialog.search_button.click()
        _wait_for(lambda: bool(dialog.results), "Could not find a Persian phrase inside the attached document")
        assert [hit.document.filename for hit in dialog.results] == ["archive-smoke.txt"]

    window.set_page("office", animate=False)
    _visit_dialog(app, window.office_page.actions["document_search"][0].click, DocumentSearchDialog, search)
    return entry, content


def _check_word_forms(app, window, root, family):
    from docx import Document

    from .word_forms_ui import FamilyFormsDialog, PersonnelFormsDialog

    def export(dialog, form, output, required):
        def save(box):
            index = box.kind.findData(form)
            assert index >= 0
            box.kind.setCurrentIndex(index)
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(output), "")):
                box.save_button.click()
            _wait_for(lambda: not box.busy, "Word form export did not finish")
            assert box.result() == QDialog.DialogCode.Accepted, box.notice.text()

        _visit_dialog(app, dialog.exec, type(dialog), save)
        doc = Document(output)
        paragraphs = [line.text for line in doc.paragraphs]
        paragraphs.extend(cell.text for table in doc.tables for row in table.rows for cell in row.cells)
        assert required in "\n".join(paragraphs), "The generated form did not include the selected personnel record"

    person = roster(window.view)[0]
    export(PersonnelFormsDialog(window, person), "renewal", root / "renewal-smoke.docx", person.name)
    export(FamilyFormsDialog(window, family), "payments", root / "payments-smoke.docx", family.fields["full_name"])


def _check_import(app, window, root):
    import xlsxwriter

    from .import_batch_ui import ImportBatchDialog
    from .workbook import read_workbook

    target = window.view.snapshot
    original = target.path.read_bytes()
    source = root / "incremental-input.xlsx"
    name, code, city = (target.columns[index] for index in (0, 4, 7))
    with xlsxwriter.Workbook(source) as book:
        sheet = book.add_worksheet()
        sheet.write_row(0, 0, (name.label, code.label, city.label))
        sheet.write_row(1, 0, (target.rows[0].values[0], target.rows[0].values[4], "رشت"))
        sheet.write_row(2, 0, ("آزمایش ورود", "0910", "همدان"))

    def review(dialog):
        dialog.load_source(source)
        _wait_for(lambda: not dialog.busy and dialog.source is not None, "Could not load the incoming XLSX")
        dialog.preview_button.click()
        _wait_for(lambda: not dialog.busy and dialog.plan is not None, "The XLSX preview failed")
        assert sorted(row.status for row in dialog.plan.rows) == ["add", "edit"]
        assert target.path.read_bytes() == original, "Preview modified the live workbook"
        dialog.select_all_button.click()
        assert dialog.commit_button.isEnabled()
        with patch("niro.import_batch_ui.confirm", return_value=True):
            dialog.commit_button.click()
            _wait_for(lambda: not dialog.busy, "Could not apply the reviewed import")
            updated = read_workbook(target.path)
            assert len(updated.rows) == 2 and updated.rows[0].values[7] == "رشت"
            assert dialog.undo_button.isEnabled(), "No undo offered after the confirmed import"
            dialog.undo_button.click()
            _wait_for(lambda: not dialog.busy, "Could not undo the XLSX import")
        assert target.path.read_bytes() == original, "Undo did not restore the previous workbook"

    window.set_page("office", animate=False)
    _visit_dialog(app, window.office_page.actions["import_batch"][0].click, ImportBatchDialog, review)


def _check_recovery(window, root, family, task, entry, content):
    from .access import Access, Account
    from .family import FamilyStore
    from .recovery import (
        BackupArchive, apply_pending_restore, capture_settings, make_backup, pending_restore, restore_employee,
        restore_family, stage_profile_restore,
    )
    from .tasks import TaskStore

    snapshot = window.view.snapshot
    scope = namespace(snapshot)
    people = roster(window.view)
    saved_path = root / "workspace-smoke.nirobackup"
    preferences = capture_settings(window.settings)
    make_backup(window.store, window.account, saved_path, snapshot, include_workbook=True, settings=preferences)
    target = Store(root / "smoke-restored")
    restore_access = Access(target)
    operator = restore_access.save(Account(), "Restore fixture", "smoke-restore-auth", "admin", True, True)
    office = OfficeStore(target, account=operator)
    families = FamilyStore(target)
    with BackupArchive(saved_path) as archive:
        workbook_copy = root / "recovery-copy.xlsx"
        archive.copy_workbook(workbook_copy)
        assert workbook_copy.read_bytes() == snapshot.path.read_bytes()
        assert restore_employee(target, operator, archive, scope, people, people[0]) > 0
        assert office.attachment(scope, entry) == content
        assert restore_employee(target, operator, archive, scope, people, people[0]) == 0
        recovered = restore_family(target, operator, archive, family.key)
        receipt_id = recovered.records["payments"][0]["receipt_id"]
        assert families.receipt(operator, recovered, receipt_id) == b"Example payslip"
        stage_profile_restore(target, operator, archive)
    assert pending_restore(target.directory)
    settings = QSettings(str(root / "smoke-restored.ini"), QSettings.Format.IniFormat)
    settings.setValue("workbook", "restore-target.xlsx")
    settings.setValue("theme", "neon_night")
    safety = apply_pending_restore(target.directory, settings)
    assert safety.is_file() and not pending_restore(target.directory)
    assert settings.value("theme") == preferences["theme"]
    assert settings.value("workbook") == "restore-target.xlsx"
    reopened = Store(target.directory)
    assert Access(reopened).authenticate(window.account.name, "test-room-admin") == window.account
    assert TaskStore(reopened).get(window.account, task).outcome == "Synthetic request handled"


def smoke_workspace(app, window, root, today):
    """Check all six local workflow tools using the application's synthetic test profile."""
    from .assistant_ui import AssistantDialog

    def ask(dialog):
        dialog.question.setText("گزارش وضعیت اشتغال قطع همکاری")
        dialog.submit.click()
        _wait_for(lambda: not dialog.busy, "Assistant did not respond")
        assert dialog.answer.count == 1
        dialog.prepare.click()

    window.set_page("dashboard", animate=False)
    _visit_dialog(app, window.dashboard.assistant.click, AssistantDialog, ask)
    assert window.page_key == "reports" and len(window.reports.rule_values()) == 1
    family, = window.family_store.cases(window.account)
    task = _check_workdesk(app, window, today, family)
    entry, content = _check_documents(app, window, today)
    _check_word_forms(app, window, root, family)
    _check_import(app, window, root)
    _check_recovery(window, root, family, task, entry, content)
    _check_database_and_dashboard(app, window, root, entry, content)


def _check_database_and_dashboard(app, window, root, entry, content):
    from hashlib import sha256

    import xlsxwriter
    from PIL import Image

    from .bank import PersonnelBank
    from .import_batch_ui import ImportBatchDialog
    from .office_ui import DossierDialog
    from .photos import photo_extensions, portrait_bytes

    workbook = window.view.snapshot
    original = sha256(workbook.path.read_bytes()).digest()
    scope = namespace(workbook)
    birthday_entries = window.office_store.entries(scope, "birthday_relative")

    def migrate(dialog):
        assert dialog.database and dialog.migrate_button.isEnabled()
        with patch("niro.import_batch_ui.confirm", return_value=True):
            dialog.migrate_button.click()
            _wait_for(lambda: window.database_active and not dialog.busy, "Database migration did not complete")

    _visit_dialog(app, window.open_database, ImportBatchDialog, migrate)
    assert namespace(window.view.snapshot) == scope
    person = roster(window.view)[0]
    assert entry.subject in person.tokens and window.office_store.attachment(scope, entry) == content
    assert window.office_store.entries(scope, "birthday_relative", set(person.tokens)) == birthday_entries
    assert sha256(workbook.path.read_bytes()).digest() == original

    incoming = root / "bank-next-smoke.xlsx"
    with xlsxwriter.Workbook(incoming) as bank_source:
        sheet = bank_source.add_worksheet()
        sheet.write_row(0, 0, ("کد پرسنلی", "نام", "واحد نمونه"))
        sheet.write_row(1, 0, ("01000", "کارمند آزمایشی جدید", "خدمات"))

    def import_excel(dialog):
        dialog.load_source(incoming)
        _wait_for(lambda: dialog.source is not None and not dialog.busy, "Database import did not read an Excel source")
        dialog.preview_button.click()
        _wait_for(lambda: dialog.plan is not None and not dialog.busy, "Database import did not produce a preview")
        assert dialog.plan.rows[0].status == "add"
        dialog.select_all_button.click()
        with patch("niro.import_batch_ui.confirm", return_value=True):
            dialog.commit_button.click()
            _wait_for(lambda: not dialog.busy, "Database import did not commit")
        assert len(window.view.records) == 2 and window.bank.can_undo()

    _visit_dialog(app, window.open_database, ImportBatchDialog, import_excel)
    reopened = PersonnelBank(Store(window.store.directory)).view()
    assert reopened.records == window.view.records
    assert "01000" in reopened.records[-1].values

    photo_extensions()
    image = Image.new("RGB", (240, 180), "#267467")
    jpg = root / "portrait.JPG"
    heic = root / "portrait.HEIC"
    image.save(jpg)
    image.save(heic, "HEIF")
    assert portrait_bytes(heic), "HEIC codec did not load from the installer"

    def load_portrait(dialog):
        _wait_for(lambda: dialog.tasks_button.isEnabled() and not dialog.busy, "Dossier did not load after migration")
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(jpg), "")), patch.object(
            QMessageBox, "information"
        ):
            dialog.import_photos(True)
            _wait_for(lambda: not dialog.photo.pixmap().isNull() and not dialog.busy, "JPG did not load in the dossier")

    _visit_dialog(app, lambda: window.open_dossier(person.ref), DossierDialog, load_portrait)

    window.set_page("dashboard", animate=False)
    board = window.dashboard.board
    window.dashboard.layout_button.setChecked(True)
    assert {"metric:0", "metric:1", "metric:2", "trend", "employment"} <= board.positions.keys()
    stat = board.positions["metric:0"]
    assert board.begin("metric:0", QPointF(0, 0), False)
    board.end(QPointF(-board._pitch() * 4, 3 * 64))
    moved = board.positions["metric:0"]
    assert moved.x != stat.x and moved.y != stat.y
    board.adjust("metric:0", 1, 1, resize=True)
    resized = board.positions["metric:0"]
    assert resized.width > moved.width and resized.height > moved.height
    assert not any(tile.overlaps(resized) for key, tile in board.positions.items() if key != "metric:0")
    assert window._board_settings()["metric:0"] == resized.values()
    window._show_metadata()
    assert board.positions["metric:0"] == resized
    window.dashboard.layout_button.setChecked(False)
