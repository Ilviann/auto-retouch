"""An inventory of every model used by the installed operation catalog."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QLayout, QProgressBar,
                               QPushButton, QScrollArea, QVBoxLayout, QWidget)

from ...errors import RetouchingError
from .controls import dialog_heading, license_badge
from .icons import icon


def _text(value=""):
    return QLabel(value, wordWrap=True, textFormat=Qt.TextFormat.PlainText,
                  textInteractionFlags=Qt.TextInteractionFlag.TextSelectableByMouse)


class ModelRow(QFrame):
    def __init__(self, dialog, item):
        super().__init__(objectName="modelRow")
        self.dialog = dialog
        self.item = item
        model = item.model
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(4)
        title = _text(" · ".join(item.operations))
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        heading = QHBoxLayout()
        heading.addWidget(title, 1)
        if model.license_warning:
            heading.addWidget(license_badge(model.license_warning))
        self.action = QPushButton("Download", objectName="download-" + model.ref, autoDefault=False)
        self.action.clicked.connect(lambda: dialog.request(model.ref))
        self.details = QPushButton("Details", checkable=True, autoDefault=False)
        for button in (self.action, self.details):
            button.setMinimumHeight(button.fontMetrics().height() + 12)
        heading.addWidget(self.details)
        heading.addWidget(self.action)
        layout.addLayout(heading)
        self.message = _text()
        self.message.setObjectName("hint")
        self.message.setMinimumHeight(self.message.fontMetrics().height() + 2)
        layout.addWidget(self.message)
        self.progress = QProgressBar(accessibleName=f"Downloading {model.ref}")
        layout.addWidget(self.progress)
        self.progress.hide()
        details = QWidget()
        body = QVBoxLayout(details)
        body.setContentsMargins(0, 0, 0, 0)
        body.addWidget(_text(f"Version · {model.version}"))
        body.addWidget(_text(model.commercial_use_evidence))
        for file in model.files:
            path = str(dialog.editor.checkpoints / file.relative_path)
            line = QHBoxLayout()
            line.addWidget(_text(path), 1)
            copy = QPushButton("Copy path", autoDefault=False)
            copy.clicked.connect(lambda checked=False, value=path: QApplication.clipboard().setText(value))
            line.addWidget(copy)
            body.addLayout(line)
        publisher = QPushButton("Open publisher page", autoDefault=False)
        publisher.clicked.connect(lambda: dialog.open_page(model))
        body.addWidget(publisher, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(details)
        self.details.toggled.connect(details.setVisible)
        details.hide()
        self.update_status(item)

    def update_status(self, item, message=""):
        self.item = item
        self.progress.hide()
        self.action.setEnabled(item.downloadable)
        self.action.setIcon(icon("save" if item.downloadable else "about" if item.issues else "ready"))
        self.action.setText("Download" if item.downloadable else "Check files" if item.issues else "Installed")
        if not item.issues:
            status = "Verified"
        elif item.downloadable:
            size = sum(f.size_bytes for f in item.missing) / 1048576
            count = len(item.model.files)
            status = f"Missing {len(item.missing)} of {count} {'file' if count == 1 else 'files'} · {size:.2f} MiB"
        else:
            status = "Check model files · " + " ".join(i.message for i in item.issues)
        self.message.setText(f"{item.model.ref} · {message or status}")
        self.message.setToolTip("\n".join(i.message for i in item.issues))

    def show_progress(self, progress):
        self.progress.setRange(0, progress.total)
        self.progress.setValue(progress.received)
        self.progress.show()
        label = "Verifying" if progress.received == progress.total else "Downloading"
        self.message.setText(f"{label} {progress.filename} · {progress.received / 1048576:.2f} / "
                             f"{progress.total / 1048576:.2f} MiB")


class ModelsDialog(QDialog):
    refreshed = Signal()

    def __init__(self, parent, application):
        super().__init__(parent, windowTitle="AI models", objectName="modelsDialog")
        screen = self.screen().availableGeometry()
        self.resize(min(740, screen.width() - 32), min(680, screen.height() - 56))
        self.library = application.model_library
        self.editor = application.pipeline_service
        self.rows = {}
        self.queue = deque()
        self.latest = deque(maxlen=1)
        self.cancel = Event()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="model-library")
        self.pending = self.active = None
        self.closing = False
        layout = QVBoxLayout(self)
        layout.addLayout(dialog_heading("models", "AI models"))
        layout.addWidget(_text(f"Model folder · {self.editor.checkpoints}"))
        layout.addWidget(_text("Downloads come from the publisher. After installation, enable the operation on its card."))
        scroll = QScrollArea(widgetResizable=True, frameShape=QFrame.Shape.NoFrame)
        content = QWidget()
        self.listing = QVBoxLayout(content)
        self.listing.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.listing.setContentsMargins(0, 0, 4, 0)
        self.listing.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        self.status = _text()
        buttons = QHBoxLayout()
        buttons.addWidget(self.status, 1)
        self.check = QPushButton(icon("refresh"), "Recheck all", autoDefault=False)
        self.check.clicked.connect(self.recheck)
        buttons.addWidget(self.check)
        self.close_button = QPushButton("Close", autoDefault=False)
        self.close_button.clicked.connect(self.reject)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        self.timer = QTimer(self, interval=75)
        self.timer.timeout.connect(self._tick)
        self.finished.connect(lambda: self.executor.shutdown(wait=False, cancel_futures=True))
        self.recheck()

    def open_page(self, model):
        if not QDesktopServices.openUrl(QUrl(model.publisher_url)):
            self.status.setText(f"Could not open {model.publisher_url}")
            self.editor.diagnostics.emit("MODEL_PAGE_FAILED", self.status.text(), level="WARNING",
                                         component="models", model_ref=model.ref)

    def recheck(self):
        self.check.setEnabled(False)
        for row in self.rows.values():
            row.action.setEnabled(False)
        self.status.setText("Checking installed models…")
        self.pending = self.executor.submit(self._inspect)
        self.timer.start()

    def _inspect(self):
        items = self.library.inventory()
        self.editor.refresh_availability()
        return items

    def request(self, ref):
        row = self.rows[ref]
        if self.active == ref:
            self.cancel.set()
            row.action.setEnabled(False)
            row.message.setText("Canceling…")
        elif ref in self.queue:
            self.queue.remove(ref)
            row.update_status(row.item)
        else:
            self.queue.append(ref)
            row.action.setText("Cancel")
            row.message.setText("Queued")
            self._next()

    def _next(self):
        if self.pending is not None:
            return
        if self.closing:
            super().reject()
        elif self.queue:
            self.active = self.queue.popleft()
            row = self.rows[self.active]
            row.message.setText("Connecting to publisher…")
            self.status.setText("Downloading · other models can be queued")
            self.check.setEnabled(False)
            self.cancel.clear()
            self.latest.clear()
            self.pending = self.executor.submit(self._download, self.active)
            self.timer.start()
        else:
            self.check.setEnabled(True)
            self.timer.stop()
            count = sum(not row.item.issues for row in self.rows.values())
            self.status.setText(f"{count} of {len(self.rows)} models verified")

    def _download(self, ref):
        result = self.library.download(ref, self.latest.append, self.cancel)
        self.editor.refresh_availability()
        return result

    def _tick(self):
        if self.active and self.latest and not self.cancel.is_set():
            self.rows[self.active].show_progress(self.latest.pop())
        if not self.pending.done():
            return
        task, self.pending = self.pending, None
        ref, self.active = self.active, None
        try:
            result = task.result()
        except Exception as exc:
            if not isinstance(exc, RetouchingError):
                self.editor.diagnostics.emit("MODEL_LIBRARY_COMMAND_FAILED", str(exc), component="models",
                                             level="ERROR", model_ref=ref, exc_info=True)
            if ref:
                row = self.rows[ref]
                row.update_status(row.item, str(exc))
            else:
                self.status.setText(f"Could not check models. {exc}")
                self.timer.stop()
                self.check.setEnabled(True)
                if self.closing:
                    super().reject()
                return
        else:
            for item in (result,) if ref else result:
                key = item.model.ref
                if key in self.rows:
                    self.rows[key].update_status(item)
                else:
                    self.rows[key] = ModelRow(self, item)
                    self.listing.addWidget(self.rows[key])
            self.refreshed.emit()
        self._next()

    def reject(self):
        if self.pending is not None:
            self.closing = True
            self.queue.clear()
            self.cancel.set()
            self.setEnabled(False)
            self.status.setText("Finishing the current check or canceling the transfer…")
            return
        super().reject()
