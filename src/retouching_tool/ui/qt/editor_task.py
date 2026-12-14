"""Run a serialized editor command away from the GUI, without exposing intermediate state."""

from concurrent.futures import ThreadPoolExecutor, wait

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QVBoxLayout


class ValidationProgress(QDialog):
    def reject(self):
        # The command must finish its atomic state write before editing resumes.
        return


def editor_command(parent, action, *args, **kwargs):
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="pipeline-validation") as executor:
        future = executor.submit(action, *args, **kwargs)
        # Keep small edits free of dialog flashes. Slow checkpoint reads get a responsive modal.
        if wait((future,), timeout=.035).not_done:
            dialog = ValidationProgress(parent, windowTitle="Checking pipeline")
            layout = QVBoxLayout(dialog)
            layout.addWidget(QLabel("Checking operations and model files…"))
            layout.addWidget(QProgressBar(minimum=0, maximum=0))
            timer = QTimer(dialog, interval=25)
            timer.timeout.connect(lambda: dialog.accept() if future.done() else None)
            timer.start()
            dialog.exec()
            timer.stop()
            dialog.deleteLater()
        return future.result()
