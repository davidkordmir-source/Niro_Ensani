"""Local vector PDF reports. Use native Qt shaping for mixed Persian and Latin text."""

from PySide6.QtCore import QFile, QIODevice, QMarginsF, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QFont, QGuiApplication, QPageLayout, QPageSize, QPainter, QPdfWriter, QTextLayout, QTextOption,
)

from .locale import number
from .reports import BAD_TEXT, PALETTES


def write_pdf(report, path):
    if not isinstance(QGuiApplication.instance(), QGuiApplication):
        raise RuntimeError("PDF export requires the desktop application")
    file = QFile(str(path))
    if not file.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(file.errorString())
    writer = QPdfWriter(file)
    writer.setCreator("Niro Desk")
    writer.setTitle(report.title)
    writer.setResolution(144)
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Landscape,
                                     QMarginsF(11, 11, 11, 11), QPageLayout.Unit.Millimeter))
    painter = QPainter()
    try:
        if not painter.begin(writer):
            raise OSError("Cannot start PDF")
        try:
            _Table(report, writer, painter).render()
        finally:
            painter.end()
        if not file.flush() or file.error() != QFile.FileError.NoError:
            raise OSError(file.errorString())
    finally:
        file.close()


class _Table:
    """Paginate even a single multi-page cell without truncating its text."""

    def __init__(self, report, writer, painter):
        self.report, self.writer, self.pen = report, writer, painter
        self.width, self.bottom = writer.width(), writer.height() - 54
        self.colors = PALETTES[report.style]
        self.page = 0
        self.options = QTextOption()
        self.options.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.options.setAlignment(Qt.AlignmentFlag.AlignRight if report.rtl else Qt.AlignmentFlag.AlignLeft)
        self.options.setTextDirection(Qt.LayoutDirection.RightToLeft if report.rtl else Qt.LayoutDirection.LeftToRight)
        self.body, self.bold, self.title = self.font(19), self.font(19, True), self.font(30, True)

    def font(self, size, bold=False):
        font = QFont("Vazirmatn" if self.report.rtl else "Inter")
        font.setPixelSize(size)
        font.setBold(bold)
        return font

    def layout(self, text, width, font):
        text = BAD_TEXT.sub("", text).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\u2028")
        item = QTextLayout(text, font, self.writer)
        item.setTextOption(self.options)
        item.beginLayout()
        while (line := item.createLine()).isValid():
            line.setLineWidth(width - 24)
        item.endLayout()
        return item

    def draw(self, cells, y, start, count, fill, ink, height=34):
        box_height = count * height + 16
        self.pen.fillRect(QRectF(0, y, self.width, box_height), QColor("#" + fill))
        self.pen.setPen(QColor("#" + ink))
        x = self.width if self.report.rtl else 0
        for item, width in cells:
            if self.report.rtl:
                x -= width
            for index in range(start, min(start + count, item.lineCount())):
                line = item.lineAt(index)
                line.draw(self.pen, QPointF(x + 12, y + 8 + (index - start) * height + (height - line.height()) / 2))
            if not self.report.rtl:
                x += width
        return y + box_height

    def next_page(self):
        if self.page and not self.writer.newPage():
            raise OSError("Unable to create report page")
        self.page += 1
        self.pen.setFont(self.bold)
        self.pen.setPen(QColor("#" + self.colors.accent))
        footer = QRectF(0, self.bottom + 5, self.width, 46)
        self.pen.drawText(footer, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, "NIRO   /   DESK")
        self.pen.drawText(footer, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                          self.report.count_text + "    ·    " + number(self.report.language, self.page))
        top = self.draw([(self.caption, self.width)], 0, 0, self.caption.lineCount(), self.colors.cover, "FFFFFF", 52)
        self.y = self.draw(self.header, top, 0, self.lines(self.header), self.colors.accent, "FFFFFF")
        self.capacity = int((self.bottom - self.y - 16) // 34)
        if self.capacity < 1:
            raise ValueError("Report headings exceed a page")

    @staticmethod
    def lines(cells):
        return max(1, max(item.lineCount() for item, _ in cells))

    def render(self):
        self.caption = self.layout(self.report.title, self.width, self.title)
        for start in range(0, len(self.report.headings), 7):
            fields = self.report.headings[start:start + 7]
            width = (self.width - 92) / len(fields)
            self.header = [(self.layout("ردیف" if self.report.rtl else "Row", 92, self.bold), 92)]
            self.header.extend((self.layout(text, width, self.bold), width) for text in fields)
            self.next_page()
            for index, row in enumerate(self.report.rows, 1):
                cells = [(self.layout(number(self.report.language, index), 92, self.bold), 92)]
                cells.extend((self.layout(text, width, self.body), width) for text in row[start:start + 7])
                total = self.lines(cells)
                offset = 0
                while offset < total:
                    room = int((self.bottom - self.y - 16) // 34)
                    if room < min(total - offset, self.capacity):
                        self.next_page()
                        room = self.capacity
                    count = min(room, total - offset)
                    self.y = self.draw(cells, self.y, offset, count,
                                       self.colors.band if index % 2 else self.colors.paper, self.colors.ink)
                    offset += count
