"""Create a synthetic profile in an actual v3.5.1 checkout, reopen and restore in Ultra.

Run from the Ultra checkout with Python and installed project dependencies:
    python tests/upgrade_check.py /path/to/niro-v3.5.1
"""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

OLD = """
import os
from pathlib import Path
from niro import __version__
from niro.access import Access, Account
from niro.bank import PersonnelBank
from niro.office import OfficeStore, roster, Entry
from niro.recovery import make_backup
from niro.state import Store, namespace
from niro.tasks import TaskStore, TaskSource
from niro.workbook import make_template, read_workbook

assert __version__ == '3.5.1'
folder = Path(os.environ["NIRO_TEST_ROOT"])
store = Store(folder / "profile")
owner = Access(store).save(Account(), "Fixture", os.environ["NIRO_TEST_PASS"], "admin", True, True)
book = folder / "test.xlsx"
make_template(book)
loaded = store.view(read_workbook(book))
store.change(loaded, "add", None, {"نام": "آزمایشی", "کد پرسنلی": "0101"}, actor=owner.name)
bank = PersonnelBank(store)
empty = bank.create_empty(owner.name)
view = bank.change(empty.snapshot, "add", None, {"نام": "نمونه", "کد پرسنلی": "0202"}, owner.name)
scope = namespace(view.snapshot)
subject = roster(view)[0].tokens[0]
entry = Entry("profile", subject, "2026-03-10", {"type": "document", "title": "Synthetic"})
OfficeStore(store).save(scope, (entry,), owner.name, "dossier_saved", attachment=b"sample")
TaskStore(store).create(owner, "Follow up", source=TaskSource("employee", scope, subject))
make_backup(store, owner, folder / "v351.nirobackup", view.snapshot, settings={"language":"fa","bank/source":"database"})
"""


def check(folder, old):
    from PySide6.QtCore import QSettings
    from niro.access import Access, Account
    from niro.bank import PersonnelBank
    from niro.office import OfficeStore
    from niro.recovery import BackupArchive, apply_pending_restore, stage_profile_restore
    from niro.state import Store, namespace
    from niro.tasks import TaskStore
    from niro.workbook import read_workbook

    secret = uuid4().hex
    environment = dict(os.environ, NIRO_TEST_ROOT=str(folder), NIRO_TEST_PASS=secret)
    environment.pop("PYTHONPATH", None)
    subprocess.run([sys.executable, "-B", "-c", OLD], cwd=old, env=environment, check=True)
    store = Store(folder / "profile")
    restored = Store(folder / "restored")
    archive = folder / "v351.nirobackup"
    with BackupArchive(archive) as backup:
        stage_profile_restore(restored, Account(), backup)
    settings = QSettings(str(folder / "settings.ini"), QSettings.Format.IniFormat)
    safety = apply_pending_restore(restored.directory, settings)
    assert settings.value("bank/source") == "database" and safety.is_file()
    with BackupArchive(safety) as verified:
        assert verified.database.is_file()
    for profile in (store, restored):
        owner = Access(profile).sign_in("Fixture", secret)
        assert owner and owner.primary
        view = PersonnelBank(profile).view()
        assert len(view.records) == 1 and "0202" in view.records[0].values
        local = profile.view(read_workbook(folder / "test.xlsx"))
        assert len(local.records) == 1 and "0101" in local.records[0].values
        scope = namespace(view.snapshot)
        office = OfficeStore(profile, account=owner)
        entry, = office.entries(scope, "profile")
        assert office.attachment(scope, entry) == b"sample"
        assert TaskStore(profile).list(owner)[0].title == "Follow up"
        assert any(row[2] == "dossier_saved" for row in profile.audit_entries(scope))


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with TemporaryDirectory() as work:
        check(Path(work), Path(sys.argv[1]).resolve())
    print("v3.5.1 direct opening and full archive recovery passed.")
