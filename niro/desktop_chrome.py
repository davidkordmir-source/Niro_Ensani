"""Workspace navigation and the native keyboard command palette."""

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QFrame, QLineEdit, QListWidget, QListWidgetItem, QSizePolicy, QVBoxLayout,
)

from .locale import translate
from .theme import DEFAULT_THEME, THEMES
from .visuals import brandmark
from .widgets import ElidedLabel, button, icon, label, row_layout
from .workbook import normalize


class WorkspaceChrome(QFrame):
    page_requested = Signal(str)
    source_requested = Signal()
    commands_requested = Signal()
    language_requested = Signal()

    def __init__(self, language, pages):
        super().__init__()
        self.setObjectName("workspaceChrome")
        self.t = lambda key: translate(language, key)
        stack = QVBoxLayout(self)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(0)
        main = row_layout(9)
        main.setContentsMargins(25, 8, 25, 8)
        self.brand_mark = label()
        self.brand_mark.setFixedSize(44, 44)
        main.addWidget(self.brand_mark)
        self.name = ElidedLabel("deskBrand")
        self.name.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.name.setMinimumWidth(52)
        self.name.setMaximumWidth(190)
        main.addWidget(self.name)
        self.edition = label("U L T R A", "ultraEdition")
        self.edition.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        main.addWidget(self.edition)
        main.addStretch(1)
        self.commands = button(self.t("desk_commands"), "deskSearch")
        self.commands.setToolTip(self.t("desk_commands") + " · Ctrl+K")
        self.commands.setAccessibleName(self.t("desk_commands"))
        self.commands.clicked.connect(self.commands_requested)
        main.addWidget(self.commands)
        self.source = button(self.t("open_source"), "deskSource")
        self.source.clicked.connect(self.source_requested)
        main.addWidget(self.source)
        self.language = button("EN" if language == "fa" else "فارسی", "deskLanguage")
        self.language.setAccessibleName(self.t("language"))
        self.language.setToolTip(self.t("language"))
        self.language.clicked.connect(self.language_requested)
        main.addWidget(self.language)
        stack.addLayout(main)

        bar = QFrame()
        bar.setObjectName("deskTabBar")
        line = row_layout(5)
        line.setContentsMargins(23, 5, 23, 5)
        bar.setLayout(line)
        self.navigation = QButtonGroup(self)
        self.tabs = {}
        for key in pages:
            item = button(self.t(key), "deskTab")
            item.setIconSize(QSize(17, 17))
            item.setCheckable(True)
            item.setAccessibleName(self.t(key))
            item.setToolTip(self.t(key))
            item.clicked.connect(lambda checked, page=key: self.page_requested.emit(page))
            self.navigation.addButton(item)
            self.tabs[key] = item
            line.addWidget(item, 1)
        stack.addWidget(bar)

    def compact(self, width):
        for key, item in self.tabs.items():
            compact = width < 1260 and key in ("analytics", "attendance", "office", "settings")
            title = "" if compact or (width < 900 and key == "reports") else self.t(key)
            if title != item.text():
                item.setText(title)

    def recolor(self, palette, selected):
        self.brand_mark.setPixmap(brandmark(palette, 43))
        ultra = palette == THEMES[DEFAULT_THEME]
        self.edition.setVisible(ultra)
        self.commands.setIcon(icon("search", palette.sidebar_text if ultra else palette.accent, 17))
        self.source.setIcon(icon("excel", palette.good if ultra else palette.accent, 17))
        page_icons = {"office": "briefcase", "martyrs": "people", "workdesk": "attendance"}
        for key, item in self.tabs.items():
            item.setIcon(icon(page_icons.get(key, key),
                              palette.accent if key == selected else palette.muted, 17))


class CommandDialog(QDialog):
    def __init__(self, parent, commands, search_person):
        super().__init__(parent)
        self.t = parent.t
        self.palette = parent.colors
        self.commands = tuple(commands)
        self.search_person = search_person
        self.selected = None
        self.results = []
        self.setWindowTitle(self.t("desk_commands"))
        self.resize(590, 425)
        content = QVBoxLayout(self)
        content.setContentsMargins(17, 16, 17, 16)
        content.setSpacing(9)
        self.query = QLineEdit()
        self.query.setPlaceholderText(self.t("desk_commands_hint"))
        self.query.setAccessibleName(self.t("desk_commands_hint"))
        self.query.setClearButtonEnabled(True)
        self.query.addAction(icon("search", self.palette.accent, 18), QLineEdit.ActionPosition.LeadingPosition)
        self.query.installEventFilter(self)
        content.addWidget(self.query)
        self.result_list = QListWidget()
        self.result_list.setObjectName("commandResults")
        self.result_list.setAccessibleName(self.t("desk_commands"))
        self.result_list.itemActivated.connect(self.choose)
        content.addWidget(self.result_list, 1)
        content.addWidget(label(self.t("desk_command_keyboard"), "smallMuted"))
        self.query.textChanged.connect(self.populate)
        self.query.returnPressed.connect(self.choose)
        self.populate("")
        self.query.setFocus()

    def populate(self, text):
        self.result_list.clear()
        terms = normalize(text).split()
        choices = [(name, mark, action) for name, mark, action in self.commands
                   if all(term in normalize(name) for term in terms)]
        if terms and self.search_person:
            caption = self.t("desk_find_person", query=text.strip()[:100])
            choices.append((caption, "search", lambda query=text.strip(): self.search_person(query)))
        self.results = choices
        for caption, mark, _ in choices:
            self.result_list.addItem(QListWidgetItem(icon(mark, self.palette.accent, 17), caption))
        if choices:
            self.result_list.setCurrentRow(0)

    def choose(self, *_):
        row = self.result_list.currentRow()
        if 0 <= row < len(self.results):
            self.selected = self.results[row][2]
            self.accept()

    def eventFilter(self, source, event):
        if (source is self.query and event.type() == QEvent.Type.KeyPress and
                event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down) and self.results):
            step = -1 if event.key() == Qt.Key.Key_Up else 1
            self.result_list.setCurrentRow((self.result_list.currentRow() + step) % len(self.results))
            return True
        return super().eventFilter(source, event)
