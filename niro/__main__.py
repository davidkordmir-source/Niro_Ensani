"""Entry point for the installed and development versions of Niro Desk."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from PySide6.QtCore import QLockFile, QSettings, QStandardPaths, QTimer, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressBar, QVBoxLayout, QWidget

from .access import Access
from .access_ui import sign_in
from .locale import translate
from .state import Store, namespace
from .theme import ASSETS, DEFAULT_THEME, FONT_NAMES, THEMES, interface_font, load_fonts, style
from .widgets import label
from .window import Window


class Splash(QWidget):
    def __init__(self, language, colors, display_name):
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QPainter
        from PySide6.QtWidgets import QStyle

        from .visuals import brandmark, draw_banner
        from .widgets import ElidedLabel, row_layout

        super().__init__(None, Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint)
        rtl = language == "fa"
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight)
        self.setFixedSize(530, 274)
        self.setObjectName("splash")
        self.setStyleSheet(f"""
            QWidget#splash {{ background:{colors.sidebar}; border:1px solid {colors.sidebar_hover}; }}
            QLabel {{ color:{colors.sidebar_text}; }}
            QLabel#pageTitle {{ color:{colors.sidebar_text}; font-size:26px; font-weight:700; }}
            QLabel#splashEdition {{ color:{colors.sidebar_muted}; font-weight:700; font-size:12px; }}
            QProgressBar {{ background:{colors.sidebar_hover}; border:none; border-radius:2px; }}
            QProgressBar::chunk {{ background:{colors.mint}; border-radius:2px; }}
        """)
        body = QVBoxLayout(self)
        body.setContentsMargins(15, 15, 15, 15)
        body.setSpacing(10)
        illustration = QPixmap(1000, 272)
        illustration.fill(Qt.GlobalColor.transparent)
        illustration.setDevicePixelRatio(2)
        painter = QPainter(illustration)
        draw_banner(painter, QRectF(0, 0, 500, 136), colors, rtl)
        if not colors.graphic:
            painter.drawPixmap(205, 23, brandmark(colors, 90))
        painter.end()
        panorama = label()
        panorama.setPixmap(illustration)
        body.addWidget(panorama)
        row = row_layout(12)
        row.setContentsMargins(8, 0, 8, 0)
        if colors.graphic:
            mark = label()
            mark.setPixmap(brandmark(colors, 48))
            row.addWidget(mark)
        heading = QVBoxLayout()
        heading.setSpacing(0)
        name = ElidedLabel("pageTitle")
        name.setText(display_name or translate(language, "default_name"))
        name.setAccessibleName(name.full_text)
        heading.addWidget(name)
        heading.addWidget(label(translate(language, "startup")))
        row.addLayout(heading, 1)
        edition = label("Niro Desk   /   ULTRA", "splashEdition")
        edition.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        row.addWidget(edition)
        body.addLayout(row, 1)
        reduced = QSettings().value("ui/reducedMotion", not bool(self.style().styleHint(QStyle.StyleHint.SH_Widget_Animate)), bool)
        if not reduced:
            bar = QProgressBar()
            bar.setRange(0, 0)
            bar.setAccessibleName(translate(language, "startup"))
            bar.setTextVisible(False)
            bar.setFixedHeight(4)
            body.addWidget(bar)
        screen = QApplication.primaryScreen().availableGeometry()
        self.move(screen.center() - self.rect().center())


def _self_test_families(app, system_font, root, store, access, owner, restricted):
    """Exercise standalone family cases through the installed UI."""
    from unittest.mock import patch
    from PySide6.QtWidgets import QFileDialog

    from .family import FamilyStore
    from .record_fields import DateField

    def submit(button, values, receipt=None):
        result = []

        def finish():
            form = app.activeModalWidget()
            try:
                for key, value in values.items():
                    control = form.inputs[key]
                    if isinstance(control, DateField):
                        control.input.setText(value)
                    elif hasattr(control, "setPlainText"):
                        control.setPlainText(value)
                    else:
                        control.setText(value)
                if receipt:
                    with patch.object(QFileDialog, "getOpenFileName", return_value=(str(receipt), "")):
                        form.pick_receipt.click()
                form.save_button.click()
                assert form.result() == form.DialogCode.Accepted, "Family form did not accept valid input"
                result.append(True)
            except Exception as error:
                if form:
                    form.reject()
                result.append(error)

        assert button.isEnabled(), "Family edit is unavailable"
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(finish)
        timer.start(0)
        button.click()
        timer.stop()
        assert result, "The family form did not open"
        if result[0] is not True:
            raise result[0]

    details = {"full_name": "شهید آزمایشی", "national_id": "۰۰۱۲۳۴۵۶۷۸", "death_date": "2025-01-21"}
    records = {
        "survivors": {
            "full_name": "بازمانده آزمایشی", "relation": "فرزند", "birth_date": "2010-03-20",
            "national_id": "۰۰۰۰۰۱۲۳۴۵", "education": "دبیرستان", "occupation": "دانش‌آموز",
            "account_number": "00012", "iban": "IR000000000000000000000012", "mobile": "09120000000",
        },
        "payments": {
            "date": "2025-03-01", "leave_claim": "۱۵۰۰", "insurance_compensation": "2000",
            "internal_insurance_compensation": "4000", "life_insurance": "3000",
            "bonus": "500", "parents_salary": "1000", "payslip": "نمونه-۰۱", "notes": "پرداخت آزمایشی",
        },
        "gifts": {"title": "بسته آزمایشی", "recipient": "بازمانده آزمایشی", "amount": "500"},
        "requests": {"request": "درخواست آزمایشی", "actions": "پیگیری شد"},
        "visits": {
            "date": "2025-08-03", "visited_person": "بازمانده آزمایشی",
            "national_id": "0000012345", "team_members": "نماینده الف و نماینده ب", "actions": "سرکشی آزمایشی",
        },
    }
    settings = QSettings(str(root / "family-preferences.ini"), QSettings.Format.IniFormat)
    receipt = root / "example-payslip.txt"
    receipt.write_bytes(b"Example payslip")
    window = Window(store, settings, system_font, account=owner, access=access)
    try:
        window.resize(window.minimumSize())
        window.show()
        family_tab = window.nav["martyrs"]
        assert window.view is None
        assert family_tab.text() == "خانواده شهدا" and family_tab.isVisible()
        assert family_tab.parentWidget().rect().contains(family_tab.geometry())
        family_tab.click()
        page = window.family_page
        assert window.page_key == "martyrs" and window.stack.currentWidget() is page
        submit(page.add_button, details)
        assert page.case_table.model().rowCount() == 1
        for key, fields in records.items():
            panel = page.section_panels[key]
            page.tabs.setCurrentWidget(panel)
            submit(panel.add_button, fields, receipt if key == "payments" else None)
            assert panel.table.model().rowCount() == 1, key
        page.search.setText("نام دیگری")
        assert page.case_table.model().rowCount() == 0
        page.search.setText("۰۰۱۲۳۴۵۶۷۸")
        assert page.case_table.model().rowCount() == 1
    finally:
        window.close()

    reopened = FamilyStore(Store(store.directory))
    case, = reopened.cases(owner)
    assert case.fields["national_id"] == "0012345678"
    records["survivors"]["national_id"] = "0000012345"
    records["payments"]["leave_claim"] = "1500"
    for key, fields in records.items():
        saved, = case.records[key]
        assert {field: saved[field] for field in fields} == fields, key
    receipt_id = case.records["payments"][0]["receipt_id"]
    assert reopened.receipt(owner, case, receipt_id) == b"Example payslip"

    read_only = access.save(owner, "Test family reader", "test-room-family-reader", "reader", True, False)
    viewer = Window(store, settings, system_font, account=read_only, access=access)
    try:
        viewer.nav["martyrs"].click()
        assert viewer.page_key == "martyrs"
        assert viewer.family_page.case_table.model().rowCount() == 1
        assert not viewer.family_page.add_button.isEnabled() or viewer.family_page.add_button.isHidden()
        try:
            reopened.receipt(read_only, case, receipt_id)
        except PermissionError:
            pass
        else:
            raise AssertionError("Reader without export access could export a payslip")
    finally:
        viewer.close()
    blocked = Window(store, settings, system_font, account=restricted, access=access)
    try:
        assert "martyrs" not in blocked.nav
        assert "birthdays" not in blocked.office_page.actions
        blocked.set_page("martyrs")
        assert blocked.page_key == "dashboard"
    finally:
        blocked.close()


def _self_test_birthdays(app, window, today):
    """Verify birthday reminders through the dossier and the Office page."""
    from PySide6.QtCore import QCalendar, QDate, QEventLoop
    from PySide6.QtWidgets import QDialog, QLabel, QLineEdit, QPushButton

    from .office_ui import BirthdaysDialog, DossierDialog
    from .widgets import ComboBox

    def wait_for(ready, description):
        if not ready():
            loop = QEventLoop()
            check = QTimer()
            check.timeout.connect(lambda: loop.quit() if ready() else None)
            check.start(20)
            QTimer.singleShot(2500, loop.quit)
            loop.exec()
            check.stop()
        assert ready(), description

    def in_dialog(button, kind, visit):
        outcome = []

        def run():
            dialog = app.activeModalWidget()
            try:
                assert isinstance(dialog, kind), f"Did not open {kind.__name__}"
                visit(dialog)
            except Exception as error:
                outcome.append(error)
            else:
                outcome.append(None)
            if dialog is not None and dialog.isVisible():
                dialog.reject()

        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(run)
        timer.start(0)
        button.click()
        timer.stop()
        assert outcome, f"Could not open {kind.__name__}"
        if outcome[0]:
            raise outcome[0]

    solar = QCalendar(QCalendar.System.Jalali)
    parts = solar.partsFromDate(today.addDays(1))
    year = next(year for year in range(1390, 1400)
                if solar.dateFromParts(year, parts.month, parts.day).isValid())
    spouse_birthday = f"{year:04}/{parts.month:02}/{parts.day:02}"

    def child_birthday(offset):
        date = today.addDays(offset)
        return QDate(2012, date.month(), date.day()).toString("yyyy-MM-dd")

    relatives = (
        ("همسر آزمایشی", "spouse", spouse_birthday),
        ("فرزند آزمایشی", "child", child_birthday(0)),
        ("فرزند خارج از بازه", "child", child_birthday(3)),
    )

    def add_relatives(dossier):
        dossier.tabs.setCurrentWidget(dossier.relative_tab)

        def ready():
            return not dossier.busy and dossier.relative_add.isEnabled()

        wait_for(ready, "The personnel dossier did not enable the birthday form after loading")

        def fill(form):
            form.findChild(QLineEdit, "birthday_name").setText(name)
            kind = form.findChild(ComboBox, "birthday_relation")
            index = kind.findData(relation)
            assert index >= 0, f"Missing birthday relationship: {relation}"
            kind.setCurrentIndex(index)
            form.findChild(QLineEdit, "birthday_date").setText(birthday)
            save = form.findChild(QPushButton, "birthday_save")
            assert save.isEnabled(), f"The {relation} birthday save button is disabled (dossier busy: {dossier.busy})"
            save.click()
            warning = form.findChild(QLabel, "warning")
            message = warning.text() if warning else ""
            assert form.result() == QDialog.DialogCode.Accepted, f"The {relation} birthday {birthday} was rejected. {message}"

        for count, (name, relation, birthday) in enumerate(relatives, 1):
            in_dialog(dossier.relative_add, QDialog, fill)
            wait_for(lambda: dossier.relative_table.model().rowCount() == count and ready(),
                     f"Did not save a birthday for {relation}")

    in_dialog(window.office_page.actions["dossiers"][0], DossierDialog, add_relatives)

    def check_reminders(dialog):
        assert dialog.lead.value() == 2
        wait_for(lambda: len(dialog.items) >= 3, "Missing birthdays from the default two-day window")
        assert {item.name: item.days_left for item in dialog.items} == {
            "محلی": 2, "همسر آزمایشی": 1, "فرزند آزمایشی": 0,
        }
        model = dialog.table.model()
        assert [model.index(row, 0).data() for row in range(model.rowCount())] == [
            "فرزند آزمایشی", "همسر آزمایشی", "محلی",
        ]

    in_dialog(window.office_page.actions["birthdays"][0], BirthdaysDialog, check_reminders)

    def alerts():
        return window.findChildren(QMessageBox, "birthdayAlert")

    wait_for(lambda: any(all(name in alert.text() for name in ("محلی", "همسر آزمایشی", "فرزند آزمایشی"))
                         for alert in alerts()), "Missing the in-app birthday notification")
    for alert in alerts():
        alert.close()


def _self_test(app, system_font, output):
    from PySide6.QtCore import QCoreApplication, QDate, QEvent, QPoint, QPointF, QRectF
    from PySide6.QtGui import QFontDatabase, QWheelEvent

    from .access import Account, visible_view
    from .dashboard_tools import export_pack, pack_charts, prepare_pack
    from .insights import load_dataset, prepare_profile, save_attendance
    from .office import Entry, OfficeStore, iso_day, roster
    from .record_fields import DateField, GREGORIAN, JALALI, _DatePicker
    from .reports import Report, export
    from .schema import PROFILE_SHEET
    from .timekeeping import SHIFT_DEFAULT, attendance, read_clock
    from .visuals import illustration
    from .widgets import ComboBox
    from .workbook import companion_snapshots, label_key, make_template, read_workbook, update_workbook

    with TemporaryDirectory(prefix="niro-self-test-") as directory:
        root = Path(directory)
        database = root / "test.xlsx"
        make_template(database)
        store = Store(root / "local")
        snapshot = read_workbook(database)
        city = snapshot.columns[7].key
        marital = snapshot.columns[8].key
        start = snapshot.columns[16].key
        today = QDate.currentDate()
        birthday = today.addDays(2)
        birth = QDate(2000, birthday.month(), birthday.day())
        draft = {
            snapshot.columns[0].key: "آزمایشی", snapshot.columns[4].key: "0012",
            snapshot.columns[5].key: birth.toString("yyyy-MM-dd"),
            city: "تهران", marital: "مجرد", snapshot.columns[10].key: "قطع همکاری",
            start: today.toString("yyyy/MM/dd"),
        }
        new = update_workbook(snapshot, "add", None, draft, lambda data: store.backup(database, data))
        view = store.view(new)
        assert view.records[0].values[0] == "آزمایشی"
        local = store.change(view, "edit", view.records[0], {snapshot.columns[0].key: "محلی"}, actor="Test operator")
        assert local.records[0].values[0] == "محلی"
        store.copy_backup(database, root / "recovery.xlsx")
        assert not read_workbook(root / "recovery.xlsx").rows
        access = Access(store)
        owner = access.save(Account(), "Test administrator", "test-room-admin", "admin", True, True)
        reader = access.save(owner, "Test reader", "test-room-reader", "reader", False, False)
        manager = access.save(owner, "Test manager", "test-room-manager", "manager", False, False,
                              workbook_write=False, deletion=False)
        editor = access.save(manager, "Test editor", "test-room-editor", "editor", False, False,
                             workbook_write=False, deletion=False)
        assert access.authenticate(reader.name, "test-room-reader") == reader
        assert city not in {col.key for col in visible_view(local, reader).snapshot.columns}
        assert editor.supervisor == manager.key and editor.edits and not editor.writes_workbook
        assert {item.key for item in access.managed_accounts(manager)} == {manager.key, editor.key}
        directory = OfficeStore(store, account=owner)
        scope = namespace(local.snapshot)
        original_edit = next(event for event in store.audit_page(scope) if event[3] == "logged_edit")
        changes = store.audit_detail(scope, original_edit[0])["changes"]
        assert changes[0][-2:] == ["آزمایشی", "محلی"]
        person = roster(local)[0]
        entry = Entry("profile", person.tokens[0], iso_day(today), {"type": "document", "title": "آزمون"})
        directory.save(scope, (entry,), owner.name, "dossier_saved", attachment=b"offline test")
        assert directory.attachment(scope, entry) == b"offline test"
        clock = root / "clock.csv"
        clock.write_text("Personnel ID,Date,In,Out\n0012,2026-11-30,08:10,17:00\n", encoding="utf-8")
        clocks, errors = read_clock(clock, (person,))
        assert not errors and attendance(clocks[0], SHIFT_DEFAULT) == (530, 10, 60)
        backup = lambda payload: store.backup(database, payload)
        augmented = prepare_profile(load_dataset(local), backup)
        sheet = companion_snapshots(augmented)[PROFILE_SHEET]
        update_workbook(sheet, "edit", sheet.rows[0].number, {label_key("مدیریت"): "آزمایش", label_key("تعداد مرخصی"): "2"}, backup)
        sports = load_dataset(store.view(read_workbook(database)))
        save_attendance(sports, "p:0012", today, "جلسهٔ آزمایشی", "present", None, False, backup)
        report = Report("گزارش", ("نام",), (("آزمایشی",),))
        for extension in (".xlsx", ".docx", ".pptx", ".csv"):
            export(report, root / (extension[1:] + "-report" + extension))
        _self_test_families(app, system_font, root, store, access, owner, reader)
        settings = QSettings(str(root / "preferences.ini"), QSettings.Format.IniFormat)
        settings.setValue("analytics/metrics", "department,leave,sport")
        settings.setValue("dashboard/columns/" + namespace(view.snapshot), json.dumps([city, marital]))
        window = Window(store, settings, system_font, database, watch_interval=150, account=owner, access=access)
        window.show()
        checks = QTimer()
        checks.setInterval(60)
        result = []
        def check():
            if window.people.table.model.rowCount() != 1 or window.catalog.get(city) != ("تهران",):
                return
            if window.page_key != "analytics":
                window.set_page("analytics", animate=False)
                return
            if "sport" not in window.analytics.cards:
                return
            checks.stop()
            try:
                assert window.people.table.model.index(0, 0).data() == "محلی"
                assert window.summary.total == 1
                assert sum(window.summary.periods[0].hires) == 1
                assert window.summary.departures_by_status == 1
                assert window.attendance.model.rowCount() == 1
                assert window.attendance.model.rows[0].status == "present"
                assert window.analytics_data.profiles is not None
                assert window.dashboard.chart_button.isEnabled()
                dashboard_charts = window.dashboard.chart_cards
                assert set(dashboard_charts) == {city, marital}
                assert dashboard_charts[city].model.counts == (("تهران", 1),)
                assert dashboard_charts[marital].donut.total == 1
                dashboard_charts[city].picked.emit("تهران")
                assert window.chart_selection == {city: "تهران"}
                window.set_page("office", animate=False)
                assert window.office_page.actions["dossiers"][0].isEnabled()
                _self_test_birthdays(app, window, today)
                first = today.addDays(-60)
                summary, rows = prepare_pack(window.view, {city}, window._chart_rules(), first, today, "")
                pictures = pack_charts(summary, "fa", window.colors)
                pack = root / "meeting.zip"
                export_pack(pack, window.view.snapshot.columns, rows, summary, pictures, "fa", first, today, "", window._chart_rules())
                assert pack.is_file() and len(pictures) >= 2
                window._clear_chart_selection()
                window.set_page("analytics", animate=False)

                assert window.analytics.cards["department"].headline.text() == "۱ نفر"
                assert window.analytics.cards["leave"].headline.text() == "۲ بار"
                assert window.analytics.cards["sport"].headline.text() == "۱۰۰٪"
                panel = window.analytics.cards["department"].chart
                assert panel.isVisible() and not panel.size().isEmpty(), panel.size()
                for mode in ("bar", "line", "area", "ring", "table"):
                    index = panel.types.findData(mode)
                    assert index >= 0, f"Missing chart mode {mode}"
                    panel.types.setCurrentIndex(index)
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                    display = panel.table if mode == "table" else panel.plot
                    assert panel.stack.currentWidget() is display, f"Chart mode {mode} did not switch its view"
                    assert panel.height() >= 216, f"Chart mode {mode} left no space for the plot or table"
                    assert not panel.grab().isNull(), f"Chart mode {mode} could not render at {panel.size()}"
                assert window.analytics.compare_chart.data.table_only

                window.dashboard.selector.setCurrentIndex(window.dashboard.selector.findData(90))
                window.set_page("settings", animate=False)
                available = set(QFontDatabase.families())
                assert set(FONT_NAMES.values()) - {""} <= available
                assert window.options.font_choice.count() == len(FONT_NAMES)
                for key, palette in THEMES.items():
                    if palette.graphic is None:
                        continue
                    choice = window.options.themes[key]
                    art = illustration(palette.graphic.artwork)
                    assert not choice.icon().isNull() and not art.isNull(), key
                    assert QRectF(art.rect()).contains(QRectF(*palette.graphic.crop)), key
                for key in ("neon_night", "turquoise_wave", "warm_atlas", "citrus_studio", "blueprint"):
                    window.set_page("settings", animate=False)
                    choice = window.options.themes[key]
                    choice.click()
                    assert window.theme == key and choice.isChecked()
                    assert settings.value("theme") == key
                    window.set_page("dashboard", animate=False)
                    assert window.dashboard.showcase.isVisible()
                    assert window.dashboard.selector.currentData() == 90
                    assert dashboard_charts[city].donut.palette == window.colors
                    assert not window.dashboard.grab().isNull()
                window.set_page("settings", animate=False)
                font_choice = window.options.font_choice
                font_choice.setCurrentIndex(font_choice.findData("inter"))
                assert app.font().family() == "Inter"
                settings.sync()
                reloaded = QSettings(str(root / "preferences.ini"), QSettings.Format.IniFormat)
                assert reloaded.value("theme") == "blueprint" and reloaded.value("font") == "inter"

                window.set_page("reports")
                window.reports.add_rule()
                rule = window.reports.editors[0]
                rule.columns.setCurrentIndex(rule.columns.findData(city))
                assert rule.value.findData("تهران") >= 0
                rule.value.setCurrentIndex(rule.value.findData("تهران"))
                assert window.reports.rule_values()[0].value == "تهران"
                studio = window.reports.studio
                window.reports.title.setText("آزمایش گزارش")
                window.reports.selected_keys = {city, marital}
                window.reports.order = (marital, city)
                studio.save.click()
                assert studio.library.currentData()
                output_dir = studio._service().export_batch(tuple(studio.saved.values()), (".docx", ".xlsx", ".pdf"), root)
                assert {file.suffix for file in output_dir.iterdir()} == {".docx", ".xlsx", ".pdf"}
                from .assistant import Assistant
                assistant = Assistant(store, reader, local, (), "fa")
                assert assistant.ask("تعداد به تفکیک وضعیت اشتغال", today).groups == (("قطع همکاری", 1),)
                if os.name == "nt":
                    from .state import _protect
                    fixture = "Niro Desk DPAPI round trip".encode()
                    protected = _protect(fixture)
                    assert protected != fixture and _protect(protected, decrypt=True) == fixture

                window.set_page("people")
                window.people.search_column.setCurrentIndex(window.people.search_column.findData(city))
                window.people.select_value("تهران")
                assert window.people.filter_rule().value == "تهران"

                window._record("add")
                form = window.record_dialog
                marital_choice = form.editors[marital]
                assert isinstance(marital_choice, ComboBox)
                marital_choice.setCurrentIndex(0)
                marital_choice.setFocus()
                wheel = QWheelEvent(QPointF(5, 5), QPointF(marital_choice.mapToGlobal(QPoint(5, 5))),
                                    QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                                    Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
                QApplication.sendEvent(marital_choice, wheel)
                assert marital_choice.currentIndex() == 0 and not wheel.isAccepted()
                assert isinstance(form.editors[start], DateField)
                assert form.windowFlags() & Qt.WindowType.WindowMinMaxButtonsHint
                form.reject()
                picker = _DatePicker(window, True, today, JALALI)
                picker.kind.setCurrentIndex(1)
                assert picker.system() != JALALI
                assert picker.calendar.selectedDate() == today
                assert picker.system() == GREGORIAN
                from .workspace_smoke import smoke_workspace
                smoke_workspace(app, window, root, today)
            except Exception as error:
                result.append(error)
            else:
                result.append(True)
            app.quit()
        checks.timeout.connect(check)
        checks.start()
        QTimer.singleShot(60000, app.quit)
        app.exec()
        if not result:
            raise RuntimeError(f"Timed out at {window.page_key}: {window.analytics.status.text()}")
        if result[0] is not True:
            raise result[0]
        if output is not None:
            Path(output).write_text("Niro Desk native and offline smoke test passed.\n", encoding="utf-8")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Niro Desk")
    parser.add_argument("workbook", nargs="?", type=Path)
    parser.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--test-output", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if os.name != "nt":
        os.umask(0o077)
    app = QApplication([sys.argv[0]])
    app.setStyle("Fusion")
    app.setOrganizationName("NiroDesk")
    app.setApplicationName("Niro Desk")
    app.setWindowIcon(QIcon(str(ASSETS / "niro.png")))
    system_font = app.font()
    load_fonts()

    if options.self_test:
        # Keep this test honest even on a connected build runner.
        def block_network(event, _args):
            if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"}:
                raise RuntimeError("Unexpected network access in offline smoke test")

        sys.addaudithook(block_network)
        return _self_test(app, system_font, options.test_output)

    settings = QSettings()
    language = settings.value("language", "fa", str)
    if language not in ("fa", "en"):
        language = "fa"
    root = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
    from .recovery import RecoveryError, apply_pending_restore

    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = QLockFile(str(root / "running.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            QMessageBox.information(None, "Niro Desk", translate(language, "already_running"))
            return 0
    except OSError:
        QMessageBox.warning(None, "Niro Desk", translate(language, "permission_error"))
        return 1
    try:
        safety = apply_pending_restore(root, settings)
    except (RecoveryError, OSError, sqlite3.Error) as error:
        QMessageBox.warning(None, "Niro Desk", translate(language, "profile_restore_failed", reason=str(error)))
        return 1
    if safety:
        language = settings.value("language", language, str)
        if language not in ("fa", "en"):
            language = "fa"
        QMessageBox.information(None, "Niro Desk", translate(language, "profile_restore_done", path=str(safety)))
    colors = THEMES.get(settings.value("theme", DEFAULT_THEME, str), THEMES[DEFAULT_THEME])
    app.setStyleSheet(style(colors))
    font_key = settings.value("font", "vazir", str)
    app.setFont(interface_font(font_key if font_key in FONT_NAMES else "vazir", system_font))
    try:
        store = Store(root)
        access = Access(store)
    except (OSError, sqlite3.Error):
        QMessageBox.warning(None, "Niro Desk", translate(language, "permission_error"))
        return 1

    app.setQuitOnLastWindowClosed(False)
    account = sign_in(access, language)
    app.setQuitOnLastWindowClosed(True)
    if account is None:
        return 0

    splash = Splash(language, colors, settings.value("name", "", str))
    splash.show()
    windows = []
    def launch():
        window = Window(store, settings, system_font, options.workbook if account.controls_source else None,
                        account=account, access=access)
        windows.append(window)
        window.show()
        splash.close()

    QTimer.singleShot(675, launch)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
