"""Profile backup and recovery controls."""

from datetime import datetime
import os
from pathlib import Path

from PySide6.QtWidgets import QCheckBox, QFileDialog, QInputDialog, QMessageBox

from .office import roster
from .office_ui import OfficeDialog, actions, confirm
from .recovery import (
    BACKUP_SUFFIX, BackupArchive, RecoveryError, can_backup, can_restore_profile, can_restore_records,
    capture_settings, make_backup, pending_restore, restore_employee, restore_family, stage_profile_restore,
)
from .widgets import button, label
from .workbook import normalize


_TEXT = {
    "title": ("پشتیبان‌گیری و بازیابی", "Backup and recovery"),
    "make": ("ساخت نسخه پشتیبان", "Create backup"),
    "pick": ("باز کردن نسخه پشتیبان", "Open backup"),
    "include": ("فایل اکسل فعال هم در نسخه پشتیبان باشد", "Include the active Excel file"),
    "about": (
        "نسخهٔ پشتیبان داده‌های محلی برنامه، حساب‌ها، سوابق، پیوست‌ها، تاریخچه و تنظیمات برنامه را در بر می‌گیرد. "
        "فایل اکسل اختیاری است و هنگام بازیابی می‌توانید کپی آن را جداگانه ذخیره کنید.",
        "The archive includes local data, accounts, records, attachments, activity history, and app settings. "
        "You can include the Excel file and recover it separately as a copy.",
    ),
    "dpapi": (
        "در ویندوز، نسخهٔ پشتیبان با حساب فعلی ویندوز رمزگذاری می‌شود. بازیابی را روی همین دستگاه و با همین حساب انجام دهید.",
        "Windows encrypts the archive for the current Windows user. Restore it using the same account on this computer.",
    ),
    "local": (
        "در این سیستم نسخهٔ پشتیبان رمزگذاری نمی‌شود. آن را در محل خصوصی نگه دارید.",
        "On this system, the archive is unencrypted. Store it in a private location.",
    ),
    "create_done": ("نسخهٔ پشتیبان بررسی و ذخیره شد.", "Backup verified and saved."),
    "loaded": ("نسخه پشتیبان {date}", "Backup from {date}"),
    "copy_book": ("ذخیرهٔ کپی اکسل", "Save Excel copy"),
    "restore_employee": ("بازیابی پروندهٔ پرسنلی", "Restore personnel dossier"),
    "restore_family": ("بازیابی پروندهٔ خانواده شهدا", "Restore martyr’s family case"),
    "restore_all": ("بازیابی کامل داده‌های محلی", "Restore all local data"),
    "pick_employee": ("فرد را در بانک فعال انتخاب کنید", "Select an employee in the active workbook"),
    "pick_family": ("پرونده را از نسخهٔ پشتیبان انتخاب کنید", "Select a case in the backup"),
    "employee_body": (
        "سوابق، پیوست‌ها و کارهای قابل‌بازیابی {name} افزوده می‌شوند. رکوردهای فعلی حفظ می‌شوند.",
        "Restore missing local records, attachments, and eligible tasks for {name}. Current records are preserved.",
    ),
    "family_body": (
        "پروندهٔ {name}، فیش‌های پیوست و کارهای قابل‌بازیابی از نسخهٔ پشتیبان بازیابی می‌شوند.",
        "Restore the case for {name}, attached payslips, and eligible tasks from this backup.",
    ),
    "all_body": (
        "با راه‌اندازی دوباره، داده‌های محلی، حساب‌های کاربری و تنظیمات برنامه با داده‌های این نسخه جایگزین می‌شوند. "
        "پیش از جایگزینی، یک نسخهٔ ایمنی از داده‌های فعلی ذخیره خواهد شد. "
        "در ورود بعدی از حساب و رمز زمان تهیهٔ پشتیبان استفاده کنید.",
        "On restart, local data, application accounts, and app settings will be replaced by this backup. "
        "The app will save a safety archive of current data first. "
        "Use an account and password from the backup to sign in next time.",
    ),
    "staged": (
        "نسخهٔ پشتیبان برای بازیابی آماده است. برنامه را ببندید و دوباره باز کنید.",
        "The backup is staged. Close and reopen Niro Desk to apply it.",
    ),
    "restored": ("{count} سابقه بازیابی شد.", "{count} records restored."),
    "none_restored": ("این پرونده سابقهٔ گمشده‌ای در نسخه پشتیبان ندارد.", "This backup has no missing records for the selected dossier."),
    "family_restored": ("پرونده و فایل‌های پیوست بازیابی شدند.", "The case and its attached files were restored."),
    "family_missing": ("پروندهٔ خانواده در نسخهٔ پشتیبان پیدا نشد.", "The family case was not found in the archive."),
    "family_already_exists": ("پرونده‌ای با همین شناسه یا کد ملی ثبت شده است.", "A case with this identifier or national ID already exists."),
    "no_families": ("این نسخهٔ پشتیبان پروندهٔ خانواده شهدا ندارد.", "This archive contains no family cases."),
    "invalid_backup": ("نسخهٔ پشتیبان باز نشد. سالم بودن فایل و حساب ویندوز را بررسی کنید.", "Could not read the backup. Check the file and Windows account."),
    "incompatible_backup": ("این نسخهٔ پشتیبان با محیط فعلی سازگار نیست.", "This archive is incompatible with the current installation."),
    "recovery_scope_mismatch": ("برای بازیابی پروندهٔ پرسنلی، همان بانک و شیت زمان پشتیبان‌گیری را باز کنید.", "To restore a personnel dossier, open the workbook and sheet active when this backup was made."),
    "restore_pending": ("یک بازیابی برای اجرای بعدی آماده است.", "A profile restore is already staged."),
}


