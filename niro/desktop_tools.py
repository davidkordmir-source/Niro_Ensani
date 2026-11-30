"""Start the native workbook wizard and report viewer with private process pipes."""

from pathlib import Path
import sys

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment


_ROOT = Path(__file__).resolve().parent.parent
_TOOLS = {
    "workbook": _ROOT / "niro" / "workbook_wizard.py",
    "report": _ROOT / "report_viewer" / "preview.py",
}


class DesktopTools(QObject):
    def __init__(self, parent):
        super().__init__(parent)
        self.processes = {}

    def active(self, name):
        return name in self.processes

    def launch(self, name, payload, done):
        if self.active(name):
            return False
        process = QProcess(self)
        self.processes[name] = process
        program = Path(sys.executable)
        if program.name.casefold() == "pythonw.exe":
            program = program.with_name("python.exe")
        process.setProgram(str(program))
        process.setArguments(["-I", "-B", str(_TOOLS[name])])
        environment = QProcessEnvironment.systemEnvironment()
        for key in ("QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH", "QT_API"):
            environment.remove(key)
        process.setProcessEnvironment(environment)

        def started():
            process.write(payload)
            process.closeWriteChannel()

        def finished(ok):
            if self.processes.get(name) is process:
                del self.processes[name]
                reply = bytes(process.readAllStandardOutput())
                done(ok, reply)
                process.deleteLater()

        process.started.connect(started)
        process.finished.connect(lambda code, status: finished(code == 0 and status == QProcess.ExitStatus.NormalExit))
        process.errorOccurred.connect(lambda error: finished(False) if error == QProcess.ProcessError.FailedToStart else None)
        process.start()
        return True

    def close(self):
        processes = tuple(self.processes.values())
        self.processes.clear()
        for process in processes:
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()
                process.waitForFinished(200)
            process.deleteLater()
