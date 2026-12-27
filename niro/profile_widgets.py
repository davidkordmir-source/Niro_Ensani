"""Native, keyboard-accessible headers and filters for profiles and the alert hub."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QHBoxLayout, QPushButton, QSizePolicy, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QVBoxLayout, QWidget,
)

from .visuals import draw_banner
from .widgets import ElidedLabel, icon, label
from .workbook import normalize


class ProfileHeader(QWidget):
    """Keep long names and arbitrary workbook values in plain, elided labels."""

    def __init__(self, window):
        super().__init__()
        self.colors = window.colors
        line = QHBoxLayout(self)
        line.setContentsMargins(18, 12, 18, 12)
        line.setSpacing(16)
        self.photo = label()
        self.photo.setAccessibleName(window.t("photo_individual"))
        self.photo.setFixedSize(84, 94)
        self.photo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.photo.setStyleSheet(
            "QLabel { background: rgba(253, 255, 255, 225); border-radius: 14px; "
            "color: #15405a; font-size: 25px; font-weight: 700; }"
        )
        line.addWidget(self.photo)
        stack = QVBoxLayout()
        stack.setSpacing(1)
        stack.addWidget(label(window.t("dossiers"), "heroTag"))
        self.name = ElidedLabel("heroTitle")
        self.meta = ElidedLabel("heroMeta")
        stack.addWidget(self.name)
        stack.addWidget(self.meta)
        line.addLayout(stack, 3)
        line.addStretch(2)

    def paintEvent(self, event):
        painter = QPainter(self)
        draw_banner(painter, QRectF(self.rect()), self.colors, self.isRightToLeft())
        painter.end()

    def set_person(self, person, columns, fallback):
        self.photo.clear()
        if not person:
            self.name.setText(fallback)
            self.meta.setText("")
            return
        words = person.name.split()
        self.photo.setText(" ".join(part[:1] for part in words[:2]) or "—")
        self.name.setText(person.name or fallback)
        fields = {normalize(col.title("en")): value for col, value in zip(columns, person.values) if value.strip()}
        meta = [fields[key] for key in ("department", "مدیریت", "واحد", "job title", "سمت", "job category",
                                         "membership", "employment status", "organization start date") if key in fields]
        self.meta.setText("   ·   ".join(dict.fromkeys(meta[:3])) or fallback)


class AlertTile(QPushButton):
    """A native toggle, with a large localized count and readable focus state."""

    def __init__(self, title, symbol, colors):
        super().__init__()
        self.title, self.symbol = title, symbol
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setCheckable(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(118)
        self.setFixedHeight(86)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 8, 15, 10)
        layout.setSpacing(0)
        row = QHBoxLayout()
        self.value = label("—", "metricValue")
        self.glyph = label()
        row.addWidget(self.value)
        row.addStretch(1)
        row.addWidget(self.glyph)
        layout.addLayout(row)
        self.caption = ElidedLabel("smallMuted")
        self.caption.setText(title)
        layout.addWidget(self.caption)
        for part in (self.value, self.caption, self.glyph):
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.recolor(colors)
        self.setAccessibleName(title)

    def set_count(self, text):
        self.value.setText(text)
        self.setAccessibleName(f"{self.title} · {text}")

    def recolor(self, colors):
        accent = colors.mint if colors.is_dark else colors.accent
        ink = colors.warning if self.symbol == "departure" else accent
        self.glyph.setPixmap(icon(self.symbol, ink, 21).pixmap(21, 21))
        self.setStyleSheet(f"""
            QPushButton {{ background: {colors.surface}; border: 1px solid {colors.line}; border-radius: 14px; }}
            QPushButton:hover {{ border-color: {accent}; background: {colors.raised}; }}
            QPushButton:checked {{ background: {colors.soft}; border: 2px solid {accent}; }}
            QPushButton:focus {{ border: 2px dashed {accent}; }}
            QLabel#metricValue {{ color: {ink}; font-size: 25px; }}
        """)


class StatusBadge(QStyledItemDelegate):
    """Preserve accessible table text, selection, and keyboard focus when painting a status."""

    def __init__(self, table, column, window):
        super().__init__(table)
        self.window = window
        self.tones = ()
        table.setItemDelegateForColumn(column, self)

    def paint(self, painter, option, index):
        if index.row() >= len(self.tones) or not self.tones[index.row()]:
            super().paint(painter, option, index)
            return
        colors = self.window.colors
        tones = {"warning": colors.warning, "ok": colors.good, "info": colors.text if colors.is_dark else colors.accent}
        ink = QColor(tones[self.tones[index.row()]])
        tint = QColor(ink)
        tint.setAlpha(25 if colors.is_dark else 18)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text, opt.text = opt.text, ""
        painter.save()
        opt.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = opt.font
        font.setPixelSize(13)
        font.setWeight(font.Weight.DemiBold)
        metrics = QFontMetrics(font)
        painter.setFont(font)
        box = QRectF(opt.rect)
        width = min(box.width() - 6, max(76, metrics.horizontalAdvance(text) + 22))
        pill = QRectF(0, 0, width, min(27, box.height() - 4))
        pill.moveCenter(box.center())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tint)
        painter.drawRoundedRect(pill, 10, 10)
        painter.setPen(ink)
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter,
                         metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0, int(width - 8))))
        painter.restore()