class ProfileRecoveryDialog(OfficeDialog):
    def __init__(self, window):
        super().__init__(window, "settings", (760, 500))
        self.setWindowTitle(self.text("title"))
        self.content.addWidget(label(self.text("about"), "muted", True))
        self.content.addWidget(label(self.text("dpapi" if os.name == "nt" else "local"), "muted", True))
        self.include = QCheckBox(self.text("include"))
        workbook = self.view is not None and not self.view.snapshot.bank_scope
        self.include.setEnabled(workbook)
        self.include.setChecked(workbook)
        self.content.addWidget(self.include)
        create = button(self.text("make"), "primary")
        pick = button(self.text("pick"))
        for control in (create, pick):
            control.setEnabled(can_backup(self.account))
        create.clicked.connect(self.create_backup)
        pick.clicked.connect(self.choose_archive)
        actions(self.content, create, pick)
        self.archive_status = label("", "sectionTitle", True)
        self.content.addWidget(self.archive_status)
        self.copy = button(self.text("copy_book"))
        self.employee = button(self.text("restore_employee"))
        self.family = button(self.text("restore_family"))
        self.full = button(self.text("restore_all"), "danger")
        self.copy.clicked.connect(self.copy_workbook)
        self.employee.clicked.connect(self.restore_employee)
        self.family.clicked.connect(self.restore_family)
        self.full.clicked.connect(self.restore_all)
        actions(self.content, self.copy, self.employee, self.family)
        actions(self.content, self.full)
        self.content.addStretch()
        self.archive = None
        self.finished.connect(self.release_archive)
        self.update_actions()

    def text(self, key, **values):
        return _TEXT[key][self.language == "en"].format(**values)

    def perform(self, work, done):
        def attempt():
            try:
                return work(), None
            except RecoveryError as error:
                return None, error

        def ready(result):
            value, error = result
            if error is None:
                done(value)
            elif error.args[0] in _TEXT:
                self.message(self.text(error.args[0]))
            else:
                self.problem(error.args[0])

        self.run(attempt, ready)

    def update_actions(self):
        pending = pending_restore(self.window.store.directory)
        self.copy.setEnabled(bool(self.archive and self.archive.workbook.is_file()))
        selective = self.archive and can_restore_records(self.account) and not pending
        self.employee.setEnabled(bool(selective and self.scope))
        self.family.setEnabled(bool(selective))
        self.full.setEnabled(bool(self.archive and can_restore_profile(self.account) and not pending))
        if pending:
            self.message(self.text("restore_pending"))

    def release_archive(self):
        if self.archive:
            self.archive.close()
            self.archive = None

    def choose_archive(self):
        if not can_backup(self.account):
            return
        path, _ = QFileDialog.getOpenFileName(self, self.text("pick"), "", f"Niro Desk (*{BACKUP_SUFFIX})")
        if not path:
            return

        def selected(archive):
            self.release_archive()
            self.archive = archive
            date = archive.created.astimezone().strftime("%Y-%m-%d %H:%M")
            self.archive_status.setText(self.text("loaded", date=date))
            self.update_actions()

        self.perform(lambda: BackupArchive.open_for(self.window.store, self.account, path), selected)

    def create_backup(self):
        if not can_backup(self.account) or not self.current():
            return
        suggested = "NiroDesk-" + datetime.now().strftime("%Y-%m-%d-%H%M") + BACKUP_SUFFIX
        path, _ = QFileDialog.getSaveFileName(self, self.text("make"), suggested, f"Niro Desk (*{BACKUP_SUFFIX})")
        if not path or not self.current():
            return
        destination = self.window._extension(Path(path), BACKUP_SUFFIX)
        if not self.window._destination_allowed(destination):
            return
        supplied = self.include.isChecked()
        snapshot = self.view.snapshot if self.view else None
        settings = capture_settings(self.window.settings)
        self.perform(lambda: make_backup(self.window.store, self.account, destination, snapshot,
                                         include_workbook=supplied, settings=settings),
                     lambda _: self.message(self.text("create_done")))

    def copy_workbook(self):
        if not self.archive or not can_backup(self.account):
            return
        suggested = Path(self.archive.workbook_name or "workbook.xlsx").stem + "-recovered.xlsx"
        path, _ = QFileDialog.getSaveFileName(self, self.text("copy_book"), suggested, "Excel (*.xlsx)")
        if path:
            destination = self.window._extension(Path(path), ".xlsx")
            if self.window._destination_allowed(destination):
                archive = self.archive
                snapshot = self.view.snapshot if self.view else None
                self.perform(lambda: archive.export_workbook(self.window.store, self.account, destination, snapshot),
                             lambda _: self.problem("recovery_saved"))

    def restore_employee(self):
        if not self.archive or not self.current() or not can_restore_records(self.account):
            return
        if not self.scope or self.archive.scope != self.scope:
            self.message(self.text("recovery_scope_mismatch"))
            return
        people = roster(self.view)
        options = [f"{index}. {self.staff_label(person)}" for index, person in enumerate(people, 1)]
        if not options:
            self.problem("unmatched_staff")
            return
        title = self.text("restore_employee")
        choice, accepted = QInputDialog.getItem(self, title, self.text("pick_employee"), options, 0, False)
        if not accepted:
            return
        person = people[options.index(choice)]
        if not confirm(self, title, self.text("employee_body", name=choice)) or not self.current():
            return
        archive = self.archive

        def complete(count):
            if count:
                self.window.schedule_reminders()
            self.message(self.text("restored", count=self.num(count)) if count else self.text("none_restored"))

        self.perform(lambda: restore_employee(self.window.store, self.account, archive, self.scope, people, person), complete)

    def restore_family(self):
        if not self.archive or not can_restore_records(self.account):
            return
        self.perform(self.archive.families, self.select_family)

    def select_family(self, families):
        if not families:
            self.message(self.text("no_families"))
            return
        title = self.text("restore_family")
        cases = sorted(families, key=lambda case: (normalize(case.fields["full_name"]), case.key))
        options = [" · ".join((case.fields["full_name"], case.fields.get("national_id") or case.key[:8]))
                   for case in cases]
        choice, accepted = QInputDialog.getItem(self, title, self.text("pick_family"), options, 0, False)
        if accepted and confirm(self, title, self.text("family_body", name=choice)):
            case = cases[options.index(choice)]
            archive = self.archive

            def recovered(_):
                if self.window.family_page:
                    self.window.family_page.reload(case.key)
                self.window.refresh_workdesk()
                self.message(self.text("family_restored"))

            self.perform(lambda: restore_family(self.window.store, self.account, archive, case.key), recovered)

    def restore_all(self):
        if not self.archive or not can_restore_profile(self.account):
            return
        if self.window.write_busy or self.window.export_busy:
            self.problem("busy_close")
            return
        if not confirm(self, self.text("restore_all"), self.text("all_body")):
            return
        archive = self.archive

        def staged(_):
            self.update_actions()
            QMessageBox.information(self, self.text("title"), self.text("staged"))
            self.accept()
            self.window.close()

        self.perform(lambda: stage_profile_restore(self.window.store, self.account, archive), staged)
