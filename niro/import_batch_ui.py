"""Review workbook mappings and changes before an atomic import."""

from collections import Counter, deque
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QItemSelectionModel, QModelIndex, Qt
from PySide6.QtWidgets import QCheckBox, QFileDialog, QTableView

from .audit import details
from .import_batch import ImportBatches, allowed_mapping, plan_import, suggest_mapping
from .office_ui import OfficeDialog, RowsTable, actions, confirm, form_field, popup
from .widgets import ComboBox, button, escaped_tooltip, fill_options, label
from .workbook import WorkbookError, read_import_workbook, read_workbook


_COPY = {
    "title": ("ورود مرحله‌ای اکسل", "Review Excel import"),
    "hint": ("فایل ورودی را انتخاب کنید، نگاشت ستون‌ها را بررسی کنید و فقط ردیف‌های تأییدشده را اعمال کنید.",
             "Choose an incoming file, review column mappings, and apply the rows you approve."),
    "file": ("انتخاب فایل ورودی", "Choose incoming file"),
    "sheet": ("برگهٔ ورودی", "Incoming sheet"),
    "map": ("نگاشت ستون‌ها", "Map columns"),
    "skip": ("وارد نشود", "Leave unmapped"),
    "column_hint": ("برای تطبیق کارکنان دست‌کم یک ستون کد پرسنلی یا کد ملی را نگاشت کنید.",
                    "Map at least one personnel or national ID column to match staff."),
    "mapped": ("ستون‌های نگاشت‌شده: {count}", "Mapped columns: {count}"),
    "empty": ("ستون یا ردیفی برای ورود پیدا نشد.", "No columns or rows were found to import."),
    "bad_mapping": ("یک ستون شناسه را نگاشت کنید. هر ستون ورودی فقط یک بار قابل انتخاب است.",
                    "Map an identity column. Use each incoming column at most once."),
    "same": ("برای ورود، فایلی جدا از بانک متصل انتخاب کنید.", "Choose a separate incoming file."),
    "preview": ("پیش‌نمایش تغییرات", "Preview changes"),
    "on": ("انتخاب ردیف‌های قابل ورود", "Select eligible rows"),
    "off": ("پاک کردن انتخاب", "Clear selection"),
    "apply": ("اعمال ردیف‌های انتخاب‌شده", "Apply selected rows"),
    "undo": ("برگرداندن آخرین ورود", "Undo last import"),
    "apply_confirm": ("تغییرات {count} ردیف انتخاب‌شده در فایل «{name}» نوشته شود؟",
                      "Write the reviewed changes for {count} selected rows to {name}?"),
    "undo_confirm": ("فایل «{name}» به حالت بلافاصله پیش از آخرین ورود برگردد؟ از وضعیت فعلی هم نسخهٔ پشتیبان گرفته می‌شود.",
                     "Restore {name} to the state immediately before the last import? The current file is backed up."),
    "saved": ("ورود در بانک اکسل ذخیره شد.", "The import was saved to the Excel workbook."),
    "undone": ("آخرین ورود برگردانده شد.", "The last import was undone."),
    "pick": ("اعمال", "Apply"),
    "incoming": ("ردیف ورودی", "Incoming row"),
    "target": ("ردیف بانک", "Workbook row"),
    "identity": ("شناسه", "ID"),
    "before": ("مقدار فعلی", "Current value"),
    "after": ("مقدار ورودی", "Incoming value"),
    "decision": ("وضعیت", "Status"),
    "change": ("قابل اعمال", "Eligible change"),
    "add": ("نفر جدید", "New person"),
    "edit": ("تغییر اطلاعات", "Changed details"),
    "conflict": ("تعارض", "Conflict"),
    "unchanged": ("بدون تغییر قابل اعمال", "No eligible change"),
    "missing_id": ("شناسه معتبر وارد نشده است.", "No usable identifier."),
    "duplicate_input": ("شناسه در فایل ورودی تکرار شده است.", "The incoming file repeats this identifier."),
    "ambiguous_match": ("شناسه‌ها به چند ردیف بانک می‌رسند.", "The identifiers match multiple workbook rows."),
    "local_record": ("شناسه به ردیف محلی یا پنهان مرتبط است.", "The identifier matches a local or hidden row."),
    "id_conflict": ("یک شناسهٔ دیگر یا فرمول با ردیف بانک تعارض دارد.", "Another identifier or formula conflicts with the match."),
    "duplicate_target": ("چند ردیف ورودی به همین ردیف بانک می‌رسند.", "Multiple incoming rows match this workbook row."),
    "source_formula": ("فرمول ورودی", "Incoming formula"),
    "target_formula": ("فرمول بانک", "Workbook formula"),
    "keep_identity": ("شناسهٔ ردیف موجود حفظ می‌شود.", "Existing identifier is preserved."),
    "local_value": ("ویرایش محلی حفظ می‌شود.", "Local edit is preserved."),
    "choices": ("جدید: {add}   تغییر: {edit}   تعارض: {conflict}   بدون تغییر: {unchanged}",
                "New: {add}   Changed: {edit}   Conflicts: {conflict}   Unchanged: {unchanged}"),
    "selection": ("{count} ردیف انتخاب شد.", "{count} rows selected."),
    "undo_hint": ("بازگشت تا زمانی ممکن است که فایل بانک و ویرایش‌های محلی پس از ورود تغییر نکرده باشند.",
                  "Undo is available while the workbook and local edits still match the completed import."),
}


