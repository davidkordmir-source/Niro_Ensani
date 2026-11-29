"""Offline sign-in, role settings, and activity history."""

from datetime import datetime
import sqlite3

from PySide6.QtCore import QItemSelectionModel, QTimer, Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QGridLayout, QLineEdit, QPlainTextEdit, QSplitter, QVBoxLayout, QWidget

from .access import Account, SENSITIVE
from .locale import PERSIAN_DIGITS, STRINGS, translate
from .office_ui import OfficeDialog, RowsTable, actions, confirm, form_field, popup
from .widgets import ColumnsDialog, ComboBox, button, card, fill_options, label
from .workbook import TRANSLATED_LABELS, normalize


_GRANTS = ("allow_edit", "read_private", "allow_export", "allow_workbook", "allow_deletion")


def _password(layout, title):
    editor = QLineEdit()
    editor.setEchoMode(QLineEdit.EchoMode.Password)
    return form_field(layout, title, editor)


def sign_in(access, language):
    if not access.accounts():
        return Account()
    t = lambda key: translate(language, key)
    dialog, layout = popup(None, t("signin"), 455, 290)
    direction = Qt.LayoutDirection.RightToLeft if language == "fa" else Qt.LayoutDirection.LeftToRight
    dialog.setLayoutDirection(direction)
    layout.addWidget(label(t("signin"), "pageTitle", True))
    user = form_field(layout, t("login_name"), QLineEdit())
    password = _password(layout, t("password"))
    notice = label("", "warning", True)
    layout.addWidget(notice)
    go, cancel = button(t("signin"), "primary"), button(t("cancel"))
    go.setDefault(True)
    actions(layout, go, cancel)
    account = None

    def accept():
        nonlocal account
        try:
            account = access.authenticate(user.text(), password.text())
        except (OSError, sqlite3.Error):
            notice.setText(t("permission_error"))
            return
        finally:
            password.clear()
        if account:
            dialog.accept()
        else:
            notice.setText(t("login_failed"))
            password.setFocus()

    go.clicked.connect(accept)
    password.returnPressed.connect(accept)
    cancel.clicked.connect(dialog.reject)
    dialog.exec()
    return account


