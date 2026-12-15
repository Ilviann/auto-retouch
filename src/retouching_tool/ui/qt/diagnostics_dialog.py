"""Search local diagnostic events and inspect their original technical details."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
                               QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ...config import LOG_LEVELS
from ...diagnostics.history import DiagnosticQuery
from .controls import dialog_heading, primary
from .icons import icon


class DiagnosticsDialog(QDialog):
    def __init__(self, parent, application, show_photo, show_operation, *, job_id=""):
        super().__init__(parent)
        self.history = application.diagnostic_history
        self.export_diagnostics = application.export_diagnostics
        self.show_photo = show_photo
        self.show_operation = show_operation
        self.setWindowTitle("Diagnostics")
        self.resize(880, 640)
        layout = QVBoxLayout(self)
        layout.addLayout(dialog_heading("pulse", "Event history"))
        self.filters = QWidget()
        filters = QGridLayout(self.filters)
        filters.setContentsMargins(0, 0, 0, 0)
        self.text = QLineEdit(placeholderText="Message, code, or details", objectName="diagnosticSearch")
        self.severity = QComboBox(objectName="diagnosticSeverity")
        self.severity.addItem("All levels", LOG_LEVELS[0])
        for severity in LOG_LEVELS[1:]:
            self.severity.addItem(severity.title(), severity)
        self.severity.setCurrentIndex(self.severity.findData("WARNING") if job_id else 0)
        self.job_id = QLineEdit(job_id, placeholderText="Any job", objectName="diagnosticJobId")
        self.image_id = QLineEdit(placeholderText="Any photo", objectName="diagnosticImageId")
        self.stage_id = QLineEdit(placeholderText="Any operation", objectName="diagnosticStageId")
        for row, column, title, field in ((0, 0, "Search", self.text), (0, 2, "Minimum severity", self.severity),
                                          (1, 0, "Job ID", self.job_id), (1, 2, "Photo ID", self.image_id),
                                          (1, 4, "Stage ID", self.stage_id)):
            label = QLabel(title)
            label.setBuddy(field)
            filters.addWidget(label, row, column)
            filters.addWidget(field, row, column + 1)
        search = QPushButton("Search / Refresh", objectName="refreshDiagnostics", default=True)
        primary(search, "refresh")
        search.clicked.connect(self._search)
        filters.addWidget(search, 0, 5)
        layout.addWidget(self.filters)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, 4, objectName="diagnosticEvents")
        self.table.setHorizontalHeaderLabels(("Local time", "Severity", "Event code", "Message"))
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._select_event)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        splitter.addWidget(self.table)
        self.details = QPlainTextEdit(readOnly=True, objectName="diagnosticDetails",
                                      accessibleName="Technical details for the selected event")
        splitter.addWidget(self.details)
        splitter.setSizes([280, 220])
        layout.addWidget(splitter, 1)

        self.status = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText, objectName="diagnosticStatus")
        self.feedback = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        layout.addWidget(self.feedback)
        actions = QHBoxLayout()
        self.copy = QPushButton("Copy details", objectName="copyDiagnosticDetails")
        self.copy.clicked.connect(lambda: QApplication.clipboard().setText(self.details.toPlainText()))
        self.photo = QPushButton("Show photo", objectName="showDiagnosticPhoto")
        self.photo.clicked.connect(lambda: self._reveal(self.show_photo, "The photo is outside the current grid or selected job."))
        self.operation = QPushButton("Show operation", objectName="showDiagnosticOperation")
        self.operation.clicked.connect(lambda: self._reveal(self.show_operation, "The operation is outside the current pipeline."))
        self.open_folder = QPushButton(icon("folder"), "Open log folder", objectName="openDiagnosticFolder")
        self.open_folder.setEnabled(False)
        self.open_folder.clicked.connect(self._open_folder)
        self.export = QPushButton(icon("save"), "Export report…", objectName="exportDiagnostics")
        self.export.setToolTip("Save a redacted ZIP of available job or session evidence. Search filters only affect the table.")
        self.export.clicked.connect(self._export)
        for button in (self.copy, self.photo, self.operation, self.open_folder, self.export):
            button.setAutoDefault(False)
            actions.addWidget(button)
        actions.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        actions.addWidget(buttons)
        layout.addLayout(actions)

        self.events = ()
        self.directory = None
        self.pending = None
        self.cancelled = Event()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="diagnostic-history")
        self.timer = QTimer(self, interval=50)
        self.timer.timeout.connect(self._finish_pending)
        self.finished.connect(self._stop)
        self._search()

    def _search(self):
        if self.pending is not None:
            return
        query = DiagnosticQuery(self.text.text(), self.severity.currentData(), self.job_id.text(),
                                self.image_id.text(), self.stage_id.text())
        self.events = ()
        self.table.setRowCount(0)
        self._select_event()
        self.status.setText("Searching retained logs…")
        self._submit(self._finish_search, self.history.search, query)

    def _submit(self, finish, command, *args, **kwargs):
        self.filters.setEnabled(False)
        self.export.setEnabled(False)
        self.finish = finish
        self.pending = self.executor.submit(command, *args, cancelled=self.cancelled.is_set, **kwargs)
        self.timer.start()

    def _finish_pending(self):
        if not self.pending.done():
            return
        self.timer.stop()
        future, self.pending = self.pending, None
        self.filters.setEnabled(True)
        self.export.setEnabled(True)
        self.finish(future)

    def _finish_search(self, future):
        try:
            result = future.result()
        except Exception as exc:
            self.history.diagnostics.emit("DIAGNOSTIC_SEARCH_FAILED", "Could not search retained diagnostics.",
                                          level="ERROR", component="diagnostics", exc_info=True,
                                          job_id=self.job_id.text() or None, image_id=self.image_id.text() or None,
                                          stage_instance_id=self.stage_id.text() or None)
            self.status.setText(f"DIAGNOSTIC_SEARCH_FAILED · {exc}")
            return

        self.directory = result.directory
        self.open_folder.setEnabled(True)
        self.events = result.events
        self.table.setRowCount(len(self.events))
        for row, event in enumerate(self.events):
            timestamp = event.timestamp.astimezone().isoformat(sep=" ", timespec="milliseconds")
            for column, value in enumerate((timestamp, event.severity, event.code, event.message)):
                self.table.setItem(row, column, QTableWidgetItem(value))
        if self.events:
            self.table.selectRow(0)
        match_text = f"{len(self.events)} matching events" if self.events else "No matching events in available logs."
        if result.has_more:
            match_text = f"Showing the latest {len(self.events)} matches. Refine the filters for older events."
        messages = [match_text]
        if result.skipped_files or result.invalid_records:
            messages.append(f"Some history could not be read ({result.skipped_files} files or folders, "
                            f"{result.invalid_records} invalid records).")
        if result.storage_warning:
            messages.append(result.storage_warning)
        self.status.setText("\n".join(messages))

    def _export(self):
        job_id = self.job_id.text().strip()
        scope = "job" if job_id else "session"
        filename, _ = QFileDialog.getSaveFileName(
            self, f"Export {scope} diagnostics", f"Auto ReTouch {scope} diagnostics.zip", "ZIP archive (*.zip)",
            options=QFileDialog.Option.DontConfirmOverwrite)
        if filename:
            path = Path(filename).absolute()
            if not path.suffix:
                path = path.with_suffix(".zip")
            self.feedback.setText(f"Writing the {scope} report…")
            self._submit(self._finish_export, self.export_diagnostics, path, job_id=job_id)

    def _finish_export(self, future):
        try:
            result = future.result()
        except Exception as exc:
            self.feedback.setText(f"{getattr(exc, 'code', 'DIAGNOSTIC_REPORT_FAILED')} · {exc}")
        else:
            if result is not None:
                self.feedback.setText(f"Saved {result.path}\n{result.event_count} events · {', '.join(result.members)}\n"
                                      "Review README.txt for coverage and inspect the report before sharing.")

    def _selected_event(self):
        row = self.table.currentRow()
        return self.events[row] if 0 <= row < len(self.events) and self.table.selectedItems() else None

    def _select_event(self):
        event = self._selected_event()
        self.details.setPlainText(event.details if event else "")
        self.copy.setEnabled(event is not None)
        self.photo.setEnabled(bool(event and event.image_id))
        self.operation.setEnabled(bool(event and event.stage_id))
        self.feedback.clear()

    def _reveal(self, show, unavailable):
        event = self._selected_event()
        if event and show(event):
            self.accept()
        else:
            self.feedback.setText(unavailable)

    def _open_folder(self):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.directory))):
            message = f"Could not open {self.directory}. Check the Logs folder in Settings."
            self.history.diagnostics.emit("DIAGNOSTIC_FOLDER_OPEN_FAILED", message, level="WARNING",
                                          component="desktop", log_path=self.directory, job_id=self.job_id.text() or None)
            self.feedback.setText(message)

    def _stop(self):
        self.timer.stop()
        self.cancelled.set()
        self.executor.shutdown(wait=False, cancel_futures=True)