class _ReviewModel(QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.dialog = parent
        self.rows = ()
        self.counts = Counter()
        self.selected = set()
        self.headings = tuple(parent.text(key) for key in ("pick", "incoming", "target", "identity", "decision"))

    def replace(self, rows):
        self.beginResetModel()
        self.rows = tuple(rows)
        self.counts = Counter(row.status for row in self.rows)
        self.selected.clear()
        self.endResetModel()
        self.dialog.update_selection()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headings)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headings[section]
        return None

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and index.column() == 0 and self.rows[index.row()].actionable:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        column = index.column()
        if role == Qt.ItemDataRole.CheckStateRole and column == 0 and row.actionable:
            return Qt.CheckState.Checked if row.number in self.selected else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.DisplayRole:
            data = ("", self.dialog.num(row.number), self.dialog.num(row.target) if row.target else "—",
                    " / ".join(row.identifiers), self.dialog.text(row.status))
            return data[column]
        if role == Qt.ItemDataRole.ToolTipRole and row.reason:
            return escaped_tooltip(self.dialog.text(row.reason))
        return None

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.CheckStateRole or not index.isValid() or index.column() != 0:
            return False
        row = self.rows[index.row()]
        if not row.actionable:
            return False
        if value in (Qt.CheckState.Checked, Qt.CheckState.Checked.value):
            self.selected.add(row.number)
        else:
            self.selected.discard(row.number)
        self.dataChanged.emit(index, index, [role])
        self.dialog.update_selection()
        return True

    def mark_all(self, checked):
        self.selected = {row.number for row in self.rows if checked and row.actionable}
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, 0), [Qt.ItemDataRole.CheckStateRole])
        self.dialog.update_selection()