class AccountsDialog(OfficeDialog):
    def __init__(self, window):
        super().__init__(window, "access", (920, 580))
        self.intro = label("", "muted", True)
        self.content.addWidget(self.intro)
        self.table = RowsTable(map(self.t, ("login_name", "role", "account_supervisor", "status", "account_limits")))
        self.content.addWidget(self.table, 1)
        new = button(self.t("account_register"), "primary")
        self.change = button(self.t("edit"))
        self.remove_button = button(self.t("delete"), "danger")
        actions(self.content, new, self.change, self.remove_button)
        if self.account.controls_source:
            private = button(self.t("private_fields"))
            private.setEnabled(bool(self.view and self.view.snapshot.columns))
            private.clicked.connect(self.fields)
            actions(self.content, private)
        new.clicked.connect(lambda: self.edit(None))
        self.change.clicked.connect(self.edit_selected)
        self.table.doubleClicked.connect(self.edit_selected)
        self.remove_button.clicked.connect(self.remove)
        self.table.selectionModel().selectionChanged.connect(self.selection)
        self.accounts = ()
        self.refresh()

    def refresh(self):
        self.accounts = self.window.access.managed_accounts(self.account)
        intro = "access_intro" if not self.account.key else "access_admin_intro" if self.account.manages else "access_manager_intro"
        self.intro.setText(self.t(intro))
        names = {account.key: account.name for account in self.accounts}
        self.table.replace(
            (account.name, self.t("role_primary" if account.primary else "role_" + account.role),
             names.get(account.supervisor, "—"), self.t("account_active" if account.enabled else "account_disabled"),
             " · ".join(self.t(key) for key, grant in zip(_GRANTS, account.grants) if grant) or "—")
            for account in self.accounts
        )
        self.selection()

    def selection(self):
        selected = self.table.chosen(self.accounts)
        manageable = bool(selected and self.account.can_manage(selected))
        self.change.setEnabled(manageable)
        self.remove_button.setEnabled(manageable)

    def edit_selected(self):
        selected = self.table.chosen(self.accounts)
        if selected:
            self.edit(selected)

    def edit(self, account):
        if not self.account.manages_accounts or account and not self.account.can_manage(account):
            return
        first = not self.account.key
        title = self.t("account_edit" if account else "account_register")
        box, layout = popup(self, title, 660, 470)
        layout.addWidget(label(title, "sectionTitle"))
        username = form_field(layout, self.t("login_name"), QLineEdit(account.name if account else ""))
        username.setReadOnly(bool(account))
        password = _password(layout, self.t("password_new" if account else "password"))
        repeat = _password(layout, self.t("password_repeat"))
        if account:
            password.setPlaceholderText(self.t("password_keep"))
        roles = ComboBox()
        fill_options(roles, ((key, self.t("role_" + key)) for key in self.account.assignable_roles),
                     account.role if account else "admin" if first else "reader")
        roles.setEnabled(not first)
        form_field(layout, self.t("role"), roles)

        supervisor = ComboBox()
        choices = (("", self.t("account_no_supervisor")),) + tuple(
            (item.key, item.name) for item in self.accounts if item.role == "manager")
        fill_options(supervisor, choices, account.supervisor if account else self.account.key if not self.account.manages else "")
        form_field(layout, self.t("account_supervisor"), supervisor)
        enabled = QCheckBox(self.t("account_enabled"))
        enabled.setChecked(not account or bool(account.enabled))
        enabled.setEnabled(not first)
        layout.addWidget(enabled)

        limits, content = card()
        content.addWidget(label(self.t("account_limits"), "sectionTitle"))
        grid = QGridLayout()
        fields = [QCheckBox(self.t(key)) for key in _GRANTS]
        grants = self.account.grants
        values = (account.editing, account.sensitive, account.export, account.workbook_write, account.deletion) if account else (first,) * len(fields)
        for index, (control, value) in enumerate(zip(fields, values)):
            control.setChecked(bool(value and grants[index]))
            grid.addWidget(control, index // 2, index % 2)
        content.addLayout(grid)
        layout.addWidget(limits)
        edit, private, export, workbook, deletion = fields

        def permissions():
            role = roles.currentData()
            supervisor.setEnabled(not first and self.account.manages and role in ("editor", "reader"))
            edit.setEnabled(not first and role != "reader" and grants[0])
            private.setEnabled(not first and grants[1])
            export.setEnabled(not first and grants[2])
            workbook.setEnabled(edit.isEnabled() and edit.isChecked() and grants[3])
            deletion.setEnabled(edit.isEnabled() and edit.isChecked() and grants[4] and private.isChecked())

        roles.currentIndexChanged.connect(permissions)
        edit.toggled.connect(permissions)
        private.toggled.connect(permissions)
        permissions()
        notice = label("", "warning", True)
        layout.addWidget(notice)
        save, cancel = button(self.t("save"), "primary"), button(self.t("cancel"))
        actions(layout, save, cancel)
        cancel.clicked.connect(box.reject)

        def commit():
            if password.text() != repeat.text():
                notice.setText(self.t("password_mismatch"))
                return

            def checked(control):
                return control.isEnabled() and control.isChecked()

            boss = supervisor.currentData() if self.account.manages else self.account.key
            try:
                result = self.window.access.save(self.account, username.text(), password.text(), roles.currentData(),
                                                 checked(private), checked(export), key=account.key if account else None,
                                                 supervisor=boss, enabled=enabled.isChecked(), editing=checked(edit),
                                                 workbook_write=checked(workbook), deletion=checked(deletion))
            except Exception as error:
                notice.setText(self.window._reason(error))
                return
            if first:
                self.window.account = self.account = result
            box.accept()

        save.clicked.connect(commit)
        if box.exec() == box.DialogCode.Accepted:
            self.refresh()

    def remove(self):
        selected = self.table.chosen(self.accounts)
        if selected and self.account.can_manage(selected) and confirm(
                self, self.t("delete"), self.t("confirm_remove")):
            self.run(lambda: self.window.access.remove(self.account, selected), lambda _: self.refresh())

    def fields(self):
        if not self.account.controls_source or not self.view or not self.current():
            return
        cols = tuple(col for col in self.view.snapshot.columns if normalize(col.label) not in SENSITIVE)
        current = self.window.private_fields(self.view)
        dialog = ColumnsDialog(self, self.language, cols, current, title=self.t("private_fields"),
                               search_placeholder=self.t("search_columns"))
        if dialog.exec() == QDialog.DialogCode.Accepted and self.current():
            self.window.change_private_fields(dialog.keys())


class PasswordDialog(OfficeDialog):
    def __init__(self, window):
        super().__init__(window, "password_change", (525, 290))
        current = _password(self.content, self.t("password_current"))
        password = _password(self.content, self.t("password_new"))
        repeat = _password(self.content, self.t("password_repeat"))
        save = button(self.t("save"), "primary")
        actions(self.content, save)

        def commit():
            if password.text() != repeat.text():
                self.problem("password_mismatch")
                return
            prior, new = current.text(), password.text()
            current.clear()
            password.clear()
            repeat.clear()
            self.run(lambda: window.access.change_password(self.account, prior, new), lambda _: self.accept())

        save.clicked.connect(commit)


class AuditDialog(OfficeDialog):
    def __init__(self, window):
        super().__init__(window, "audit", (1030, 705))
        self.entries = ()
        self.page_size = 75
        self.content.addWidget(label(self.t("audit_lead"), "muted", True))
        latest = button(self.t("audit_latest"))
        self.older = button(self.t("audit_older"))
        self.older.setEnabled(False)
        actions(self.content, latest, self.older)
        latest.clicked.connect(lambda: self.load_page())
        self.older.clicked.connect(lambda: self.load_page(self.entries[-1][0]) if self.entries else None)
        self.table = RowsTable(map(self.t, ("audit_time", "login_name", "field_kind")))
        self.table.horizontalHeader().resizeSection(0, 245)
        self.table.horizontalHeader().resizeSection(1, 180)
        self.changes = RowsTable(map(self.t, ("audit_subject", "audit_field", "audit_before", "audit_after")))
        for index, width in enumerate((195, 180, 240)):
            self.changes.horizontalHeader().resizeSection(index, width)
        self.context = label(self.t("audit_pick"), "muted", True)
        panel = QWidget()
        detail = QVBoxLayout(panel)
        detail.setContentsMargins(0, 8, 0, 0)
        detail.addWidget(label(self.t("audit_changes"), "sectionTitle"))
        detail.addWidget(self.context)
        detail.addWidget(self.changes, 1)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.table)
        split.addWidget(panel)
        split.setChildrenCollapsible(False)
        split.setSizes([225, 380])
        self.content.addWidget(split, 1)
        self.table.selectionModel().selectionChanged.connect(self.select_event)
        self.changes.doubleClicked.connect(self.open_full_value)
        QTimer.singleShot(0, self, self.load_page)

    def load_page(self, before=None):
        self.run(lambda: self.window.store.audit_page(self.scope, before=before, limit=self.page_size + 1),
                 self.present)

    def present(self, entries):
        self.entries = entries[:self.page_size]
        self.older.setEnabled(len(entries) > self.page_size)
        self.table.replace((self.local_time(when), actor, self.t(action) if action in STRINGS else action)
                           for _, when, actor, action in self.entries)
        if self.entries:
            flags = QItemSelectionModel.SelectionFlag
            self.table.selectionModel().setCurrentIndex(self.table.data_model.index(0, 0), flags.ClearAndSelect | flags.Rows)
        else:
            self.select_event()

    def local_time(self, value):
        when = datetime.fromisoformat(value).astimezone()
        clock = when.strftime("%H:%M:%S")
        zone = when.strftime("%z")
        stamp = f"{clock} {zone[:3]}:{zone[3:]}"
        if self.language == "fa":
            stamp = stamp.translate(PERSIAN_DIGITS)
        return self.day_label(when.date().isoformat()) + "  ·  \u2066" + stamp + "\u2069"

    def select_event(self):
        event = self.table.chosen(self.entries)
        self.changes.replace(())
        if event:
            self.context.setText(self.t("working"))
            self.run(lambda: self.window.store.audit_detail(self.scope, event[0]), self.present_details)
        else:
            self.context.setText(self.t("audit_pick" if self.entries else "audit_empty"))

    def present_details(self, payload):
        if not isinstance(payload, dict):
            self.context.setText(" · ".join(filter(None, (self.t("audit_legacy"), str(payload or "")))))
            return
        changes = payload.get("changes", ())
        area = payload.get("location")
        note = payload.get("note")
        tags = [self.t(area)] if area in STRINGS else []
        if note:
            tags.append(self.display_value(note))
        if not changes:
            tags.append(self.t("audit_no_fields"))
        self.context.setText(" · ".join(tags))
        self.changes.replace((self.display_value(subject) if subject else "—", self.field_name(field),
                              self.display_value(before), self.display_value(after))
                             for subject, field, before, after in changes)

    def field_name(self, value):
        if value in STRINGS:
            return self.t(value)
        if self.language == "en":
            return TRANSLATED_LABELS.get(normalize(value), value)
        return value

    def display_value(self, value):
        if value is None:
            return "—"
        if isinstance(value, dict):
            return self.t(value["key"], **{key: self.display_value(val) for key, val in value.items() if key != "key"})
        if isinstance(value, bool):
            return self.t("yes_value" if value else "no_value")
        if isinstance(value, list):
            separator = "، " if self.language == "fa" else ", "
            return separator.join(map(self.display_value, value)) if value else self.t("audit_blank")
        if isinstance(value, int):
            return self.num(value)
        return self.t("audit_blank") if value == "" else str(value)

    def open_full_value(self, index):
        text = index.data()
        if not text:
            return
        box, layout = popup(self, self.t("audit_changes"), 600, 325)
        copy = QPlainTextEdit(text)
        copy.setReadOnly(True)
        layout.addWidget(copy, 1)
        close = button(self.t("close"))
        close.clicked.connect(box.accept)
        actions(layout, close)
        box.exec()
