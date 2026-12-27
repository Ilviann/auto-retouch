"""Qt controls for preparing and monitoring the current batch."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from math import ceil
from pathlib import Path
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPainter, QPalette
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QGroupBox,
                              QHBoxLayout, QHeaderView, QLabel, QLayout, QLineEdit, QSizePolicy,
                              QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter,
                              QStyle, QStyleOptionFrame, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ...application.batch import ExistingOutputDecision, ExistingOutputs
from ...application.curation import PhotoSelection, comparison_label, review_report
from ...application.preview import PreviewProgress
from ...errors import PreviewCancelled, ResizeApprovalRequired, RetouchingError
from ...imaging.source import SOURCE_EXTENSIONS
from ...imaging.export_settings import FORMATS, BmpSettings, JpegSettings, JxlSettings, PngSettings, TiffSettings, encode_settings
from .controls import Choices, ToolRow, icon_button, primary, title
from .icons import IconLabel, icon
from .photo_grid import THUMBNAIL_SIZES, PhotoGrid
from .photo_review import PhotoReview
from .picture_window import PictureComparison, PictureWindow, preview_footer, tile_status
from .stage_preview_window import StagePreviewWindow, confirm_resize
from .window_size import WindowSize


def _label(name):
    label = QLabel()
    label.setObjectName(name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _button(text, name, action):
    button = QPushButton(text)
    button.setObjectName(name)
    button.clicked.connect(action)
    return button


def _row(*widgets):
    row = QHBoxLayout()
    for widget in widgets:
        row.addWidget(widget)
    return row


def _result_table():
    headers = ("Source photo", "Result", "Attempts", "Warnings", "Stages")
    table = QTableWidget(0, len(headers), objectName="jobImages")
    table.setHorizontalHeaderLabels(headers)
    table.setAlternatingRowColors(True)
    table.verticalHeader().hide()
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    header = table.horizontalHeader()
    # Measuring all rows on every cell update can stall the worker log reader.
    # Only the photo column needs to stretch. Keep the others user-adjustable.
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    for column, sample in enumerate(("Exported with warnings", *headers[2:]), 1):
        header.resizeSection(column, header.fontMetrics().horizontalAdvance(sample) + 26)
    return table


def _size(byte_count):
    value = byte_count
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:,} B" if unit == "B" else f"{value:,.1f} {unit}"
        value /= 1024


def _duration(seconds):
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02}:{seconds:02}"


def confirm_existing_outputs(parent, collisions):
    dialog = QMessageBox(parent)
    dialog.setWindowTitle("Output files already exist")
    dialog.setIcon(QMessageBox.Icon.Warning)
    dialog.setText(str(collisions))
    dialog.setInformativeText("Skip the affected photos, or overwrite the listed files with verified exports?")
    dialog.setDetailedText("\n".join(str(path) for path, _ in collisions.files))
    stop = dialog.addButton("Stop processing", QMessageBox.ButtonRole.RejectRole)
    skip = dialog.addButton("Skip existing files", QMessageBox.ButtonRole.AcceptRole)
    overwrite = dialog.addButton("Overwrite existing files", QMessageBox.ButtonRole.DestructiveRole)
    dialog.setDefaultButton(stop)
    dialog.setEscapeButton(stop)
    dialog.exec()
    if dialog.clickedButton() is skip:
        return ExistingOutputDecision("skip", collisions.files)
    if dialog.clickedButton() is overwrite:
        return ExistingOutputDecision("overwrite", collisions.files)
    return None


class FolderField(QLineEdit):
    """Keep both drive and leaf visible. Editing, selection and clipboard always use the full path."""

    def paintEvent(self, event):
        if self.hasFocus() or not self.text():
            return super().paintEvent(event)
        option = QStyleOptionFrame()
        self.initStyleOption(option)
        style = self.style()
        rect = style.subElementRect(QStyle.SubElement.SE_LineEditContents, option, self).adjusted(2, 0, -2, 0)
        label = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, rect.width())
        if label == self.text():
            return super().paintEvent(event)
        with QPainter(self) as painter:
            style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelLineEdit, option, painter, self)
            style.drawItemText(painter, rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                               option.palette, self.isEnabled(), label, QPalette.ColorRole.Text)


class ProcessingDialog(QDialog):
    def __init__(self, parent, confirm_break):
        super().__init__(parent)
        self.setWindowTitle("Processing")
        self.resize(840, 540)
        self.break_button = _button("Break", "cancelJob", confirm_break)
        self.close_button = _button("Close", "closeProcessing", self.reject)

    def confirm_discard(self):
        question = QMessageBox(self)
        question.setWindowTitle("Discard unfinished batch?")
        question.setIcon(QMessageBox.Icon.Warning)
        question.setText("Discard the remaining work, saved progress and batch report?")
        question.setInformativeText("Completed exports will be kept. To save the report first, keep the batch open "
                                    "and choose Export warnings and errors. You can skip existing files in a new batch.")
        keep = question.addButton("Keep batch open", QMessageBox.ButtonRole.RejectRole)
        discard = question.addButton("Discard batch", QMessageBox.ButtonRole.DestructiveRole)
        question.setDefaultButton(keep)
        question.setEscapeButton(keep)
        question.exec()
        return question.clickedButton() is discard

    def reject(self):
        if self.close_button.isEnabled():
            if self.parent().unfinished and not self.confirm_discard():
                return
            super().reject()
        elif self.break_button.isEnabled():
            self.break_button.click()


class BatchPanel(QWidget):
    pipeline_locked = Signal(bool)
    settings_available = Signal(bool)
    operation_preview_available = Signal(bool)
    diagnostics_requested = Signal(str)
    ready_to_close = Signal()

    def __init__(self, sources, application, pipeline):
        super().__init__()
        self.application = application
        self._sources = sources
        self._index = None
        self._indexed_sources = ()
        self._selection = None
        self._rescan = False
        self._choices_timer = QTimer(self, singleShot=True, interval=450)
        self._choices_timer.timeout.connect(self._save_choices)
        self.choices_warning = ""
        self._path_warning = ""
        self._picture_id = None
        self._return_photo = None
        self._return_view = None
        self._filtered_rows = ()
        self._stage_comparison = None
        self._navigating = False
        self.pipeline = pipeline
        self._plan = None
        self._plan_revision = 0
        self._space_check_after = None
        self._space_check = None
        self._job_id = None
        self._status = None
        self._run = None
        self._elapsed = None
        self._started_at = None
        self._initial_work = None
        self._estimated_finish = None
        self._request_sent = None
        self._poll_failed = False
        self._closing = False
        self._picture_window = None
        self._stage_preview = None
        self._preview_target = None
        self._preview_available = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="desktop-batch")
        self._task = None
        self._report = None
        self.preferences_warning = ""
        self._preferences_dirty = False

        workspace = QVBoxLayout(self)
        workspace.setContentsMargins(0, 0, 0, 0)
        workspace.setSpacing(0)
        workspace.addWidget(self._build_folders())
        splitter = QSplitter()
        splitter.setHandleWidth(4)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(pipeline)
        self.setup_scroll = QScrollArea(widgetResizable=True)
        self.setup_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.setup_scroll.setMinimumWidth(380)
        self.setup_scroll.setWidget(self._build_setup())
        splitter.addWidget(self.setup_scroll)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([392, 788])
        workspace.addWidget(splitter, 1)
        self.readiness = _label("batchReadiness")
        self.readiness.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.ready_mark = IconLabel("ready", 21)
        self._blocked_ids = ()
        self._next_issue = 0
        self.jump_issue = _button("", "jumpBlockedStage", self._jump_issue)
        self.choose_preset = _button("Choose a preset…", "choosePreset", pipeline.presets.showPopup)
        self.start = _button("Start processing", "startBatch", self._create)
        primary(self.start, "play")
        bar = QFrame(objectName="batchFooter")
        footer = QHBoxLayout(bar)
        footer.setContentsMargins(15, 10, 15, 10)
        footer.setSpacing(10)
        footer.addWidget(self.ready_mark)
        footer.addWidget(self.readiness, 1)
        footer.addWidget(self.jump_issue)
        footer.addWidget(self.choose_preset)
        footer.addWidget(self.export_toggle)
        footer.addWidget(self.start)
        workspace.addWidget(bar)
        self._restore_preferences()
        self.images.currentRowChanged.connect(self._choices_changed)
        self.images.verticalScrollBar().valueChanged.connect(self._choices_changed)
        self.images.marked.connect(self._marks_changed)
        self.images.review_requested.connect(self._review)
        self.images.dropped.connect(self._drop_sources)
        self.filter.currentIndexChanged.connect(self._filter_images)
        self.thumbnail_size.currentIndexChanged.connect(self._resize_tiles)
        self._update_export_summary()
        self._preferences_timer = QTimer(self, singleShot=True, interval=300)
        self._preferences_timer.timeout.connect(self._save_preferences)
        self.recursive.toggled.connect(self._scan)
        self.recursive.toggled.connect(self._preferences_changed)
        for signal in (self.destination.textChanged, self.mode.currentIndexChanged, self.format.currentIndexChanged,
                       self.quality.valueChanged, self.chroma.currentIndexChanged, self.progressive.toggled,
                       self.jxl_quality.valueChanged, self.jxl_lossless.toggled, self.jxl_effort.valueChanged,
                       self.png_compression.valueChanged, self.tiff_compression.currentIndexChanged, self.bmp_dpi.valueChanged):
            signal.connect(self._preferences_changed)
        for signal in (self.destination.textChanged, self.mode.currentIndexChanged, self.format.currentIndexChanged):
            signal.connect(self._invalidate_plan)
        self.refresh_pipeline()
        self._update_controls()
        self._timer = QTimer(self, interval=400)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        if self._sources:
            self._scan()

    def _build_folders(self):
        self.folders = QFrame(objectName="folders")
        outer = QVBoxLayout(self.folders)
        outer.setContentsMargins(14, 9, 14, 9)
        self.source_text = FolderField(readOnly=True, placeholderText="Select a folder or photo files",
                                       accessibleName="Source photos")
        self.source_text.setObjectName("batchSources")
        self._show_sources()
        self.source_toggle = QPushButton(icon("folder"), "Source", objectName="toggleSources", checkable=True,
                                         flat=True, accessibleName="Change sources", toolTip="Change sources…")
        self.destination = FolderField(placeholderText="Enter a destination or choose a folder",
                                       accessibleName="Output folder")
        self.destination.setObjectName("batchDestination")
        self.destination.setToolTip("Missing folders will be created when processing starts.")
        self.destination.textChanged.connect(lambda text: self.destination.setToolTip(
            (text + "\n" if text else "") + "Missing folders will be created when processing starts."))
        self.subfolder = _button("Use Exports", "sourceSubfolder", self._use_subfolder)
        self.subfolder.setAccessibleName("Use an Exports subfolder in the source folder")
        browse = icon_button("folder", "Choose output folder…", "chooseDestination", self._choose_destination)
        self.scan = _button("Rescan source folder", "scanSources", self._scan)
        self.scan.setIcon(icon("refresh"))
        row = _row(self.source_toggle, self.source_text, QLabel("Output"), self.destination,
                   browse, self.subfolder)
        row.setStretch(1, 1)
        row.setStretch(3, 1)
        row.insertSpacing(2, 12)
        outer.addLayout(row)
        self.source_options = QWidget()
        options = QHBoxLayout(self.source_options)
        options.setContentsMargins(0, 0, 0, 0)
        options.addWidget(_button("Choose folder…", "chooseSourceFolder", self._choose_folder))
        options.addWidget(_button("Choose photos…", "chooseSourceFiles", self._choose_files))
        self.recursive = QCheckBox("Include subfolders", objectName="batchRecursive")
        options.addWidget(self.recursive)
        options.addWidget(self.scan)
        options.addStretch()
        outer.addWidget(self.source_options)
        self.source_toggle.toggled.connect(self.source_options.setVisible)
        self.source_toggle.toggled.connect(lambda expanded: self.source_toggle.setToolTip(
            "Hide source options" if expanded else "Change sources…"))
        self.source_toggle.setChecked(True)
        return self.folders

    def _use_subfolder(self):
        if self._index and not self._index.recursive and len(self._index.roots) == 1:
            folder = self._index.roots[0].path / "Exports"
            self.destination.setText(str(folder))
            self.destination.setFocus()
            self.destination.setSelection(len(str(folder)) - len(folder.name), len(folder.name))

    def _drop_sources(self, paths):
        if self._task is None and self._run is None and not self._closing:
            self._set_sources(paths)

    def _build_setup(self):
        setup = QWidget()
        layout = QVBoxLayout(setup)
        layout.setContentsMargins(12, 11, 12, 6)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.source_summary = _label("batchSourceSummary")
        self.check_all = _button("Check all", "checkAllImages", partial(self._check_all, Qt.CheckState.Checked))
        self.uncheck_all = _button("Uncheck all", "uncheckAllImages", partial(self._check_all, Qt.CheckState.Unchecked))
        self.filter = QComboBox(objectName="photoFilter", accessibleName="Filter photos")
        for label, key in (("All photos", "all"), ("Included", "included"), ("Excluded", "excluded"),
                           ("Unreadable", "unreadable"), ("Conflicts", "conflicts"), ("Pinned", "pinned"),
                           ("With notes", "notes")):
            self.filter.addItem(label, key)
        self.thumbnail_size = Choices([name for name, _ in THUMBNAIL_SIZES], objectName="thumbnailSize",
                                      accessibleName="Thumbnail size")
        self.thumbnail_size.setCurrentIndex(1)
        self.thumbnail_size.setToolTip("Thumbnail size (longest side)\n" +
                                       " · ".join(f"{name} {edge} px" for name, edge in THUMBNAIL_SIZES))
        self.pin = icon_button("pin", "Pin for comparison", "pinPhoto", lambda: self.images.toggle_pin())
        self.pin.setCheckable(True)
        self.pin.setToolTip("Pin for comparison (P). Pins are independent of batch inclusion.")
        self.notes = icon_button("note", "Review photo…", "reviewPhoto", lambda: self._review(self.images.currentRow()))
        self.notes.setToolTip("Review notes for this photo (R)")
        self.notes_report = _button("Save notes…", "savePhotoReviews", self._export_notes)
        self.notes_report.setToolTip("Save the pinned list and photographer notes as a local text file")
        self.check_all.setFlat(True)
        self.uncheck_all.setFlat(True)
        self.notes_report.setFlat(True)
        self.notes_report.setIcon(icon("save"))
        heading = QWidget()
        inclusion = QWidget()
        heading.setLayout(_row(title("Photos"), self.filter, self.pin, self.notes))
        inclusion.setLayout(_row(self.check_all, self.uncheck_all))
        for group in (heading, inclusion):
            group.layout().setContentsMargins(0, 0, 0, 0)
            group.layout().setSpacing(6)
        heading.layout().addStretch()
        inclusion.layout().addStretch()
        tools = ToolRow(inclusion, self.thumbnail_size)
        tools.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        layout.addWidget(ToolRow(heading, tools, objectName="photoTools"))
        self.name_error = QPlainTextEdit(readOnly=True, objectName="sourceNameError")
        self.name_error.setAccessibleName("Duplicate source names")
        self.name_error.setMaximumHeight(84)
        self.name_error.hide()
        layout.addWidget(self.name_error)
        self.images = PhotoGrid(self.application.preview_service)
        self.images.itemChanged.connect(self._inclusion_changed)
        self.images.itemSelectionChanged.connect(self._update_controls)
        self.images.itemActivated.connect(self._view_original)
        layout.addWidget(self.images, 1)
        summary = _row(self.source_summary, self.notes_report)
        summary.setStretch(0, 1)
        layout.addLayout(summary)

        self.export_toggle = QPushButton(checkable=True, flat=True, objectName="toggleExportSettings")
        self.export_toggle.setAccessibleName("Expand or collapse batch and export settings")
        self.export = QGroupBox("Batch and export settings")
        self.export_toggle.toggled.connect(self._toggle_export)
        self.export.hide()
        form = QFormLayout(self.export)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.mode = QComboBox()
        self.mode.setObjectName("batchMode")
        self.mode.addItem("Sequential · one photo at a time", "sequential")
        self.mode.addItem("Staged · one operation at a time", "staged")
        form.addRow("Schedule", self.mode)
        self.format = QComboBox()
        self.format.setObjectName("exportFormat")
        self.format.addItems(FORMATS)
        form.addRow("Export format", self.format)

        self.quality = QSpinBox(minimum=1, maximum=95, value=JpegSettings().quality)
        self.quality.setObjectName("jpegQuality")
        self.chroma = QComboBox()
        self.chroma.setObjectName("jpegChroma")
        self.chroma.addItems(("4:4:4", "4:2:2", "4:2:0"))
        self.progressive = QCheckBox("Progressive")
        self.progressive.setObjectName("jpegProgressive")
        self.jxl_quality = QSpinBox(minimum=1, maximum=99, value=JxlSettings().quality)
        self.jxl_lossless = QCheckBox("Lossless")
        self.jxl_lossless.toggled.connect(self.jxl_quality.setDisabled)
        self.jxl_effort = QSpinBox(minimum=1, maximum=9, value=JxlSettings().effort)
        self.png_compression = QSpinBox(minimum=0, maximum=9, value=PngSettings().compression)
        self.tiff_compression = QComboBox()
        self.tiff_compression.addItems(("Deflate", "None"))
        self.bmp_dpi = QSpinBox(minimum=1, maximum=2400, value=BmpSettings().dpi, suffix=" DPI")
        first_option = form.rowCount()
        options = (
            ("JPEG", "Quality and chroma", _row(self.quality, self.chroma, self.progressive)),
            ("JPEG XL", "Quality", _row(self.jxl_quality, self.jxl_lossless)),
            ("JPEG XL", "Encoding effort", self.jxl_effort),
            ("PNG", "Compression level", self.png_compression),
            ("TIFF", "Compression", self.tiff_compression),
            ("BMP", "Print resolution", self.bmp_dpi),
            ("BMP", "", QLabel("24-bit RGB. EXIF and other photo metadata are omitted.", wordWrap=True)),
        )
        for _, label, control in options:
            form.addRow(label, control)

        def show_options(fmt):
            for row, (name, _, _) in enumerate(options, first_option):
                form.setRowVisible(row, name == fmt)

        show_options(self.format.currentText())
        self.format.currentTextChanged.connect(show_options)
        layout.insertWidget(1, self.export)

        self.pipeline_summary = _label("batchPipelineSummary")
        self.space = _label("batchSpace")
        self.setup_message = _label("batchSetupMessage")
        self.setup_message.setMinimumHeight(0)
        form.addRow(self.pipeline_summary)
        form.addRow(self.space)
        self.blocker = _label("batchBlocker")
        self.blocker.hide()
        layout.addWidget(self.blocker)
        layout.addWidget(self.setup_message)
        self._build_monitor()
        return setup

    def _toggle_export(self, expanded):
        self.export.setVisible(expanded)
        self.export_toggle.setIcon(icon("collapse" if expanded else "expand"))
        self.blocker.setVisible(bool(self._path_warning) and not expanded)
        self.setup_scroll.verticalScrollBar().setValue(0)

    def _build_monitor(self):
        self.monitor = monitor = ProcessingDialog(self, self._confirm_break)
        WindowSize(monitor, "processing", self.application)
        monitor.finished.connect(self._monitor_closed)
        layout = QVBoxLayout(monitor)
        self.refresh = _button("Refresh", "refreshJob", self._refresh)
        self.resume = _button("Continue", "resumeJob", self._start)
        self.pause = _button("Pause", "pauseJob", partial(self._request, "pause"))
        self.cancel = monitor.break_button
        self.refresh.setIcon(icon("refresh"))
        self.pause.setIcon(icon("pause"))
        self.cancel.setIcon(icon("stop"))
        primary(self.resume, "play")
        self.job_heading = title("No job selected.")
        self.job_heading.setObjectName("jobHeading")
        self.job_heading.setWordWrap(True)
        self.job_heading.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.job_diagnostics = _button("Job diagnostics…", "openJobDiagnostics",
                                       lambda: self.diagnostics_requested.emit(self._job_id))
        self.export_issues = _button("Export warnings and errors…", "exportJobIssues", self._export_issues)
        details = QPushButton("Details", checkable=True, objectName="showBatchDetails")
        heading = _row(self.job_heading, details, self.job_diagnostics, self.export_issues)
        heading.setStretch(0, 1)
        layout.addLayout(heading)
        self.job_metadata = _label("jobMetadata")
        self.job_metadata.hide()
        details.toggled.connect(self.job_metadata.setVisible)
        self.job_activity = _label("currentOperation")
        self.job_activity.hide()
        self.job_counts = _label("jobCounts")
        self.job_timing = _label("jobTiming")
        self.job_timing.setToolTip("Elapsed counts active processing time observed for this job in this window. "
                                   "The estimate uses progress since the worker last started.")
        self.worker_warning = _label("jobWorkerWarning")
        self.job_message = _label("jobMessage")
        self.job_progress = QProgressBar()
        self.job_progress.setObjectName("jobProgress")
        self.job_progress.hide()
        for widget in (self.job_activity, self.job_counts, self.job_progress, self.job_timing, self.job_metadata,
                       self.worker_warning, self.job_message):
            layout.addWidget(widget)
        self.result_filter = "all"
        self.result_buttons = {}
        filters = QHBoxLayout()
        filters.setSpacing(0)
        for key, caption, edge in (("all", "All photos", "first"), ("failed", "Failed", "middle"),
                                   ("warnings", "With warnings", "last")):
            button = QPushButton(caption, checkable=True, autoDefault=False)
            button.setProperty("segment", edge)
            button.clicked.connect(lambda _, value=key: self._filter_results(value))
            self.result_buttons[key] = button
            filters.addWidget(button)
        self.result_buttons["all"].setChecked(True)
        filters.addSpacing(8)
        self.causes = QComboBox(objectName="issueGroups", accessibleName="Filter photos by cause")
        self.causes.setMinimumContentsLength(12)
        self.causes.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.causes.hide()
        self.causes.currentIndexChanged.connect(self._select_cause)
        self._issue_groups = ()
        filters.addWidget(self.causes, 1)
        filters.addSpacing(8)
        self.open_destination = _button("Open destination folder", "openDestination", self._open_destination)
        filters.addWidget(self.open_destination)
        layout.addLayout(filters)
        self.results = _result_table()
        self.results.cellActivated.connect(self._result_details)
        self.results.itemSelectionChanged.connect(self._update_result_actions)
        self.results.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        layout.addWidget(self.results, 1)
        self.inspect_result = _button("Photo details…", "resultDetails", self._result_details)
        self.compare_result = _button("Compare export…", "compareExport", self._compare_export)
        self.retry_failed = _button("Select failed photos for a new batch", "selectFailed", self._reselect_failed)
        self.retry_failed.setToolTip("Change only the inclusion checkboxes. Save the batch report before closing.")
        actions = _row(self.inspect_result, self.compare_result)
        actions.addStretch()
        actions.addWidget(self.retry_failed)
        layout.addLayout(actions)
        layout.addLayout(_row(self.refresh, self.pause, self.resume, self.cancel, monitor.close_button))
        for button in monitor.findChildren(QPushButton):
            button.setAutoDefault(False)

    def _update_result_actions(self):
        image = self._selected_result()
        self.inspect_result.setEnabled(image is not None)
        self.compare_result.setEnabled(bool(image and image.status == "completed" and self._status.terminal
                                            and not self._task and not self._run and not self._closing))
        self.retry_failed.setVisible(bool(self._status and self._status.terminal and
                                           any(item.status == "failed" for item in self._status.images)))
        self.retry_failed.setEnabled(not self._task and not self._run and not self._closing)

    def _selected_result(self):
        row = self.results.currentRow()
        if self._status and 0 <= row < len(self._status.images) and not self.results.isRowHidden(row):
            return self._status.images[row]
        return None

    @staticmethod
    def _outcome(image):
        if image.status == "completed":
            return "Exported with warnings" if image.warnings else "Exported"
        return image.status.replace("_", " ").capitalize()

    def _result_details(self, *_):
        image = self._selected_result()
        if image:
            self._inspect_result(image)

    def _inspect_result(self, image):
        matches = self.images.findItems(image.source.name, Qt.MatchFlag.MatchExactly)
        icon = next((item.icon() for item in matches if item.data(Qt.ItemDataRole.UserRole) == image.image_id), None)
        details = [str(image.source), f"Output: {image.output}", f"Status: {self._outcome(image)}",
                   f"Attempts: {image.attempts} · Warnings: {image.warnings}", image.code or "", image.message or ""]
        issues = self.application.job_service.current_issues
        if issues:
            for group in issues.groups(image.image_id):
                details.append(f"{group.severity} · {group.code} · {self._stage_title(group.stage_id)}")
                details.append(group.example)
        self._inspect_job_detail("Batch photo", "\n".join(filter(None, details)), icon)

    def _compare_export(self):
        image = self._selected_result()
        if not image or image.status != "completed" or not self._status.terminal:
            return
        job_id = self._job_id
        def compare():
            pair = self.application.job_service.verified_export(job_id, image.image_id)
            return self.application.preview_service.exported_pair(job_id, *pair, uuid4().hex)
        self.job_message.setText(f"Verifying and opening {image.output.name}…")
        self._submit("compare", compare)

    def _show_export(self, preview):
        dialog = QDialog(self.monitor, windowTitle=preview.title, objectName="verifiedExport")
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        comparison = PictureComparison("Source", "Verified export")
        comparison.display(preview)
        layout.addWidget(comparison, 1)
        actions = preview_footer(layout)
        actions.addWidget(comparison.info, 1)
        actions.addWidget(_button("Back to batch", "backToBatch", dialog.accept))
        dialog.finished.connect(comparison.clear)
        dialog.finished.connect(dialog.deleteLater)
        dialog.resize(970, 680)
        dialog.open()

    def _reselect_failed(self):
        if not self._status or not self._status.terminal or self._index is None:
            return
        failed = {item.image_id for item in self._status.images if item.status == "failed"}
        if not failed or not failed.issubset({image.image_id for image in self._index.images}):
            self.job_message.setText("Cannot match these failures to the current source scan.")
            return
        self.filter.setCurrentIndex(0)
        first = None
        with QSignalBlocker(self.images):
            for row, image in enumerate(self._index.images):
                include = image.image_id in failed
                self.images.item(row).setCheckState(Qt.CheckState.Checked if include else Qt.CheckState.Unchecked)
                if include and first is None:
                    first = row
        self._select_grid_photo(first)
        self._inclusion_changed()
        self._save_choices()
        count = len(failed)
        self.job_message.setText(f"Selected {count} failed {'photo' if count == 1 else 'photos'}. "
                                 "Save the report if needed, then close "
                                 "this batch and review the selection before starting again.")

    def _stage_title(self, stage_id):
        if self._status:
            for number, stage in enumerate(self._status.stages, 1):
                if stage.id == stage_id:
                    descriptor = self.application.pipeline_service.registry.descriptor(stage.operation, stage.operation_version)
                    return f"#{number} {descriptor.title}"
        return "Batch"

    def _refresh_causes(self):
        issues = self.application.job_service.current_issues
        groups = issues.groups() if issues else ()
        if groups == self._issue_groups:
            return
        self._issue_groups = groups
        old = self.causes.currentIndex()
        with QSignalBlocker(self.causes):
            self.causes.clear()
            self.causes.addItem("All causes")
            for group in groups:
                count = len(group.image_ids)
                title = f"{group.code} · {count} {'photo' if count == 1 else 'photos'} · {self._stage_title(group.stage_id)}"
                self.causes.addItem(title)
                self.causes.setItemData(self.causes.count() - 1, title + "\n" + group.example, Qt.ItemDataRole.ToolTipRole)
            self.causes.setCurrentIndex(old if 0 < old <= len(groups) else 0)
        self.causes.setVisible(bool(groups))
        if self.result_filter == "cause" and self._status and self.results.rowCount() == len(self._status.images):
            self._select_cause()
        if issues and issues.truncated:
            self.worker_warning.setText("Cause list limited. Export the report to see all events.")

    def _select_cause(self):
        self._filter_results("cause" if self.causes.currentIndex() > 0 else "all")

    def _filter_results(self, value):
        self.result_filter = value
        if value != "cause":
            with QSignalBlocker(self.causes):
                self.causes.setCurrentIndex(0)
        for key, button in self.result_buttons.items():
            button.setChecked(key == value)
        if self._status:
            for row, image in enumerate(self._status.images):
                hidden = (value == "failed" and image.status != "failed") or (value == "warnings" and not image.warnings)
                if value == "cause" and self.causes.currentIndex() > 0:
                    hidden = image.image_id not in self._issue_groups[self.causes.currentIndex() - 1].image_ids
                self.results.setRowHidden(row, hidden)
        self._update_result_actions()

    def _open_destination(self):
        destination = self._status.destination
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(destination))):
            message = f"Cannot open {destination}. Check that the folder is accessible."
            self.job_message.setText(message)
            self.application.diagnostics.emit("OUTPUT_FOLDER_OPEN_FAILED", message, component="desktop",
                                              level="WARNING", job_id=self._job_id, destination=destination)

    def _inspect_job_detail(self, title, details, icon=None):
        dialog = QDialog(self.monitor)
        dialog.setWindowTitle(title)
        layout = QVBoxLayout(dialog)
        if icon is not None:
            thumbnail = QLabel()
            thumbnail.setPixmap(icon.pixmap(self.images.iconSize()))
            layout.addWidget(thumbnail)
        text = QPlainTextEdit(readOnly=True)
        text.setPlainText(details)
        layout.addWidget(text)
        back = QPushButton("Back to batch")
        back.clicked.connect(dialog.accept)
        layout.addWidget(back)
        dialog.resize(500, 320)
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()

    def inspect_job_operation(self, event):
        if self._status is None or self._status.job_id != event.job_id:
            return False
        for stage in self._status.stages:
            if stage.id == event.stage_id:
                descriptor = self.application.pipeline_service.registry.descriptor(stage.operation, stage.operation_version)
                details = [f"{descriptor.title} · v{descriptor.version}", f"Pipeline: {self._status.pipeline_name}",
                           f"Stage: {stage.id}", "Enabled" if stage.enabled else "Off"]
                values = dict(stage.parameters)
                details.extend(f"{param.label}: {values[param.name]}" for param in descriptor.editable_parameters
                               if param.name in values)
                self._inspect_job_detail("Batch operation", "\n".join(details))
                return True
        return False

    @property
    def unfinished(self):
        return bool(self._job_id and (self._status is None or not self._status.terminal))

    def _monitor_closed(self):
        if self.application.job_service.current_issues is not None and self._task is None:
            self._discard()
            if not self._closing:
                self._invalidate_plan()

    def _discard(self):
        self._submit("discard", self.application.job_service.discard_current)

    def _export_issues(self):
        filename, _ = QFileDialog.getSaveFileName(self.monitor, "Export warnings and errors",
            "Auto ReTouch batch report.txt", "Text files (*.txt)", options=QFileDialog.Option.DontConfirmOverwrite)
        if not filename:
            return
        path = Path(filename)
        if not path.suffix:
            path = path.with_suffix(".txt")
        issues = self.application.job_service.current_issues
        self._report = (path, self._executor.submit(issues.export, path, self._status.images if self._status else ()))
        self.job_message.setText("Writing batch report…")
        self._update_controls()

    def _show_sources(self):
        self.source_text.setText("; ".join(map(str, self._sources)))
        self.source_text.end(False)
        self.source_text.setToolTip("\n".join(map(str, self._sources)))

    def _set_sources(self, paths):
        self._sources = tuple(map(Path, paths))
        self._show_sources()
        self._scan()

    def _choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Choose source folder")
        if path:
            self._set_sources((path,))

    def _choose_files(self):
        patterns = " ".join(f"*{suffix}" for suffix in SOURCE_EXTENSIONS)
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose source photos", filter=f"Photos ({patterns})")
        if paths:
            self._set_sources(paths)

    def _choose_destination(self):
        initial_folder = self.destination.text().strip()
        if not initial_folder and self._sources:
            source = self._sources[0]
            initial_folder = str(source.parent if source.is_file() else source)
        path = QFileDialog.getExistingDirectory(self, "Choose destination folder", initial_folder)
        if path:
            if path == self.destination.text():
                self._invalidate_plan()
            else:
                self.destination.setText(path)

    def _invalidate_index(self):
        self._index = None
        self._selection = None
        with QSignalBlocker(self.filter):
            self.filter.setCurrentIndex(0)
        self.name_error.hide()
        self.images.set_index(None)
        self._invalidate_plan()

    def _invalidate_plan(self):
        self._plan = None
        self._plan_revision += 1
        can_check = (self._index is not None and not self._index.name_conflicts
                     and self.destination.text().strip() and self._selected_ids())
        self._space_check_after = monotonic() + 0.3 if can_check else None
        self.setup_message.clear()
        self._path_warning = ""
        self._show_estimate()
        if can_check:
            self.space.setText(f"{self.space.text()}\nChecking paths and disk space…")
        self._update_controls()

    def _selected_ids(self):
        if self._index is None:
            return ()
        return tuple(image.image_id for row, image in enumerate(self._index.images)
                     if self.images.item(row).checkState() == Qt.CheckState.Checked)

    def _choices_changed(self):
        if self._selection and not self._closing:
            self._choices_timer.start()

    def _save_choices(self):
        self._choices_timer.stop()
        if not self._selection:
            return
        saved = self._selection.capture(self.images.choices(), self.images.currentRow(),
                                        self.images.verticalScrollBar().value())
        try:
            self.application.state.update(curation={self._selection.scope: saved})
        except (OSError, RetouchingError) as exc:
            self._choice_error(exc, "save")
        else:
            self.choices_warning = ""

    def _choice_error(self, exc, action):
        self.choices_warning = f"Could not {action} photo choices. Check the selection. {exc}"
        self.application.diagnostics.emit("PHOTO_CHOICES_FAILED", self.choices_warning, component="desktop",
            action=action, level="WARNING", exc_info=True, state_path=self.application.state.path)

    def _resize_tiles(self, size):
        self.images.set_thumbnail_size(size)
        try:
            self.application.state.update(thumbnail_size=size)
        except (OSError, RetouchingError) as exc:
            self._choice_error(exc, "save")

    def _filter_images(self):
        self.images.filter_rows(self.filter.currentData())
        showing_all = self.filter.currentData() == "all"
        self.check_all.setText("Check all" if showing_all else "Check shown")
        self.uncheck_all.setText("Uncheck all" if showing_all else "Uncheck shown")
        self._update_controls()

    def _inclusion_changed(self):
        if self.filter.currentData() in ("included", "excluded"):
            self.images.filter_rows(self.filter.currentData())
        self._choices_changed()
        self._invalidate_plan()

    def _marks_changed(self):
        self._choices_changed()
        self._filter_images()

    def _check_all(self, state):
        with QSignalBlocker(self.images):
            for row in self.images._visible:
                self.images.item(row).setCheckState(state)
        self._inclusion_changed()

    def _review(self, row, comparison="", parent=None):
        if self._index is None or row < 0:
            return
        image = self._index.images[row]
        old = self.images.choice(row).review
        dialog = PhotoReview(parent or self, image.path.name, old, comparison or old.comparison or "Source photo")
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.images.set_review(row, dialog.value())
            self._save_choices()
        dialog.deleteLater()

    def _export_notes(self):
        name, _ = QFileDialog.getSaveFileName(self, "Save photographer notes", "Auto ReTouch review.txt",
            "Text files (*.txt)", options=QFileDialog.Option.DontConfirmOverwrite)
        if not name:
            return
        path = Path(name)
        if path.suffix.lower() != ".txt":
            path = Path(f"{path}.txt")
        try:
            with path.open("x", encoding="utf-8-sig") as stream:
                stream.write(review_report(self._index, self.images.choices()))
        except OSError as exc:
            self.application.diagnostics.emit("PHOTO_REVIEW_SAVE_FAILED", "Could not write photographer notes.",
                component="desktop", level="ERROR", exc_info=True, report_path=path)
            self.setup_message.setText(f"Could not save notes. Choose a new file in a writable folder. {exc}")
        else:
            self.setup_message.setText(f"Saved photographer notes to {path}")

    def _scan(self):
        if self._task is not None or self._run is not None:
            return
        self._rescan = self._index is not None and self._sources == self._indexed_sources
        if self._choices_timer.isActive():
            self._save_choices()
        self._invalidate_index()
        if not self._sources:
            return
        self.setup_message.setText("Reading image headers…")
        self._submit("scan", partial(self.application.index_sources, self._sources, recursive=self.recursive.isChecked()))

    def _show_index(self, index):
        self._index = index
        self._indexed_sources = self._sources
        self._selection = PhotoSelection(self._sources, index)
        try:
            restored = self.application.state.photo_choices(self._selection)
        except (OSError, RetouchingError) as exc:
            self._choice_error(exc, "restore")
            restored = self._selection.restore()
        self.source_toggle.setChecked(not index.images)
        self.images.set_index(index, restored)
        self._choices_changed()
        self.check_all.setText("Check all")
        self.uncheck_all.setText("Uncheck all")
        changes = ""
        if restored.summary:
            title = "Rescan complete" if self._rescan else "Photo choices restored"
            changes = f"{title} · {restored.summary}"
        self.name_error.setPlainText(index.name_error)
        self.name_error.setVisible(bool(index.name_conflicts))
        self._invalidate_plan()
        messages = [changes]
        if not index.images:
            messages.append("No photos found. Choose another source or include subfolders.")
        elif any(image.issue for image in index.images):
            messages.append("Repair unreadable photos and rescan, or uncheck them to exclude them from this batch.")
        self.setup_message.setText("\n".join(filter(None, messages)))

    def _restore_preferences(self):
        try:
            size = self.application.state.read().get("thumbnail_size", 1)
            if type(size) is int and 0 <= size < self.thumbnail_size.count():
                self.thumbnail_size.setCurrentIndex(size)
                self.images.set_thumbnail_size(size)
            recursive, destination, mode, fmt, settings = self.application.state.batch_preferences()
        except (OSError, RetouchingError) as exc:
            self.preferences_warning = f"Could not restore batch settings: {exc}"
            self.application.diagnostics.emit("BATCH_SETTINGS_RESTORE_FAILED", self.preferences_warning,
                component="desktop", level="WARNING", exc_info=True, state_path=self.application.state.path)
            return
        self.recursive.setChecked(recursive)
        self.destination.setText(destination)
        self.mode.setCurrentIndex(self.mode.findData(mode))
        self.format.setCurrentText(fmt)
        jpeg, jxl = settings["JPEG"], settings["JPEG XL"]
        self.quality.setValue(jpeg.quality)
        self.chroma.setCurrentText(jpeg.subsampling)
        self.progressive.setChecked(jpeg.progressive)
        self.jxl_quality.setValue(jxl.quality)
        self.jxl_lossless.setChecked(jxl.lossless)
        self.jxl_effort.setValue(jxl.effort)
        self.png_compression.setValue(settings["PNG"].compression)
        self.tiff_compression.setCurrentText(settings["TIFF"].compression)
        self.bmp_dpi.setValue(settings["BMP"].dpi)

    def _update_export_summary(self):
        settings = self._export_settings()
        self.export_toggle.setIcon(icon("collapse" if self.export_toggle.isChecked() else "expand"))
        summary = f"{self.mode.currentData().title()}  ·  {settings.description()}"
        self.export_toggle.setText(summary)
        self.export_toggle.setToolTip(f"Export settings…\n{summary}")

    def _preferences_changed(self):
        self._update_export_summary()
        self._preferences_dirty = True
        self._preferences_timer.start()

    def _save_preferences(self):
        if not self._preferences_dirty:
            return
        self._preferences_timer.stop()
        try:
            self.application.state.update(batch={
                "recursive": self.recursive.isChecked(), "destination": self.destination.text().strip(),
                "mode": self.mode.currentData(), "format": self.format.currentText(),
                "options": {fmt: encode_settings(self._export_settings(fmt)) for fmt in FORMATS},
            })
        except (OSError, RetouchingError) as exc:
            self.preferences_warning = f"Could not save batch settings: {exc}"
            self.application.diagnostics.emit("BATCH_SETTINGS_SAVE_FAILED", self.preferences_warning,
                component="desktop", level="WARNING", exc_info=True, state_path=self.application.state.path)
        else:
            self._preferences_dirty = False
            self.preferences_warning = ""

    def _export_settings(self, fmt=None):
        match fmt or self.format.currentText():
            case "JPEG":
                return JpegSettings(self.quality.value(), self.chroma.currentText(), self.progressive.isChecked())
            case "JPEG XL":
                return JxlSettings(self.jxl_quality.value(), self.jxl_lossless.isChecked(), self.jxl_effort.value())
            case "PNG":
                return PngSettings(self.png_compression.value())
            case "TIFF":
                return TiffSettings(self.tiff_compression.currentText())
            case "BMP":
                return BmpSettings(self.bmp_dpi.value())

    def _plan_args(self):
        return (self._index, Path(self.destination.text().strip())), {
            "mode": self.mode.currentData(), "selected_ids": self._selected_ids(), "settings": self._export_settings(),
        }

    def _update_space_check(self):
        if self._space_check is not None:
            revision, future = self._space_check
            if not future.done():
                return
            self._space_check = None
            try:
                plan = future.result()
            except Exception as exc:
                if not isinstance(exc, RetouchingError):
                    self.application.diagnostics.emit("DESKTOP_BATCH_COMMAND_FAILED", "Cannot check batch disk space.",
                        component="desktop", action="preflight", level="ERROR", exc_info=True)
                if revision == self._plan_revision:
                    self._show_estimate()
                    code = getattr(exc, "code", "DESKTOP_BATCH_COMMAND_FAILED")
                    self._path_warning = f"{code}: {exc}"
                    self.space.setText(f"{self.space.text()}\n{self._path_warning}")
            else:
                if revision == self._plan_revision:
                    self._show_plan(plan)
        if (self._space_check_after is not None and monotonic() >= self._space_check_after and not self._closing
                and self._task is None and self._run is None and self._stage_preview is None):
            self._space_check_after = None
            args, options = self._plan_args()
            future = self._executor.submit(self.application.batch_service.preflight, *args, **options, check_outputs=False)
            self._space_check = self._plan_revision, future

    def _show_estimate(self):
        selected = self._selected_ids()
        budget = None if self._index is None else self.application.batch_service.estimate(
            self._index, mode=self.mode.currentData(), selected_ids=selected, settings=self._export_settings())
        if budget is not None:
            self.space.setText(self._estimate_text(budget))
        elif selected:
            self.space.setText("Disk estimates need readable image headers for all included photos.")
        else:
            self.space.clear()

    def _estimate_text(self, budget):
        return f"Estimated temporary space {_size(budget.scratch_bytes)} · {self.format.currentText()} exports {_size(budget.output_bytes)}"

    def _show_plan(self, plan):
        self._plan = plan
        self._path_warning = ""
        lines = [self._estimate_text(plan.budget)]
        for volume in plan.volumes:
            folders = ", ".join(map(str, volume.paths))
            lines.append(f"{_size(volume.required_bytes)} required · {_size(volume.available_bytes)} free on {folders}")
        if not plan.ready:
            self._path_warning = ("The full selection exceeds available space. Start processing checks space "
                                  "again after any existing files are skipped.")
            lines.append(self._path_warning)
        self.space.setText("\n".join(lines))

    def refresh_pipeline(self):
        status = self.application.pipeline_service.status
        enabled = ", ".join(item.title for item in status.stages if item.stage.enabled) or "none (export only)"
        skipped = ", ".join(item.title for item in status.stages if not item.stage.enabled) or "none"
        problem = "\nResolve the blocked operations before starting." if not status.executable else ""
        self.pipeline_summary.setText(f"{status.definition.name} · Enabled operations: {enabled} · Skipped: {skipped}{problem}")
        self._update_controls()

    def _jump_issue(self):
        if self._blocked_ids:
            self.pipeline.focus_stage(self._blocked_ids[self._next_issue])
            self._next_issue = (self._next_issue + 1) % len(self._blocked_ids)
            self._update_controls()

    def configuration_changed(self, previous):
        config = self.application.config
        self.refresh_pipeline()
        if previous.checkpoints != config.checkpoints and self._picture_window is not None:
            self._picture_window.close()
        if previous.temporary != config.temporary:
            self._invalidate_plan()

    def _current_image(self):
        selected = self.images.selectedItems()
        if self._index is not None and selected:
            return self._index.images[self.images.row(selected[0])]
        return None

    def show_diagnostic_photo(self, event):
        if self.monitor.isVisible() and self._status and self._status.job_id == event.job_id:
            for image in self._status.images:
                if image.image_id == event.image_id:
                    self._inspect_result(image)
                    return True
            return False
        if self._index is not None and not self.monitor.isVisible():
            for row, image in enumerate(self._index.images):
                if image.image_id == event.image_id:
                    self._select_grid_photo(row)
                    self.setup_scroll.ensureWidgetVisible(self.images)
                    return True
        if self._status is not None and self._status.job_id == event.job_id:
            for row, image in enumerate(self._status.images):
                if image.image_id == event.image_id:
                    if not self.monitor.isVisible():
                        self.monitor.open()
                    self.results.selectRow(row)
                    self.results.scrollToItem(self.results.item(row, 0))
                    return True
        return False

    def _view_original(self):
        if self._preview_available and self._picture_window is None:
            self._request_picture(self._index, self._current_image().image_id, process=False)

    def _capture_filter(self):
        # Keep a stable review set while pins, notes and inclusion may change.
        # Only row indices survive a photo change, never preview buffers.
        self._filtered_rows = (tuple(row for row in self.images._visible if self._index.images[row].header)
                               if self.filter.currentData() != "all" else ())
        self._sheet_scroll = self.images.verticalScrollBar().value()

    def _restore_sheet(self):
        if self._filtered_rows:
            self.images.verticalScrollBar().setValue(self._sheet_scroll)
            self._filtered_rows = ()

    def _choose_scope(self, selected, through):
        editor = self.application.pipeline_service
        stage_id = selected.stage.id
        pipeline = editor.guidance(stage_id)
        guide = pipeline if through else editor.guidance(stage_id, standalone=True)
        if not guide.needs:
            return through
        dialog = QMessageBox(self._picture_window or self)
        dialog.setWindowTitle("Analysis needed")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(f"{selected.title} needs {guide.needs.lower()}.")
        if not pipeline.needs:
            dialog.setInformativeText("A standalone preview has only the original photo. " + guide.fix)
            action = dialog.addButton("Preview in pipeline", QMessageBox.ButtonRole.AcceptRole)
        else:
            dialog.setInformativeText(pipeline.fix)
            label = "Show operation" if pipeline.producer else "Find operation…"
            action = dialog.addButton(label, QMessageBox.ButtonRole.ActionRole)
            action.setEnabled(bool(pipeline.producer or pipeline.suggestion))
        cancel = dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        if dialog.clickedButton() is action:
            if not pipeline.needs:
                return True
            if self._picture_window:
                self._picture_window.close()
            self.pipeline.show_producer(pipeline, stage_id)
        return None

    def _stage_binding(self, image):
        dialog = self._stage_preview
        if self._stage_comparison:
            self._stage_comparison.clear()
        self._stage_comparison = self.application.preview_service.stage_comparison(
            self._index, image.image_id, dialog.stage.id, through_stage=dialog.through_stage)

    def preview_stage(self, stage_id, through_stage):
        if not self._preview_available and self._picture_window is None:
            return
        editor = self.application.pipeline_service
        selected = next((item for item in editor.status.stages if item.stage.id == stage_id), None)
        if selected is None or selected.issues:
            return
        through_stage = self._choose_scope(selected, through_stage)
        if through_stage is None:
            return
        if self._picture_window is None:
            self._capture_filter()
            self._stage_row = self.images.currentRow()
        else:
            self._stage_row = self._picture_grid_rows[self._picture_row]
        stage, image = selected.stage, self._index.images[self._stage_row]
        descriptor = editor.registry.descriptor(stage.operation, stage.operation_version)

        def submit(parameters, approvals, mode):
            return self._executor.submit(self._stage_comparison.render, uuid4().hex, parameters,
                                         resize_approvals=approvals, mode=mode, progress=dialog.progress)

        def guide(parameters):
            draft = replace(stage, parameters=tuple(parameters.items()))
            return editor.guidance(stage_id, standalone=not dialog.through_stage, stage=draft)

        def neutral(x, y):
            return self._stage_comparison.neutral_settings(x, y)

        if self._picture_window is not None:
            window = self._picture_window
            self._return_photo = (self._stage_row, window.processed, window.comparison.view_state(),
                                  window.photos.sample.currentIndex())
            self._picture_window.close()
        # The guide is attached after construction so it always uses the current scope.
        self._stage_preview = dialog = StagePreviewWindow(
            self.window(), stage, descriptor, image.path.name, through_stage=through_stage, submit=submit,
            stage_number=editor.status.stages.index(selected) + 1, scaling=editor.scaling,
            neutral_settings=neutral if descriptor.neutral_picker else None,
            save=partial(editor.set_parameters, stage_id), photo_id=image.image_id)
        dialog._guide = guide
        dialog.target.show()
        self._stage_binding(image)
        WindowSize(dialog, "stage_preview", self.application)
        if self._return_photo:
            dialog.comparison.restore_view(self._return_photo[2])
        if self._filtered_rows:
            if self.filter.currentData() == "pinned":
                dialog.photos.sample.setItemData(1, "sheet")
            else:
                dialog.photos.sample.addItem(self.filter.currentText(), "sheet")
            if not self._return_photo or self._return_photo[3]:
                dialog.photos.sample.setCurrentIndex(dialog.photos.sample.findData("sheet"))
        else:
            dialog.photos.sample.setCurrentIndex(int(self._stage_row in self.images.pinned))
        dialog.photos.sample.currentIndexChanged.connect(self._select_sample)
        dialog.photos.position.menu().aboutToShow.connect(self._fill_sample_menu)
        dialog.navigate.connect(self._navigate_stage)
        dialog.rendered.connect(self._show_stage_position)
        dialog.scope_requested.connect(self._use_pipeline_scope)
        self._bind_photo_actions(dialog)
        self._show_stage_position()
        dialog.finished.connect(self._finish_stage_preview)
        dialog.finished.connect(dialog.deleteLater)
        self.pipeline_locked.emit(True)
        self._update_controls()
        dialog.open()
        dialog.start_preview()

    def _bind_photo_actions(self, window):
        def row():
            return (self._stage_row if window is self._stage_preview
                    else self._picture_grid_rows[self._picture_row])

        def marked():
            window.photos.set_choice(self.images.choice(row()))
            if window is self._stage_preview:
                if (window.photos.sample.currentIndex() == 1 and window.photos.sample.currentData() != "sheet"
                        and row() not in self.images.pinned):
                    window.photos.sample.setCurrentIndex(0)
                self._show_stage_position()

        def annotate():
            definition = self.application.pipeline_service.status.definition
            settings = definition.to_json()
            label = definition.name if getattr(window, "processed", False) else "Source photo"
            if window is self._stage_preview:
                number = next(i for i, stage in enumerate(definition.stages) if stage.id == window.stage.id)
                label = f"{window.descriptor.title} · {'In pipeline' if window.through_stage else 'Standalone'}"
                settings = [settings["stages"][:number] if window.through_stage else [],
                            window.stage.id, window._rendered_parameters]
            self._review(row(), comparison_label(label, settings), window)
            marked()

        window.photos.included.clicked.connect(lambda: self.images.toggle_check(row()))
        window.photos.included.clicked.connect(marked)
        window.photos.pin.clicked.connect(lambda: self.images.toggle_pin(row()))
        window.photos.pin.clicked.connect(marked)
        window.photos.notes.clicked.connect(annotate)
        window.photos.set_choice(self.images.choice(row()))

    def _stage_rows(self):
        if self._stage_preview.photos.sample.currentData() == "sheet":
            return self._filtered_rows
        pinned = self._stage_preview.photos.sample.currentIndex() == 1
        return [row for row, img in enumerate(self._index.images)
                if img.header and (not pinned or row in self.images.pinned)]

    def _show_stage_position(self):
        dialog = self._stage_preview
        rows = self._stage_rows()
        if self._stage_row not in rows:
            return
        pos = rows.index(self._stage_row)
        dialog.photos.sample.model().item(1).setEnabled(bool(self.images.pinned)
                                                        or dialog.photos.sample.itemData(1) == "sheet")
        dialog.photos.previous.setEnabled(pos > 0)
        dialog.photos.next.setEnabled(pos + 1 < len(rows))
        dialog.photos.position.setText(f"{pos + 1} of {len(rows)}")
        dialog.photos.set_choice(self.images.choice(self._stage_row))

    def _select_sample(self):
        rows = self._stage_rows()
        if rows and self._stage_row not in rows:
            self._select_stage_photo(rows[0])
        else:
            self._show_stage_position()

    def _fill_sample_menu(self):
        dialog = self._stage_preview
        menu = dialog.photos.position.menu()
        menu.clear()
        for row in self._stage_rows():
            image = self._index.images[row]
            mark = dialog.sample_status(image.image_id)
            name = image.path.name.replace("&", "&&")
            action = menu.addAction(f"{name}    ·    {mark}")
            action.setCheckable(True)
            action.setChecked(row == self._stage_row)
            action.triggered.connect(lambda _, target=row: self._select_stage_photo(target))

    def _use_pipeline_scope(self):
        dialog = self._stage_preview
        dialog.through_stage = True
        dialog.comparison.source_label.setText("Before this stage")
        dialog._visited.clear()
        self._select_stage_photo(self._stage_row)

    def _navigate_stage(self, offset):
        rows = self._stage_rows()
        pos = rows.index(self._stage_row) + offset
        if self._stage_preview._future is None and 0 <= pos < len(rows):
            self._select_stage_photo(rows[pos])

    def _select_stage_photo(self, row):
        image = self._index.images[row]
        self._stage_row = row
        if not self._filtered_rows:
            self._select_grid_photo(row)
        self._stage_binding(image)
        self._show_stage_position()
        self._stage_preview.change_photo(image)

    def _select_grid_photo(self, row):
        if self.images.item(row).isHidden():
            self.filter.setCurrentIndex(0)
        self.images.setCurrentRow(row)
        self.images.scrollToItem(self.images.item(row))

    def _finish_stage_preview(self):
        self._stage_comparison.clear()
        self._stage_comparison = self._stage_preview = None
        self.pipeline_locked.emit(False)
        self._update_controls()
        if self._return_photo:
            saved = self._return_photo
            self._return_photo = None
            if not self._closing:
                QTimer.singleShot(0, self, lambda: self._return_to_picture(*saved))
        else:
            self._restore_sheet()

    def _return_to_picture(self, row, process, state, scope):
        if self._closing or self._task is not None or not self._index:
            return
        if not self._filtered_rows:
            self._select_grid_photo(row)
        self._return_view = process, state, scope
        self._request_picture(self._index, self._index.images[row].image_id, process=False)

    def _set_picture_rows(self, scope, image_id):
        self._picture_scope = scope
        self._picture_grid_rows = self._filtered_rows if scope else [
            row for row, img in enumerate(self._picture_index.images) if img.header is not None]
        self._viewable = [self._picture_index.images[row].image_id for row in self._picture_grid_rows]
        self._picture_row = self._viewable.index(image_id)

    def _change_picture_scope(self, scope):
        row = self._picture_grid_rows[self._picture_row]
        if scope and row not in self._filtered_rows:
            self._navigating = True
            image = self._picture_index.images[self._filtered_rows[0]]
            self._request_picture(self._picture_index, image.image_id, process=self._picture_window.processed)
        else:
            self._set_picture_rows(scope, self._picture_id)
            self._update_controls()

    def _navigate_picture(self, offset):
        target = self._picture_row + offset
        if self._task is None and 0 <= target < len(self._viewable):
            self._navigating = True
            self._request_picture(self._picture_index, self._viewable[target],
                                  process=self._picture_window.processed)

    def _edit_preview_stage(self, stage_id):
        if self._task is None and self._picture_index is self._index:
            self.preview_stage(stage_id, True)

    def _request_picture(self, index, image_id, *, process, resize_approvals=()):
        request_id = uuid4().hex
        self._preview_target = index, image_id, request_id
        self._resize_approvals = resize_approvals
        on_progress = None
        if process:
            self.pipeline_locked.emit(True)
            self._picture_window.feedback.clear()
            if not resize_approvals:
                self._preview_started_at = monotonic()
            # The worker writes only to this request's mailbox, even if the window closes.
            self._preview_progress = PreviewProgress()
            self._preview_messages = deque(["Preparing preview…"], maxlen=1)
            on_progress = self._preview_messages.append
            self._update_preview_progress()
            self._picture_window.render_dialog.open()
        elif self._picture_window is not None:
            self._picture_window.feedback.setText("Opening photo…")
        else:
            self.setup_message.setText("Opening original…")
        self._submit("preview" if process else "original", partial(
            self.application.preview_service.picture, index, image_id, request_id, process=process,
            resize_approvals=resize_approvals, on_pipeline_progress=on_progress,
            progress=self._preview_progress if process else None))

    def _cancel_preview(self):
        self._preview_progress.cancel()
        self._update_preview_progress()

    def _update_preview_progress(self):
        elapsed = _duration(int(monotonic() - self._preview_started_at))
        tiles = self._preview_progress.tiles
        stopping = self._preview_progress.cancelled
        message = self._preview_messages[-1]
        if stopping:
            message += "\nStopping after the current tile…" if tiles else "\nStopping preview…"
        elif tiles:
            message += f"\n{tile_status(tiles)} in this stage"
        self._picture_window.render_dialog.show_progress(f"{message}\nElapsed: {elapsed}", tiles, stopping)

    def _preview_still_current(self, action):
        if self._closing:
            return False
        if action == "preview" or self._navigating:
            return self._picture_window is not None
        index, image_id, _ = self._preview_target
        if self._return_view:
            return self._index is index
        image = self._current_image()
        return self._index is index and image is not None and image.image_id == image_id

    def _show_picture(self, preview):
        if preview.request_id != self._preview_target[2]:
            return
        index, image_id, _ = self._preview_target
        if self._picture_window is None:
            self._picture_index = index
            if not self._return_view:
                self._capture_filter()
            self._set_picture_rows(self._return_view[2] if self._return_view else int(bool(self._filtered_rows)),
                                   image_id)
        elif self._picture_scope != self._picture_window.photos.sample.currentIndex():
            self._set_picture_rows(self._picture_window.photos.sample.currentIndex(), image_id)
        self._picture_id = image_id
        self._picture_row = self._viewable.index(image_id)
        if self._picture_window is not None:
            self._picture_window.display(preview)
            self._picture_window.feedback.clear()
            if self._navigating and index is self._index and not self._filtered_rows:
                self._select_grid_photo(self._picture_grid_rows[self._picture_row])
            self._picture_window.photos.set_choice(self.images.choice(self._picture_grid_rows[self._picture_row]))
            return
        self._picture_window = window = PictureWindow(self.window(), preview)
        WindowSize(window, "photo_preview", self.application)
        if self._filtered_rows:
            sample = window.photos.sample
            sample.setItemText(1, self.filter.currentText())
            sample.setToolTip("Review the photos shown when you opened the preview, or all readable photos.")
            sample.setCurrentIndex(self._picture_scope)
            sample.currentIndexChanged.connect(self._change_picture_scope)
            sample.show()
        window.run_pipeline.clicked.connect(lambda: self._request_picture(self._picture_index, self._picture_id, process=True))
        window.render_dialog.cancel_preview.clicked.connect(self._cancel_preview)
        window.previous.clicked.connect(lambda: self._navigate_picture(-1))
        window.next.clicked.connect(lambda: self._navigate_picture(1))
        window.edit_stage.connect(self._edit_preview_stage)
        window.set_operations(self.application.pipeline_service.status.stages)
        self._bind_photo_actions(window)
        if not self.application.pipeline_service.status.executable:
            window.feedback.setText("Resolve blocked operations in the pipeline to preview its result.")
        window.finished.connect(self._finish_picture)
        window.finished.connect(window.deleteLater)
        window.open()
        if self._return_view:
            process, state, _ = self._return_view
            self._return_view = None
            window.comparison.restore_view(state)
            if process and self.application.pipeline_service.status.executable:
                self._request_picture(index, image_id, process=True)

    def _finish_picture(self):
        if self._task and self._task[0] == "preview":
            self._preview_progress.cancel()
        if not self._return_photo:
            self._restore_sheet()
        self._picture_window = None
        self._picture_index = self._picture_id = None
        self._viewable = self._picture_grid_rows = ()

    def _create(self, *, resize_approvals=(), existing_decision=None):
        args, options = self._plan_args()
        self._resize_approvals = resize_approvals
        self._existing_decision = existing_decision
        editor = self.application.pipeline_service
        reviewed = editor.status.definition

        def freeze():
            job_id = self.application.job_service.create_current(*args, **options, resize_approvals=resize_approvals,
                                                         existing_decision=existing_decision)
            return job_id, editor.status.definition != reviewed

        self.pipeline_locked.emit(True)
        self._status = self._job_id = None
        self._issue_groups = ()
        self.causes.hide()
        self.job_activity.hide()
        self._filter_results("all")
        self.result_buttons["failed"].setText("Failed")
        self.result_buttons["warnings"].setText("With warnings")
        self._elapsed = None
        self._update_timing()
        self.job_heading.setText("Preparing job")
        self.job_message.setText("Validating the pipeline and saving the job snapshot…")
        self.job_counts.clear()
        self.job_metadata.clear()
        self.worker_warning.clear()
        self.results.setRowCount(0)
        self.job_progress.setRange(0, 0)
        self.job_progress.reset()
        self.job_progress.show()
        if not self.monitor.isVisible():
            self.monitor.open()
        self._submit("create", freeze)

    def _start(self):
        self.worker_warning.clear()
        self.job_message.setText("Starting the worker…")
        self._initial_work = self.job_progress.maximum() - self.job_progress.value() if self._status else None
        self._estimated_finish = None
        self._started_at = monotonic()
        self._update_timing()
        self._submit("start", partial(self.application.job_worker.start, self._job_id))

    def _refresh(self):
        self._poll_failed = False
        self._submit("refresh", partial(self.application.job_service.status, self._job_id))

    def _confirm_break(self):
        if not self.cancel.isEnabled():
            return
        answer = QMessageBox.question(self.monitor, "Break processing?",
            "Cancel the remaining work for this job? Completed exports will be kept.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self._run is not None:
            self._request("cancel")
        elif self._status and self._status.status == "paused" and self._task is None:
            self._submit("break", partial(self.application.job_service.cancel_remaining, self._job_id))

    def _request(self, command):
        if self._run is None:
            return
        if not getattr(self._run, command)():
            self.job_message.setText("The worker did not accept the request. Waiting for its current status.")
            return
        self._request_sent = command
        boundary = "photo" if self._status and self._status.mode == "sequential" else "processing unit"
        action = "Pause" if command == "pause" else "Cancel"
        self.job_message.setText(f"{action} requested · waiting for the current {boundary} to finish.")
        self._update_controls()

    def _show_status(self, status):
        previous = self._status
        if self._job_id != status.job_id:
            self._elapsed = None
        self._status, self._job_id = status, status.job_id
        self._refresh_causes()
        settings = status.settings
        skipped = ", ".join(f"{stage.stage_id} ({stage.reason})" for stage in status.skipped_stages)
        encoding = settings.description()
        details = f"{status.mode.title()} · {status.pipeline_name} · {encoding}\n{status.destination}"
        if skipped:
            details += f"\nSkipped operations: {skipped}"
        self.job_metadata.setText(details)

        images = status.images
        if previous is None or previous.images != images:
            self._show_results(images, previous, status)
            self._filter_results(self.result_filter)
        completed = sum(image.status == "completed" for image in images)
        failed = sum(image.status == "failed" for image in images)
        canceled = sum(image.status == "canceled" for image in images)
        warning_count = sum(image.warnings > 0 for image in images)
        skipped_images = sum(image.status == "skipped" for image in images)
        waiting = len(images) - completed - failed - canceled - skipped_images
        exported_warnings = sum(image.status == "completed" and image.warnings > 0 for image in images)
        extra = f" ({exported_warnings} with warnings)" if exported_warnings else ""
        self.job_counts.setText(f"{completed} exported{extra} · {failed} failed · {skipped_images} skipped · "
                                f"{canceled} canceled · {waiting} unfinished")
        self.result_buttons["failed"].setText(f"Failed ({failed})")
        self.result_buttons["warnings"].setText(f"With warnings ({warning_count})")
        units = len(status.stage_ids) + 1 if status.mode == "staged" else 1
        done = sum(units if image.status in ("completed", "failed", "canceled", "skipped")
                   else (image.completed_stages or 0) for image in images)
        total = len(images) * units
        if self._started_at is not None and done != self.job_progress.value():
            if self._initial_work is None:
                self._initial_work = total - skipped_images * units
            remaining = total - done
            processed = self._initial_work - remaining
            self._estimated_finish = None
            if processed > 0:
                now = monotonic()
                self._estimated_finish = now + (now - self._started_at) * remaining / processed
        self.job_progress.setRange(0, total)
        self.job_progress.setValue(done)
        label = "Work units accounted for" if status.mode == "staged" else "Photos accounted for"
        self.job_metadata.setText(f"{details}\nJob {status.job_id} · {label} {done} / {total}")
        self.job_progress.setFormat("Overall   %p%")
        self.job_progress.show()
        self._show_activity(status)

    def _show_activity(self, status):
        pending = [item for item in status.images if item.status in ("queued", "running", "prepared")]
        self.job_activity.setVisible(bool(pending))
        if not pending:
            return
        issues = self.application.job_service.current_issues
        activity = issues.activity if issues and status.status == "running" else None
        code, image_id, stage_id = activity or ("", None, None)
        image = next((item for item in pending if item.image_id == image_id), None)
        if status.mode == "staged":
            pos = min(item.completed_stages or 0 for item in pending)
            name = self._stage_title(status.stage_ids[pos]) if pos < len(status.stage_ids) else "Export and verify"
            total = sum(item.status not in ("skipped", "failed", "canceled") for item in status.images)
            remaining = sum((item.completed_stages or 0) <= pos for item in pending)
            text = f"Pass {pos + 1} of {len(status.stage_ids) + 1} · {name} · {total - remaining} / {total} photos"
        else:
            name = {"JOB_EXPORT_STARTED": "Export and verify", "JOB_SOURCE_LOADING": "Load photo"}.get(
                code, self._stage_title(stage_id) if stage_id else "Process photo")
            text = f"{name} · {len(status.images) - len(pending)} / {len(status.images)} photos accounted for"
        if image:
            text += f" · {image.source.name}"
        self.job_activity.setText(text)

    def _stop_timing(self):
        self._elapsed = (self._elapsed or 0) + (monotonic() - self._started_at)
        self._started_at = None

    def _update_timing(self):
        elapsed = self._elapsed
        estimate = "—"
        if self._started_at is not None:
            now = monotonic()
            elapsed = (elapsed or 0) + (now - self._started_at)
            estimate = "Estimating…"
            if self._estimated_finish is not None and self._estimated_finish > now:
                estimate = _duration(ceil(self._estimated_finish - now))
        if self._status and self._status.status in ("completed", "completed_with_errors"):
            estimate = _duration(0)
        elif self._status and self._status.status == "canceled":
            estimate = "—"
        active = "—" if elapsed is None else _duration(int(elapsed))
        self.job_timing.setText(f"Elapsed: {active}    ·    Estimated remaining: {estimate}")

    def _show_results(self, images, previous, status):
        previous_images = previous.images if previous and previous.job_id == status.job_id else ()
        if self.results.rowCount() != len(images):
            self.results.setRowCount(len(images))
            self.results.setColumnHidden(4, status.mode != "staged")
        for row, image in enumerate(images):
            if row < len(previous_images) and image == previous_images[row]:
                continue
            outcome = self._outcome(image)
            stages = "" if image.completed_stages is None else f"{image.completed_stages}/{len(status.stage_ids)}"
            for column, value in enumerate((image.source.name, outcome, str(image.attempts), str(image.warnings), stages)):
                item = self.results.item(row, column)
                if item is None:
                    item = QTableWidgetItem(value)
                    self.results.setItem(row, column, item)
                elif item.text() != value:
                    item.setText(value)
                if column == 0:
                    item.setToolTip(f"{image.source}\nExport: {image.output}")
                elif column == 1:
                    item.setToolTip(image.message or "")

    def _submit(self, action, command):
        self._task = (action, self._executor.submit(command))
        self._update_controls()

    def _finish_task(self):
        action, future = self._task
        self._task = None
        picture = action in ("original", "preview")
        current = not picture or self._preview_still_current(action)
        retrying = False
        feedback = self.setup_message if action in ("scan", "create", "discard") or picture else self.job_message
        if self._navigating and self._picture_window is not None:
            feedback = self._picture_window.feedback
        if action == "preview" and self._picture_window is not None:
            self._picture_window.render_dialog.accept()
            if current:
                self._picture_window.activateWindow()
            feedback = self._picture_window.feedback
        try:
            if action == "discard":
                self._status = self._job_id = None
                self.results.setRowCount(0)
                for label in (self.job_heading, self.job_counts, self.job_metadata, self.job_message, self.worker_warning):
                    label.clear()
            result = future.result()
            if action == "preview":
                self._preview_progress.check_cancelled()
        except PreviewCancelled:
            if current:
                feedback.setText("Preview canceled. Run the pipeline to try again.")
        except Exception as exc:
            if action == "start":
                self._stop_timing()
            if not isinstance(exc, RetouchingError):
                self.application.diagnostics.emit("DESKTOP_BATCH_COMMAND_FAILED",
                    "Batch command failed. Check local diagnostics for the cause.", component="desktop",
                    level="ERROR", exc_info=True, action=action, job_id=self._job_id)
            code = getattr(exc, "code", "DESKTOP_BATCH_COMMAND_FAILED")
            feedback.setText(f"{code}: {exc}" if current else "")
            if isinstance(exc, ExistingOutputs) and action == "create" and not self._closing:
                decision = confirm_existing_outputs(self.monitor, exc)
                if decision is None:
                    feedback.setText("Processing stopped before the job started.")
                else:
                    retrying = True
                    self._create(resize_approvals=self._resize_approvals, existing_decision=decision)
            elif isinstance(exc, ResizeApprovalRequired) and current and not self._closing:
                prompt = str(exc) if action == "create" else f"{exc}\nAllow this for this preview?"
                if confirm_resize(self.monitor if action == "create" else self._picture_window, prompt):
                    retrying = True
                    approvals = (*self._resize_approvals, exc.stage_id)
                    if action == "create":
                        self._create(resize_approvals=approvals, existing_decision=self._existing_decision)
                    elif action == "preview":
                        index, image_id, _ = self._preview_target
                        self._request_picture(index, image_id, process=True, resize_approvals=approvals)
            if action == "poll":
                self._poll_failed = True
            if action == "break" and not self._closing:
                self._submit("poll", partial(self.application.job_service.status, self._job_id))
            if action == "create" and not retrying:
                if not isinstance(exc, (ResizeApprovalRequired, ExistingOutputs)):
                    self._plan = None
                    self._show_estimate()
                if self.application.job_service.current_issues is None:
                    self.monitor.done(QDialog.DialogCode.Rejected)
                else:
                    self.job_heading.setText("Batch could not start")
                    self.job_message.setText(feedback.text())
                    self.job_progress.hide()
        else:
            if action != "poll":
                feedback.clear()
            match action:
                case "compare":
                    if not self._closing:
                        self._show_export(result)
                case "scan":
                    self._show_index(result)
                case "original" | "preview":
                    if current:
                        self._show_picture(result)
                case "create":
                    self._plan = None
                    self._show_estimate()
                    self._job_id, pipeline_changed = result
                    if not self._closing:
                        if pipeline_changed:
                            self.job_message.setText("Pipeline availability changed during validation. Review the batch before starting it.")
                            self._submit("poll", partial(self.application.job_service.status, self._job_id))
                        else:
                            self._start()
                case "start":
                    self._run = result
                    self._poll_failed = False
                    self._request_sent = None
                    self.job_message.clear()
                    if self._closing:
                        self._request("cancel")
                case "refresh" | "poll" | "break":
                    self._show_status(result)
        finally:
            if picture and not retrying:
                if self._picture_window and self._navigating:
                    # A failed load or declined resize leaves the previous photo and scope intact.
                    sample = self._picture_window.photos.sample
                    with QSignalBlocker(sample):
                        sample.setCurrentIndex(self._picture_scope)
                if self._return_view and self._picture_window is None:
                    self._return_view = None
                    self._restore_sheet()
                self._navigating = False
            if action in ("create", "preview") and not retrying:
                self.pipeline_locked.emit(False)

    def _tick(self):
        if self._report is not None and self._report[1].done():
            path, report = self._report
            self._report = None
            try:
                count = report.result()
            except Exception as exc:
                issues = self.application.job_service.current_issues
                self.application.diagnostics.emit("JOB_REPORT_FAILED", "Could not save the batch report.", level="ERROR",
                    component="desktop", job_id=issues.job_id, report_path=path, exc_info=True)
                self.job_message.setText(f"Cannot save report. Choose a new .txt file in a writable folder. {exc}")
            else:
                warning = self.application.job_service.current_issues.failure
                self.job_message.setText(f"Saved {count} warnings and errors to {path}" + (f"\n{warning}" if warning else ""))
        self._update_space_check()
        if self._task and self._task[1].done():
            self._finish_task()
        elif self._task and self._task[0] == "preview" and self._picture_window is not None:
            self._update_preview_progress()
        if self._task is None and self._run is not None:
            outcome = self._run.poll()
            if outcome is not None:
                self._stop_timing()
                self._run = None
                self._request_sent = None
                messages = []
                if outcome.error_code:
                    messages.append(f"{outcome.error_code}: {outcome.message}")
                if outcome.diagnostics_incomplete:
                    messages.append("Worker diagnostics are incomplete. Review the batch report and local logs.")
                self.worker_warning.setText("\n".join(messages))
                self.job_message.clear()
                if not self._closing:
                    self._submit("poll", partial(self.application.job_service.status, self._job_id))
            elif not self._closing and not self._poll_failed:
                self._submit("poll", partial(self.application.job_service.status, self._job_id))
        self._update_timing()
        self._update_controls()
        if self._closing and self._task is None and self._run is None and self._space_check is None and self.images.shutdown():
            self.ready_to_close.emit()

    def _update_controls(self):
        running = self._run is not None and self._run.poll() is None
        idle = not self._closing and self._stage_preview is None and self._task is None and self._run is None
        self.settings_available.emit(not self._closing and self._stage_preview is None
                                     and (self._task is None or self._task[0] == "poll"))
        selected = len(self._selected_ids())
        self.folders.setEnabled(idle)
        roots = self._index.roots if self._index else ()
        self.subfolder.setEnabled(len(roots) == 1 and not self.recursive.isChecked())
        hint = ("Choose a destination outside the source when including subfolders." if self.recursive.isChecked()
                else "Select a single source folder or photos from the same directory." if len(roots) != 1
                else f"Set the output to {roots[0].path / 'Exports'}. Edit the name before starting if needed.")
        self.subfolder.setToolTip(hint)
        self.export_toggle.setEnabled(idle)
        self.export.setEnabled(idle)
        choosing_preview = self._task is not None and self._task[0] in ("original", "preview")
        self.images.setEnabled(idle or (not self._closing and choosing_preview))
        shown = self.images._visible
        count = (selected if self.filter.currentData() == "all" else
                 sum(self.images.item(row).checkState() == Qt.CheckState.Checked for row in shown))
        self.check_all.setEnabled(idle and count < len(shown))
        self.uncheck_all.setEnabled(idle and count > 0)
        self.filter.setEnabled(idle)
        self.thumbnail_size.setEnabled(idle)
        row = self.images.currentRow()
        self.pin.setChecked(row in self.images.pinned)
        self.pin.setToolTip("Unpin (P)" if self.pin.isChecked() else "Pin for comparison (P)")
        self.pin.setEnabled(idle and row >= 0 and row not in self.images.unreadable)
        self.notes.setEnabled(idle and row >= 0)
        self.notes_report.setVisible(bool(self.images.pinned or self.images.reviews))
        self.notes_report.setEnabled(idle)
        self.blocker.setText(self._path_warning)
        self.blocker.setVisible(bool(self._path_warning) and not self.export_toggle.isChecked())
        self.scan.setEnabled(idle and bool(self._sources))
        status = self.application.pipeline_service.status
        executable = status.executable
        blocked = tuple(item.stage.id for item in status.stages if item.state == "blocked")
        if self._blocked_ids != blocked:
            self._blocked_ids, self._next_issue = blocked, 0
        self.jump_issue.setVisible(bool(blocked))
        self.jump_issue.setEnabled(idle)
        if blocked:
            action = "Show stage" if len(blocked) == 1 else "Next issue" if self._next_issue else "Go to first"
            self.jump_issue.setText(f"{len(blocked)} blocked · {action}")
        self.start.setEnabled(idle and self._plan is not None and executable)
        export_only = not any(stage.stage.enabled for stage in self.application.pipeline_service.status.stages)
        self.choose_preset.setVisible(export_only)
        self.choose_preset.setEnabled(idle and self.pipeline.presets.isEnabled())
        if not selected:
            readiness = "Choose photos to include"
        elif self._index.name_conflicts:
            readiness = "Resolve duplicate names and rescan"
        elif not self.destination.text().strip():
            readiness = "Choose a destination"
        elif not executable:
            readiness = "Resolve blocked operations"
        elif self._plan is None:
            readiness = "Checking batch…" if self._space_check_after or self._space_check else "Review batch setup"
        else:
            readiness = "Ready" if self._plan.ready else "Review available disk space"
        if self._plan and self._plan.destination != self._plan.destination_parent:
            readiness += " · Output folder will be created on Start"
        enabled_count = sum(stage.stage.enabled for stage in self.application.pipeline_service.status.stages)
        intent = " · Export only · 0 enabled stages" if export_only else f" · {enabled_count} enabled"
        self.ready_mark.setVisible(bool(self._plan and self._plan.ready and executable))
        total = len(self._index.images) if self._index else 0
        self.readiness.setText(f"{readiness}   ·   {selected} of {total} included{intent}")
        image = self._current_image()
        can_view = idle and image is not None and image.header is not None
        if self._picture_window is not None:
            window = self._picture_window
            window.run_pipeline.setEnabled(idle and executable)
            window.operations.setEnabled(idle)
            window.photos.setEnabled(idle)
            navigable = idle and (executable or not window.processed)
            window.previous.setEnabled(navigable and self._picture_row > 0)
            window.next.setEnabled(navigable and self._picture_row + 1 < len(self._viewable))
            window.position.setText(f"{self._picture_row + 1} of {len(self._viewable)}")
        if can_view != self._preview_available:
            self._preview_available = can_view
            self.operation_preview_available.emit(can_view)
        if self._index is None:
            self.source_summary.setText("Choose a folder or photo files." if not self._sources else "No photos indexed.")
        else:
            total = len(self._index.images)
            unreadable = sum(image.issue is not None for image in self._index.images)
            details = [f"{total} {'photo' if total == 1 else 'photos'} found", f"{selected} included",
                       f"{total - selected} excluded"]
            if unreadable:
                details.append(f"{unreadable} unreadable")
            if self.images.pinned:
                details.append(f"{len(self.images.pinned)} pinned")
            if self.filter.currentData() != "all":
                details.insert(0, f"{len(shown)} shown")
            self.source_summary.setText(" · ".join(details))

        creating = self._task is not None and self._task[0] in ("create", "discard")
        self.export_issues.setEnabled(self.application.job_service.current_issues is not None and not creating
                                      and not self._closing and self._report is None)
        self.open_destination.setVisible(bool(self._status and self._status.terminal and self._status.destination))
        self.job_diagnostics.setEnabled(not self._closing and bool(self._job_id))
        self.refresh.setVisible(idle or self._poll_failed)
        self.refresh.setEnabled(bool(self._job_id) and (idle or (running and self._poll_failed and self._task is None)))
        self.resume.setEnabled(idle and bool(self._job_id) and (self._status is None or not self._status.terminal))
        queued = idle and self._status is not None and self._status.status == "queued"
        self.resume.setText("Start batch" if queued else "Continue")
        self.pause.setEnabled(running and not self._closing and self._request_sent is None)
        paused = idle and self._status is not None and self._status.status == "paused"
        self.cancel.setEnabled(paused or self.pause.isEnabled())
        self.monitor.close_button.setEnabled(idle and self._report is None)
        self._update_result_actions()
        self.monitor.close_button.setText("Discard batch" if self.unfinished else "Close")
        if self._job_id is None:
            return
        if running:
            state = "Running" if self._status and self._status.status == "running" else "Worker active"
        elif self._status and self._status.status == "running":
            state = "Interrupted · continue or close the batch"
        elif self._status and self._status.status == "completed" and any(i.warnings for i in self._status.images):
            state = "Completed with warnings"
        else:
            state = self._status.status.replace("_", " ").capitalize() if self._status else "Batch"
        self.job_heading.setText(state)
        self.job_heading.setToolTip(self._job_id)

    @property
    def closing(self):
        return self._closing

    def request_close(self):
        """Stop the worker at a safe boundary and release the current batch."""
        if self._stage_preview is not None and not self._stage_preview.close():
            return False
        self._closing = True
        if self._task and self._task[0] == "preview":
            self._preview_progress.cancel()
        if self._choices_timer.isActive():
            self._save_choices()
        self._save_preferences()
        thumbnails_stopped = self.images.shutdown()
        if self._run is not None:
            if self._request_sent is None:
                self._request("cancel")
        if (self._task is None and self._run is None and self._report is None
                and self.application.job_service.current_issues is not None):
            self._discard()
        if (self._task is not None or self._run is not None or self._report is not None
                or self._space_check is not None or not thumbnails_stopped):
            self._update_controls()
            return False
        if self._picture_window is not None:
            self._picture_window.close()
        if self.monitor.isVisible():
            self.monitor.done(QDialog.DialogCode.Rejected)
        self._timer.stop()
        self._executor.shutdown(wait=False)
        return True
