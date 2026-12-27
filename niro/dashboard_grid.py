"""A persistent, snap-to-grid layout for dashboard cards."""

from collections import deque
from dataclasses import dataclass

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from .locale import translate


COLUMNS = 12
ROW_PITCH = 51
GAP = 11
MAX_ROWS = 4096


@dataclass(frozen=True, slots=True)
class Tile:
    x: int
    y: int
    width: int
    height: int

    def overlaps(self, other):
        return (self.x < other.x + other.width and other.x < self.x + self.width
                and self.y < other.y + other.height and other.y < self.y + self.height)

    def at(self, x, y):
        return Tile(x, y, self.width, self.height)

    def values(self):
        return [self.x, self.y, self.width, self.height]


def fit(tile, minimum):
    width = max(minimum[0], min(COLUMNS, tile.width))
    height = max(minimum[1], min(24, tile.height))
    return Tile(max(0, min(COLUMNS - width, tile.x)), max(0, min(MAX_ROWS - height, tile.y)), width, height)


def next_open(tile, occupied):
    while hits := [other for other in occupied if tile.overlaps(other)]:
        tile = tile.at(tile.x, min(other.y + other.height for other in hits))
    return tile


def arrange(defaults, stored, minimums):
    placements = {}
    for key in defaults:
        value = stored.get(key)
        if isinstance(value, list) and len(value) == 4 and all(type(part) is int for part in value):
            tile = fit(Tile(*value), minimums[key])
            if not any(tile.overlaps(other) for other in placements.values()):
                placements[key] = tile
    for key, default in defaults.items():
        if key not in placements:
            placements[key] = next_open(fit(default, minimums[key]), placements.values())
    return placements


def move_tile(positions, key, destination, *, resize=False):
    """Place a moved card first, swapping same-sized neighbors when possible."""
    start = positions[key]
    if start == destination:
        return positions
    others = {name: tile for name, tile in positions.items() if name != key}
    collisions = [name for name, tile in others.items() if tile.overlaps(destination)]
    moved = {name: tile for name, tile in others.items() if name not in collisions}
    moved[key] = destination
    if not resize and len(collisions) == 1:
        name = collisions[0]
        swap = others[name].at(start.x, start.y)
        if swap.x + swap.width <= COLUMNS and not any(swap.overlaps(tile) for tile in moved.values()):
            moved[name] = swap
            return moved
    for name in sorted(collisions, key=lambda item: (others[item].y, others[item].x)):
        moved[name] = next_open(others[name], moved.values())
    return moved


class _Grip(QPushButton):
    def __init__(self, board, key, resize):
        caption = board.t("dashboard_resize_card" if resize else "dashboard_move_card")
        super().__init__(("↘  " if resize else "⠿  ") + caption)
        self.board, self.key, self.resizes = board, key, resize
        self.setToolTip(board.t("dashboard_grid_keyboard"))
        self.setAccessibleName(caption)
        self.setCursor(Qt.CursorShape.SizeFDiagCursor if resize else Qt.CursorShape.SizeAllCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.active = False

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.active = self.board.begin(self.key, event.globalPosition(), self.resizes)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.active:
            self.board.track(event.globalPosition())
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.active:
            self.active = False
            self.board.end(event.globalPosition())
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        shifts = {
            Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
            Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1),
        }
        if event.key() == Qt.Key.Key_Escape and self.active:
            self.active = False
            self.board.cancel_drag()
            event.accept()
        elif event.key() in shifts:
            self.board.adjust(self.key, *shifts[event.key()], resize=self.resizes)
            event.accept()
        else:
            super().keyPressEvent(event)


class _TileFrame(QWidget):
    def __init__(self, board, key, widget):
        super().__init__(board)
        self.content = widget
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        self.tools = QFrame()
        self.tools.setObjectName("surface")
        bar = QHBoxLayout(self.tools)
        bar.setContentsMargins(4, 2, 4, 2)
        bar.setSpacing(3)
        self.move_grip = _Grip(board, key, False)
        self.resize_grip = _Grip(board, key, True)
        bar.addWidget(self.move_grip, 1)
        bar.addWidget(self.resize_grip, 1)
        layout.addWidget(self.tools)
        layout.addWidget(widget, 1)
        self.tools.hide()