class ImportBatchDialog(OfficeDialog):
    def __init__(self, window, *, database=False):
        super().__init__(window, "batch_edit", (1000, 760))
        self.database = database
        self.setWindowTitle(self.text("title"))
        self.batches = None if database else ImportBatches(window.store)
        self.source = None
        self.mapping = {}
        self.plan = None
        self.incoming_files = deque()
        if database:
            self.open_bank_button = button(self.t("bank_open"))
            self.open_bank_button.clicked.connect(self.open_bank)
            self.create_bank_button = button(self.t("bank_create"))
            self.create_bank_button.clicked.connect(self.create_bank)
            self.migrate_button = button(self.t("bank_migrate"))
            self.migrate_button.clicked.connect(self.migrate_bank)
            self.excel_button = button(self.t("bank_direct_excel"))
            self.excel_button.clicked.connect(self.open_excel)
            actions(self.content, self.open_bank_button, self.create_bank_button, self.migrate_button, self.excel_button)
        self.content.addWidget(label(self.text("hint"), "muted", True))
        self.file_button = button(self.text("file"))
        self.file_button.clicked.connect(self.choose_source)
        self.file_label = label("")
        self.next_file_button = button(self.t("bank_next_file"))
        self.next_file_button.setVisible(database)
        self.next_file_button.clicked.connect(self.next_file)
        actions(self.content, self.file_button, self.next_file_button, self.file_label)
        self.sheets = ComboBox()
        self.sheets.setEnabled(False)
        self.sheets.activated.connect(self.select_sheet)
        form_field(self.content, self.text("sheet"), self.sheets)
        self.mapping_button = button(self.text("map"))
        self.mapping_button.clicked.connect(self.map_columns)
        self.preview_button = button(self.text("preview"), "primary")
        self.preview_button.clicked.connect(self.preview)
        self.mapped_label = label("")
        actions(self.content, self.mapping_button, self.preview_button, self.mapped_label)
        self.allow_unidentified = QCheckBox(self.t("bank_allow_unidentified"))
        self.allow_unidentified.setVisible(database)
        self.allow_unidentified.setToolTip(self.t("bank_unidentified_hint"))
        self.allow_unidentified.toggled.connect(self.clear_preview)
        self.content.addWidget(self.allow_unidentified)

        self.summary = label("", "chip", True)
        self.content.addWidget(self.summary)
        self.review_table = QTableView()
        self.review_model = _ReviewModel(self)
        self.review_table.setModel(self.review_model)
        self.review_table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.review_table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.review_table.verticalHeader().hide()
        self.review_table.horizontalHeader().setStretchLastSection(True)
        self.review_table.setAlternatingRowColors(True)
        self.content.addWidget(self.review_table, 3)
        self.row_message = label("", "muted", True)
        self.content.addWidget(self.row_message)
        self.detail_table = RowsTable((self.t("value_name"), self.text("before"), self.text("after"), self.text("decision")))
        self.content.addWidget(self.detail_table, 2)
        self.review_table.selectionModel().selectionChanged.connect(self.show_row)

        self.select_all_button = button(self.text("on"))
        self.select_all_button.clicked.connect(lambda: self.review_model.mark_all(True))
        self.clear_button = button(self.text("off"))
        self.clear_button.clicked.connect(lambda: self.review_model.mark_all(False))
        self.commit_button = button(self.text("apply"), "primary")
        self.commit_button.clicked.connect(self.commit)
        self.undo_button = button(self.text("undo"))
        self.undo_button.setToolTip(self.text("undo_hint"))
        self.undo_button.clicked.connect(self.undo)
        actions(self.content, self.select_all_button, self.clear_button, self.commit_button, self.undo_button)
        self.update_source()
        self.update_undo()

    def text(self, key, **values):
        if self.database and key in ("title", "hint", "apply_confirm", "undo_confirm", "saved", "undo_hint", "target"):
            return self.t("bank_import_" + key, **values)
        return _COPY[key][self.language == "en"].format(**values)

    def can_import(self):
        account = self.window.account
        return (self.database or self.view is not None and not self.view.snapshot.bank_scope
                ) and account.controls_source and account.writes_workbook

    def update_source(self):
        enabled = self.source is not None and self.can_import()
        self.sheets.setEnabled(enabled)
        self.mapping_button.setEnabled(enabled)
        self.preview_button.setEnabled(enabled and bool(self.mapping))
        self.file_button.setEnabled(self.can_import())
        self.next_file_button.setEnabled(bool(self.database and self.incoming_files and self.can_import()))
        if self.database:
            exists = self.window.bank.exists()
            self.open_bank_button.setEnabled(exists and self.window.account.controls_source)
            self.create_bank_button.setEnabled(not exists and self.can_import())
            self.migrate_button.setEnabled(not exists and self.can_import() and self.view is not None
                                           and not self.view.snapshot.bank_scope)
        self.mapped_label.setText(self.text("mapped", count=self.num(sum(bool(value) for value in self.mapping.values())))
                                  if enabled else "")
        self.clear_preview()

    def update_selection(self):
        count = len(self.review_model.selected)
        self.commit_button.setEnabled(bool(count and self.can_import()))
        self.clear_button.setEnabled(bool(count))
        self.select_all_button.setEnabled(bool(self.review_model.counts["add"] + self.review_model.counts["edit"]))
        self.selection_caption()

    def selection_caption(self):
        if self.plan is not None:
            counts = self.review_model.counts
            summary = self.text("choices", **{key: self.num(counts[key]) for key in ("add", "edit", "conflict", "unchanged")})
            self.summary.setText(summary + "  •  " + self.text("selection", count=self.num(len(self.review_model.selected))))
        else:
            self.summary.clear()

    def update_undo(self):
        available = self.can_import() and self.window.account.deletes
        if available:
            available = self.window.bank.can_undo() if self.database else self.batches.available(self.view.snapshot)
        self.undo_button.setEnabled(bool(available))

    def clear_preview(self):
        self.plan = None
        self.review_model.replace(())
        self.detail_table.replace(())
        self.row_message.clear()

    def choose_source(self):
        if self.database:
            items, _ = QFileDialog.getOpenFileNames(self, self.text("file"), "", "Excel (*.xlsx *.xlsm *.xls)")
            if items:
                self.incoming_files = deque(map(Path, items))
                self.next_file()
            return
        path, _ = QFileDialog.getOpenFileName(self, self.text("file"), "", "Excel (*.xlsx)")
        if path:
            self.load_source(Path(path))

    def next_file(self):
        if self.incoming_files and not self.busy:
            self.load_source(self.incoming_files.popleft())

    def open_bank(self):
        if self.database and self.window.account.controls_source and not self.busy:
            self.accept()
            self.window.load_bank()

    def open_excel(self):
        if self.database and self.window.account.controls_source and not self.busy:
            self.accept()
            self.window.choose_excel_file()

    def create_bank(self):
        if self.database and self.can_import() and not self.busy and not self.window.bank.exists():
            actor = self.actor
            self.write(lambda: self.window.bank.create_empty(actor), "bank_created", self.t("bank_created"))

    def migrate_bank(self):
        if not (self.database and self.can_import() and self.current() and self.view is not None
                and not self.view.snapshot.bank_scope and not self.window.bank.exists() and not self.busy):
            return
        if confirm(self, self.t("bank_migrate"), self.t("bank_migrate_confirm")):
            from .office import roster
            from .workbook import companion_snapshots, stamp

            view, actor = self.window.source_view, self.actor

            def migrate():
                if stamp(view.snapshot.path) != view.snapshot.stamp:
                    raise WorkbookError("source_changed")
                return self.window.bank.migrate(view, roster(view), companion_snapshots(view.snapshot), actor)

            self.write(migrate, "bank_migrated", self.t("bank_migrated"))

    def load_source(self, path, sheet=None):
        if self.busy or not self.can_import() or not self.current():
            return
        if not self.database and Path(path).resolve() == self.view.snapshot.path.resolve():
            self.message(self.text("same"))
            return
        self.source = None
        self.mapping = {}
        self.file_label.setText(Path(path).name)
        self.update_source()

        def loaded(source):
            self.source = source
            self.file_label.setText(source.path.name)
            fill_options(self.sheets, (((item.key, item.label), item.label) for item in source.sheets),
                         (source.sheet.key, source.sheet.label))
            self.mapping = (self.window.bank.mapping(source) if self.database
                            else suggest_mapping(self.view.snapshot.columns, source.columns))
            self.update_source()
            if not source.columns or not source.rows:
                self.message(self.text("empty"))
        read = read_import_workbook if self.database else read_workbook
        self.run(lambda: read(Path(path), preferred=sheet), loaded)

    def select_sheet(self):
        if self.source and self.sheets.currentData() != (self.source.sheet.key, self.source.sheet.label):
            self.load_source(self.source.path, self.sheets.currentData())

    def map_columns(self):
        if not self.source or not self.can_import() or not self.current():
            return
        if self.database:
            self.map_bank_columns()
            return
        dialog, layout = popup(self, self.text("map"), 720, 620)
        layout.addWidget(label(self.text("column_hint"), "muted", True))
        table = RowsTable((self.text("target"), self.text("incoming")))
        table.horizontalHeader().setDefaultSectionSize(225)
        destination = self.view.snapshot.columns
        table.replace((col.title(self.language), "") for col in destination)
        selectors = {}
        for row, col in enumerate(destination):
            combo = ComboBox()
            options = [("", self.text("skip")), *((item.key, f"{item.title(self.language)} [{item.index}]")
                        for item in self.source.columns if allowed_mapping(col, item))]
            fill_options(combo, options, self.mapping.get(col.key))
            table.setIndexWidget(table.model().index(row, 1), combo)
            selectors[col.key] = combo
        layout.addWidget(table, 1)
        notice = label("", "warning", True)
        layout.addWidget(notice)
        keep = button(self.t("save"), "primary")
        cancel = button(self.t("cancel"))
        actions(layout, keep, cancel)
        cancel.clicked.connect(dialog.reject)

        def adopt():
            chosen = {key: combo.currentData() for key, combo in selectors.items() if combo.currentData()}
            if len(set(chosen.values())) != len(chosen) or not any(c.identity and c.key in chosen for c in destination):
                notice.setText(self.text("bad_mapping"))
                return
            self.mapping = chosen
            dialog.accept()
        keep.clicked.connect(adopt)
        if dialog.exec():
            self.update_source()

    def map_bank_columns(self):
        from .bank import NEW_COLUMN

        dialog, layout = popup(self, self.text("map"), 760, 630)
        layout.addWidget(label(self.t("bank_mapping_help"), "muted", True))
        table = RowsTable((self.t("value_name"), self.t("bank_mapping_target")))
        table.horizontalHeader().setDefaultSectionSize(225)
        source = self.source.columns
        table.replace((col.title(self.language), "") for col in source)
        destination = self.window.bank.header()[1]
        fields = {}
        for row, col in enumerate(source):
            combo = ComboBox()
            options = [("", self.text("skip")), (NEW_COLUMN, self.t("bank_new_column"))]
            options.extend((item.key, item.title(self.language)) for item in destination if allowed_mapping(item, col))
            fill_options(combo, options, self.mapping.get(col.key))
            table.setIndexWidget(table.model().index(row, 1), combo)
            fields[col.key] = combo
        layout.addWidget(table, 1)
        notice = label("", "warning", True)
        layout.addWidget(notice)
        save = button(self.t("save"), "primary")
        cancel = button(self.t("cancel"))
        actions(layout, save, cancel)
        cancel.clicked.connect(dialog.reject)

        def finish():
            mapped = {name: combo.currentData() for name, combo in fields.items()}
            targets = [key for key in mapped.values() if key and key != NEW_COLUMN]
            if len(set(targets)) != len(targets):
                notice.setText(self.t("bank_mapping_invalid"))
                return
            self.mapping = mapped
            dialog.accept()

        save.clicked.connect(finish)
        if dialog.exec():
            self.update_source()

    def preview(self):
        if not self.source or not self.can_import() or not self.current() or self.busy:
            return
        self.clear_preview()
        source, mapping = self.source, self.mapping.copy()
        if self.database:
            allow = self.allow_unidentified.isChecked()
            self.run(lambda: self.window.bank.plan(source, mapping, allow_unidentified=allow), self.present)
            return
        view = self.window.source_view or self.view
        if not any(col.identity and col.key in mapping for col in view.snapshot.columns):
            self.message(self.text("bad_mapping"))
            return
        self.run(lambda: plan_import(view, source, mapping), self.present)

    def present(self, plan):
        if not self.current():
            return
        self.plan = plan
        self.review_model.replace(plan.rows)
        if plan.rows:
            flags = QItemSelectionModel.SelectionFlag
            self.review_table.selectionModel().setCurrentIndex(
                self.review_model.index(0, 0), flags.ClearAndSelect | flags.Rows)
        else:
            self.message(self.text("empty"))

    def show_row(self):
        selection = self.review_table.selectionModel().selectedRows()
        if not selection:
            self.detail_table.replace(())
            self.row_message.clear()
            return
        row = self.review_model.rows[selection[0].row()]
        columns = self.plan.columns if self.database else self.view.snapshot.columns
        titles = {col.key: col.title(self.language) for col in columns}
        self.row_message.setText(self.text(row.reason) if row.reason else "")
        self.detail_table.replace((titles[cell.key], cell.before, cell.after, self.text(cell.reason or "change"))
                                  for cell in row.changes)

    def write(self, work, event, caption, changes=()):
        self.busy = True
        self.setEnabled(False)

        def saved(view):
            self.window._apply(view)
            self.view = self.window.view
            self.busy = False
            self.setEnabled(True)
            self.update_source()
            self.update_undo()
            self.message(caption)

        def failed(message):
            self.busy = False
            self.setEnabled(True)
            self.message(message)

        if not self.database:
            log = details(changes, location="scope_excel")
            work = self.window.with_audit(work, event, self.view, log)
        self.window._run_write(work, saved, failed, expected=self.view)

    def commit(self):
        selection = self.review_model.selected.copy()
        if not self.plan or not selection or self.busy or not self.can_import() or not self.current():
            return
        name = self.t("bank_database") if self.database else self.view.snapshot.path.name
        if not confirm(self, self.text("title"), self.text("apply_confirm", count=self.num(len(selection)), name=name)):
            return
        plan = self.plan
        if self.database:
            actor = self.actor
            self.write(lambda: self.window.bank.apply(plan, selection, actor), "bank_import_saved", self.text("saved"))
            return
        titles = {col.key: col.label for col in self.view.snapshot.columns}
        changes = [((" / ".join(row.identifiers)), titles[cell.key], cell.before, cell.after)
                   for row in plan.rows if row.number in selection for cell in row.changes if cell.allowed]
        self.write(lambda: self.window.store.view(self.batches.apply(plan, selection)),
                   "import_batch_saved", self.text("saved"), changes)

    def undo(self):
        if self.busy or not self.can_import() or not self.window.account.deletes or not self.current():
            return
        if self.database:
            if self.window.bank.can_undo() and confirm(self, self.text("undo"), self.text("undo_confirm")):
                revision, actor = self.window.bank.header()[0], self.actor
                self.write(lambda: self.window.bank.undo(revision, actor), "bank_import_undone", self.text("undone"))
            return
        if not self.batches.available(self.view.snapshot):
            return
        snapshot = self.view.snapshot
        if confirm(self, self.text("undo"), self.text("undo_confirm", name=snapshot.path.name)):
            self.write(lambda: self.window.store.view(self.batches.undo(snapshot)),
                       "import_batch_undone", self.text("undone"))
