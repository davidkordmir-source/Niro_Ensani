"""Exercise the visible dashboard, including gestures and asynchronous filters."""

from collections import Counter
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from PySide6.QtCore import QDate, QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from niro.dashboard import DashboardPage, summarize
from niro.state import Record, View
from niro.theme import DEFAULT_THEME, THEMES
from niro.workbook import Column


class DeferredBus:
    def __init__(self):
        self.jobs = []

    def submit(self, calculate, done):
        self.jobs.append((calculate, done))

    def finish(self, index):
        calculate, done = self.jobs[index]
        done(calculate(), None)


class UltraDashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        path = TemporaryDirectory()
        self.addCleanup(path.cleanup)
        self.settings = QSettings(str(Path(path.name) / "ui.ini"), QSettings.Format.IniFormat)
        self.page = DashboardPage("fa", THEMES[DEFAULT_THEME], self.settings)
        self.page.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.page.resize(1320, 850)
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page.close)
        self.page.show()
        self.bus = DeferredBus()
        columns = tuple(Column(key, title, i) for i, (key, title) in enumerate((
            ("team", "مدیریت"), ("state", "Employment Status"), ("date", "Hire Date"),
        )))
        rows = (("شرق", "Active", "2026-03-05"), ("غرب", "Left", ""), ("شرق", "Left", ""), ("", "Active", ""))
        self.view = View(SimpleNamespace(columns=columns), tuple(Record(row) for row in rows), 0, 0, 0, Counter())
        self.page.set_view(self.view, self.bus)
        self.page.set_summary(summarize(self.view, QDate(2026, 3, 10), ("team",)))
        self.app.processEvents()

    def select(self, values):
        self.page.set_selection(values, {})
        self.page._schedule.stop()
        self.page._calculate_selection()

    def test_only_latest_selection_applies_and_clear_restores_original(self):
        self.select({"team": "غرب"})
        self.select({"team": "شرق"})
        self.bus.finish(1)
        self.bus.finish(0)
        self.assertEqual(self.page.summary.total, 2)
        self.assertEqual(dict(self.page.summary.statuses), {"Active": 1, "Left": 1})
        self.assertEqual(sum(self.page.summary.periods[0].hires), 1)
        self.select({"team": "شرق", "state": "Left"})
        self.bus.finish(2)
        self.assertEqual(self.page.summary.total, 1)
        removed = []
        self.page.category_selected.connect(lambda *args: removed.append(args))
        self.page.filter_choice.activated.emit(2)
        self.assertEqual(removed, [("state", "Left")])
        self.select({"team": ""})
        self.bus.finish(3)
        self.assertEqual(self.page.summary.total, 1)
        self.page.set_selection({}, {})
        self.assertEqual(self.page.summary.total, 4)
        self.assertTrue(self.page.selection_bar.isHidden())

    def test_late_result_cannot_replace_new_bank(self):
        self.select({"team": "شرق"})
        self.page.set_view(None, self.bus)
        self.page.set_summary(summarize(None))
        self.bus.finish(0)
        self.assertIsNone(self.page.summary.total)
        self.assertFalse(self.page.assistant.isEnabled())

    def test_reduced_motion_survives_reload_and_stops_current_animations(self):
        self.page.motion_switch.setChecked(False)
        self.page.trend.animate()
        self.page.motion_switch.click()
        self.assertTrue(self.page.reduced_motion())
        self.assertEqual(self.page.trend.progress, 1.)
        self.assertFalse(self.page.chart_cards["team"].donut.motion)
        self.assertFalse(self.page.showcase.motion)
        second = DashboardPage("en", THEMES[DEFAULT_THEME], self.settings)
        self.addCleanup(second.deleteLater)
        self.assertTrue(second.reduced_motion())

    def test_drag_swap_keyboard_resize_undo_and_narrow_view(self):
        board = self.page.board
        self.page.layout_button.click()
        self.app.processEvents()
        first = board.frames["metric:0"]
        start = board.positions.copy()
        grip = first.move_grip
        point = grip.rect().center()
        end = point - QPoint(round(board._pitch() * 4), 0)
        QTest.mousePress(grip, Qt.MouseButton.LeftButton, pos=point)
        QTest.mouseMove(grip, end)
        QTest.mouseRelease(grip, Qt.MouseButton.LeftButton, pos=end)
        self.assertEqual(board.positions["metric:0"], start["metric:1"])
        self.assertEqual(board.positions["metric:1"], start["metric:0"])
        QTest.keyClick(first.resize_grip, Qt.Key.Key_Down)
        self.assertEqual(board.positions["metric:0"].height, 4)
        for a, b in combinations(board.positions.values(), 2):
            self.assertFalse(a.overlaps(b))
        self.page.undo_board_button.click()
        self.page.undo_board_button.click()
        self.assertEqual(board.positions, start)
        self.page.layout_button.click()
        self.page.resize(870, 670)
        self.app.processEvents()
        self.assertEqual(board.positions, start)
        self.assertEqual(board.frames["trend"].width(), board.width())
        for a, b in combinations(board.frames.values(), 2):
            self.assertFalse(a.geometry().intersects(b.geometry()))