class DashboardGrid(QWidget):
    changed = Signal(dict)
    undo_available = Signal(bool)

    def __init__(self, language):
        super().__init__()
        self.t = lambda key: translate(language, key)
        self.rtl = language == "fa"
        self.history = deque(maxlen=32)
        self.frames = {}
        self.defaults = {}
        self.minimums = {}
        self.positions = {}
        self.saved = {}
        self.editing = False
        self.drag = None
        self.marker = QFrame(self)
        self.marker.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.marker.setStyleSheet("border: 2px dashed #008f81; border-radius: 9px; background: rgba(30, 165, 135, 32);")
        self.marker.hide()

    def set_cards(self, cards):
        keys = set(cards)
        if keys != set(self.frames):
            self.cancel_drag()
            self.history.clear()
            self.undo_available.emit(False)
        for key in self.frames.keys() - keys:
            frame = self.frames.pop(key)
            frame.hide()
            frame.deleteLater()
        for key, (widget, default, minimum) in cards.items():
            if key not in self.frames:
                frame = _TileFrame(self, key, widget)
                frame.tools.setVisible(self.editing)
                frame.show()
                self.frames[key] = frame
        self.defaults = {key: item[1] for key, item in cards.items()}
        self.minimums = {key: item[2] for key, item in cards.items()}
        self.positions = arrange(self.defaults, self.saved, self.minimums)
        self.reflow()

    def set_saved(self, positions):
        self.cancel_drag()
        self.history.clear()
        self.undo_available.emit(False)
        self.saved = positions.copy()
        self.positions = arrange(self.defaults, self.saved, self.minimums)
        self.reflow()

    def clear(self, chart_only=False):
        retained = {key: tile for key, tile in self.saved.items() if chart_only and not key.startswith("field:")}
        if chart_only:
            self.set_saved(retained)
        elif self.saved != retained:
            self._remember()
            self.saved = retained
            self.positions = arrange(self.defaults, self.saved, self.minimums)
            self.reflow()
        self.changed.emit(self.saved.copy())

    def _remember(self):
        self.history.append(self.saved.copy())
        self.undo_available.emit(True)

    def undo(self):
        if self.history:
            self.cancel_drag()
            self.saved = self.history.pop()
            self.positions = arrange(self.defaults, self.saved, self.minimums)
            self.reflow()
            self.changed.emit(self.saved.copy())
            self.undo_available.emit(bool(self.history))

    def cancel_drag(self):
        self.drag = None
        self.marker.hide()

    def set_editing(self, enabled):
        self.editing = enabled
        self.cancel_drag()
        for frame in self.frames.values():
            frame.tools.setVisible(enabled)
        self.reflow()

    def _pitch(self):
        return max(1, (self.width() + GAP) / COLUMNS)

    def _geometry(self, tile):
        pitch = self._pitch()
        return QRect(round(tile.x * pitch), tile.y * self.row_pitch,
                     max(1, round((tile.x + tile.width) * pitch) - round(tile.x * pitch) - GAP),
                     tile.height * self.row_pitch - GAP)

    def _display_tiles(self):
        # Reflow cramped charts in reading order without overwriting the user's grid.
        if self.editing or self.width() >= 880:
            return self.positions
        placements = {}
        row = 0
        order = sorted(self.positions.items(), key=lambda item: (
            item[1].y, -item[1].x if self.rtl else item[1].x))
        for key, tile in order:
            if key.startswith("metric:") and self.width() >= 705 and tile.width >= 4:
                candidate = tile
            else:
                candidate = Tile(0, row, COLUMNS, tile.height)
            placed = next_open(candidate, placements.values())
            placements[key] = placed
            row = max(row, placed.y + placed.height)
        return placements

    def reflow(self):
        self.row_pitch = ROW_PITCH + (18 if self.editing else 0)
        placements = self._display_tiles()
        for key, tile in placements.items():
            frame = self.frames[key]
            width = self._geometry(tile).width()
            height = max(frame.minimumSizeHint().height(), frame.layout().minimumHeightForWidth(width))
            self.row_pitch = max(self.row_pitch, (height + GAP + tile.height - 1) // tile.height)
        rows = max((tile.y + tile.height for tile in placements.values()), default=0)
        self.setMinimumHeight((rows + (3 if self.editing else 0)) * self.row_pitch)
        for key, tile in placements.items():
            self.frames[key].setGeometry(self._geometry(tile))

    def resizeEvent(self, event):
        self.reflow()
        super().resizeEvent(event)

    def _adjusted(self, key, start, dx, dy, resize):
        tile = (Tile(start.x, start.y, min(COLUMNS - start.x, start.width + dx), start.height + dy)
                if resize else start.at(start.x + dx, start.y + dy))
        return fit(tile, self.minimums[key])

    def adjust(self, key, dx, dy, *, resize=False):
        start = self.positions.get(key)
        if start is not None:
            self._apply(key, self._adjusted(key, start, dx, dy, resize), resize)

    def begin(self, key, point, resize):
        if self.editing and key in self.positions:
            self.drag = key, point, self.positions[key], resize
            return True
        return False

    def track(self, point):
        if self.drag is None:
            return None
        key, origin, start, resize = self.drag
        delta = point - origin
        tile = self._adjusted(key, start, round(delta.x() / self._pitch()), round(delta.y() / self.row_pitch), resize)
        self.marker.setGeometry(self._geometry(tile))
        self.marker.raise_()
        self.marker.show()
        return tile

    def end(self, point):
        if self.drag is None:
            return
        key, _, _, resize = self.drag
        destination = self.track(point)
        self.drag = None
        self.marker.hide()
        self._apply(key, destination, resize)

    def _apply(self, key, destination, resize):
        if self.positions[key] == destination:
            return
        self._remember()
        self.positions = move_tile(self.positions, key, destination, resize=resize)
        self.saved.update({name: tile.values() for name, tile in self.positions.items()})
        self.reflow()
        self.changed.emit(self.saved.copy())
