"""Review a live count, then explicitly prepare a separate, editable report draft."""

from PySide6.QtCore import QDate, QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QFrame, QHeaderView, QLineEdit, QStyledItemDelegate, QVBoxLayout

from .assistant import Assistant, DIMENSIONS
from .office_ui import OfficeDialog, RowsTable
from .widgets import button, card, label, row_layout
from .workbook import group_key


class _Shares(QStyledItemDelegate):
    """Leave percentage text in the model for screen readers."""
    def __init__(self, table, palette):
        super().__init__(table)
        self.palette = palette
        self.fractions = ()

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        width = option.rect.width() - 92
        if width < 40 or not 0 <= index.row() < len(self.fractions):
            return
        rtl = option.direction == Qt.LayoutDirection.RightToLeft
        x = option.rect.left() + (14 if rtl else 78)
        track = QRectF(x, option.rect.center().y() - 3, width, 7)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.palette.line))
        painter.drawRoundedRect(track, 3, 3)
        filled = width * self.fractions[index.row()]
        if rtl:
            track.setLeft(track.right() - filled)
        else:
            track.setWidth(filled)
        painter.setBrush(QColor(self.palette.accent))
        painter.drawRoundedRect(track, 3, 3)
        painter.restore()


class AssistantDialog(OfficeDialog):
    def __init__(self, window):
        super().__init__(window, "query", (845, min(704, window.screen().availableGeometry().height() - 64)))
        self.service = Assistant(window.store, self.account, self.view, window.private_fields(self.view), self.language)
        self.columns = {c.key: c.title(self.language) for c in self.view.snapshot.columns}
        self.answer = None
        self.transfer = ""
        self.day = None
        self.fa = self.language == "fa"
        self.word = lambda fa, en: fa if self.fa else en
        self.content.setSpacing(13)
        ribbon = QFrame()
        ribbon.setObjectName("offlineHeader")
        ribbon.setStyleSheet("""
            QFrame#offlineHeader {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #142844, stop:0.64 #302e68, stop:1 #49398c);
                border-radius:17px;
            }""")
        top = row_layout(16)
        top.setContentsMargins(23, 16, 23, 16)
        ribbon.setLayout(top)
        title = QVBoxLayout()
        title.setSpacing(4)
        tag = label("N I R O    /    O F F L I N E", "heroTag")
        tag.setStyleSheet("color:#87ece0")
        title.addWidget(tag)
        title.addWidget(label(self.word("از بانک پرسنل بپرسید", "Ask about your workforce"), "heroTitle"))
        top.addLayout(title)
        top.addStretch()
        note = label(self.word("پرسش‌ها ذخیره نمی‌شوند. فقط نوع درخواست در تاریخچه ثبت می‌شود.",
                               "Questions stay local. The log records the action, never your question."), "heroMeta", True)
        note.setStyleSheet("color:#e4e6ff")
        note.setMaximumWidth(310)
        top.addWidget(note)
        self.content.addWidget(ribbon)
        line = row_layout()
        self.question = QLineEdit()
        self.question.setMinimumHeight(44)
        self.question.setClearButtonEnabled(True)
        self.question.setMaxLength(241)
        self.question.setPlaceholderText(self.word("چند نفر در واحد مالی هستند؟", "How many employees in department Finance?"))
        self.question.setAccessibleName(self.t("query"))
        self.question.textChanged.connect(self.clear)
        self.question.returnPressed.connect(self.ask)
        line.addWidget(self.question, 1)
        self.submit = button(self.word("بررسی پرسش", "Ask"), "primary")
        self.submit.setMinimumHeight(44)
        self.submit.clicked.connect(self.ask)
        line.addWidget(self.submit)
        self.content.addLayout(line)
        suggestions = row_layout(7)
        for example in self.examples():
            action = button(example)
            action.clicked.connect(lambda _, text=example: self.try_example(text))
            suggestions.addWidget(action)
        suggestions.addStretch()
        self.content.addLayout(suggestions)

        panel, body = card()
        summary = row_layout()
        self.total = label("", "metricValue")
        self.detail = label("", "sectionTitle", True)
        summary.addWidget(self.total)
        summary.addWidget(self.detail, 1)
        body.addLayout(summary)
        self.explanation = label("", "muted", True)
        body.addWidget(self.explanation)
        self.table = RowsTable((self.word("گروه", "Group"), self.word("تعداد", "Count"), self.word("سهم", "Share")))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.bars = _Shares(self.table, window.colors)
        self.table.setItemDelegateForColumn(2, self.bars)
        self.table.setAccessibleName(self.word("توزیع نفرات", "Headcount breakdown"))
        body.addWidget(self.table, 1)
        self.content.addWidget(panel, 1)

        line = row_layout()
        self.advanced = button(self.word("فیلترهای پیشرفته", "Advanced filters"))
        self.advanced.clicked.connect(lambda: self.route("advanced"))
        line.addWidget(self.advanced)
        line.addStretch()
        self.prepare = button(self.word("پیش‌نویس فهرست در گزارش‌ساز", "Draft roster in Reports"), "primary")
        self.prepare.clicked.connect(lambda: self.route("reports"))
        line.addWidget(self.prepare)
        line.addWidget(self.close_button)
        self.content.addLayout(line)
        for control in self.findChildren(type(self.submit)):
            control.setAutoDefault(False)
        self.clear()
        self.question.setFocus()

    def examples(self):
        yield self.word("چند نفر داریم؟", "How many employees?")
        dimensions = {word for kind, terms in DIMENSIONS.items() if kind != "contract" for word in terms}
        group = next((c for c in self.view.snapshot.columns if group_key(c.label) in dimensions), None)
        if group:
            title = group.title(self.language)
            yield self.word("تعداد به تفکیک ", "Count by ") + title
        if any(group_key(c.label) in DIMENSIONS["contract"] for c in self.view.snapshot.columns):
            yield self.word("گزارش قراردادها تا ۳۰ روز", "Report contracts next 30 days")
        elif group:
            yield self.word("گزارش ", "Report ") + title + self.word(" خالی", " missing")
        else:
            yield self.word("گزارش کارکنان", "Report staff")

    def try_example(self, text):
        self.question.setText(text)
        self.ask()

    def clear(self):
        self.answer = None
        self.message("")
        self.total.clear()
        self.table.hide()
        self.table.replace(())
        self.detail.setText(self.word("آمار و پیش‌نویس گزارش", "Counts and report drafts"))
        self.explanation.setText(self.word(
            "برای دیدن تعداد، یکی از نمونه‌ها را انتخاب کنید. می‌توانید تا سه شرط را با «و» ترکیب کنید، مثلاً «تعداد در واحد مالی و عضویت رسمی». برای جست‌وجو در ستون‌های دیگر از فیلترهای پیشرفته استفاده کنید.",
            "Try a sample or combine up to three conditions with “and”, such as “Count in department Finance and status Active”. Use Advanced filters for other columns."))
        self.prepare.setEnabled(False)

    def ask(self):
        if self.busy or not self.current():
            return
        self.clear()
        question, self.day = self.question.text(), QDate.currentDate()
        self.run(lambda: self.service.ask(question, self.day), self.present)

    def present(self, answer):
        if not self.current():
            return
        self.answer = answer
        self.total.setText(self.num(answer.count))
        title = self.word("نفر", "people") if answer.count != 1 else self.word("نفر", "person")
        if answer.group:
            title += self.word(" به تفکیک ", " by ") + self.columns[answer.group]
        if answer.intent == "report":
            title += self.word("  ·  آمادهٔ انتقال به گزارش‌ساز", "  ·  Ready to draft")
        self.detail.setText(title)
        descriptions = []
        for rule in answer.rules:
            value = rule.value
            if rule.operator == "calendar_between":
                value = self.day_label(rule.value) + " – " + self.day_label(rule.upper)
            elif rule.operator in ("blank", "not_blank"):
                value = self.t(rule.operator)
            descriptions.append(self.columns[rule.key] + "  ·  " + value)
        self.explanation.setText("   /   ".join(descriptions) or self.word("همهٔ ردیف‌های بانک فعال", "All rows in this bank"))
        self.bars.fractions = tuple(count / answer.count for _, count in answer.groups)
        self.table.replace((name or self.word("ثبت نشده", "Unspecified"), self.num(count),
                            self.num(round(100 * count / answer.count)) + self.word("٪", "%"))
                           for name, count in answer.groups)
        self.table.setVisible(bool(answer.groups))
        self.prepare.setEnabled(bool(answer.count))

    def route(self, target):
        if not self.current() or self.busy:
            return
        if target == "reports" and (not self.answer or not self.answer.count or self.day != QDate.currentDate()):
            self.problem("source_changed")
            return
        try:
            self.service.require_session()
        except OSError:
            self.problem("access_denied")
            return
        self.transfer = target
        self.accept()
