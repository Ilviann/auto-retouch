"""Qt controls for editing and exchanging portable pipelines."""

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QMenu, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from ...errors import RetouchingError
from .controls import icon_button, title
from .editor_task import editor_command
from .icons import icon
from .operation_picker import OperationPicker
from .stage_card import StageCard


class PresetPicker(QComboBox):
    opening = Signal()

    def showPopup(self):
        self.opening.emit()
        super().showPopup()


class PipelinePanel(QFrame):
    changed = Signal()
    models_requested = Signal()
    preview_requested = Signal(str, bool)

    def __init__(self, snapshot, service):
        super().__init__(objectName="pipeline")
        self.snapshot = snapshot
        self.config = snapshot
        self.service = service
        self.origin = snapshot.pipeline_origin
        self.stage_cards = {}
        self.reveal_stage = None
        self.preview_available = False
        self.source_histogram = ()
        self.preset_folder_error = ""
        self.command_message = ""
        self.refresh_timer = QTimer(self, interval=0, singleShot=True)
        self.refresh_timer.timeout.connect(self._refresh_cards)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.details = QPlainTextEdit()
        self.details.setObjectName("startupDetails")
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(150)
        self._show_details(snapshot.pipeline_name)
        if service is None:
            layout.addWidget(self.details)
            return

        self.setMinimumWidth(346)
        head = QFrame(objectName="pipelineHead")
        tools = QVBoxLayout(head)
        tools.setContentsMargins(14, 11, 12, 12)
        tools.setSpacing(9)
        files = QHBoxLayout()
        files.setSpacing(3)
        files.addWidget(title("Pipeline"), 1)
        self.jump = QToolButton(icon=icon("jump"), objectName="jumpStage", autoRaise=True,
                                toolTip="Jump to stage", accessibleName="Jump to stage")
        self.jump.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.jump)
        menu.setStyleSheet("QMenu { menu-scrollable: 1; }")
        menu.aboutToShow.connect(self._fill_jump_menu)
        self.jump.setMenu(menu)
        files.addWidget(self.jump)
        self.collapse_all = icon_button("collapseAll", "Collapse all stages", "collapseAll", self._collapse_all)
        files.addWidget(self.collapse_all)
        files.addSpacing(6)
        for glyph, label, name, action in (
                ("new", "New pipeline", "newPipeline", self._new_pipeline),
                ("folder", "Open JSON…", "openPipeline", self._open),
                ("save", "Save JSON…", "savePipeline", self._save)):
            files.addWidget(icon_button(glyph, label, name, action))
        files.addSpacing(6)
        self.undo = icon_button("undo", "Undo pipeline edit (Ctrl+Z)", "undoEdit")
        self.redo = icon_button("redo", "Redo pipeline edit (Ctrl+Y)", "redoEdit")
        for button, key, action in ((self.undo, "Ctrl+Z", service.undo), (self.redo, "Ctrl+Y", service.redo)):
            button.clicked.connect(lambda _, cmd=action: self._command(cmd))
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(button.click)
            files.addWidget(button)
        details_toggle = icon_button("about", "Session details", "sessionDetails")
        details_toggle.setCheckable(True)
        details_toggle.toggled.connect(self.details.setVisible)
        files.addWidget(details_toggle)
        tools.addLayout(files)
        tools.addWidget(self.details)
        self.details.hide()
        alerts = [notice for notice in snapshot.notices if not notice.startswith("Default folders were used")]
        if alerts:
            notices = QLabel("\n".join(alerts), objectName="startupNotices", wordWrap=True,
                             textFormat=Qt.TextFormat.PlainText)
            tools.addWidget(notices)

        preset_row = QHBoxLayout()
        self.preset_label = QLabel("Preset")
        self.presets = PresetPicker(objectName="presetPicker", accessibleName="Pipeline preset")
        self.presets.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.presets.currentTextChanged.connect(self.presets.setToolTip)
        self.preset_label.setBuddy(self.presets)
        self.presets.opening.connect(self._refresh_presets)
        self.presets.activated.connect(self._select_preset)
        preset_row.addWidget(self.preset_label)
        preset_row.addWidget(self.presets, 1)
        add = QPushButton(icon("add"), "Add operation", objectName="addOperation")
        add.clicked.connect(self._choose_operation)
        add.setEnabled(bool(service.registry.descriptors()))
        preset_row.addWidget(add)
        tools.addLayout(preset_row)

        self.message = QLabel(objectName="pipelineCommandError", wordWrap=True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.hide()
        tools.addWidget(self.message)
        layout.addWidget(head)
        self.scroll = QScrollArea(widgetResizable=True, objectName="pipelineScroll")
        card_content = QWidget()
        self.cards = QVBoxLayout(card_content)
        self.cards.setContentsMargins(0, 0, 0, 0)
        self.cards.setSpacing(0)
        self.empty = QLabel("No operations added.\nChoose a preset or add an operation.",
                            objectName="hint", alignment=Qt.AlignmentFlag.AlignCenter, wordWrap=True)
        self.empty.setContentsMargins(16, 36, 16, 16)
        self.cards.addWidget(self.empty)
        self.cards.addStretch()
        self.scroll.setWidget(card_content)
        layout.addWidget(self.scroll, 1)
        self._refresh_presets()
        self._refresh_cards()

    def _show_details(self, name):
        snapshot = self.snapshot
        text = "\n".join([
            f"Pipeline: {name}", f"Loaded from: {self.origin}", f"ONNX Runtime Backend: {snapshot.backend}",
            f"PyTorch Backend: {snapshot.pytorch_backend or 'Unconfigured'}", "",
            "Sources at launch:", *([str(p) for p in snapshot.sources] or ["No sources selected"]), "",
            f"Checkpoints: {self.config.checkpoints}", f"Temporary artifacts: {self.config.temporary}",
            f"Logs: {self.config.logs}",
        ])
        if self.service is None and snapshot.notices:
            text += "\n\n" + "\n".join(snapshot.notices)
        if text != self.details.toPlainText():
            self.details.setPlainText(text)

    def show_configuration(self, config):
        self.config = config
        self._refresh_presets()
        self._refresh_cards()

    def _refresh_presets(self):
        self.presets.clear()
        try:
            paths = self.service.list_presets()
        except RetouchingError as exc:
            self.presets.setPlaceholderText("Preset folder unavailable")
            self.preset_folder_error = f"{exc.code}: {exc}"
        else:
            self.preset_folder_error = ""
            for path in paths:
                self.presets.addItem(path.stem, str(path))
            self.presets.setPlaceholderText("" if paths else "No presets found")
        self._show_message(self.command_message)
        self._sync_preset()

    def _sync_preset(self):
        index = self.presets.findData(str(self.service.preset_path), flags=Qt.MatchFlag.MatchFixedString)
        self.presets.setCurrentIndex(index)
        changed = self.service.has_unsaved_changes
        self.preset_label.setText("Preset *" if changed else "Preset")
        self.preset_label.setToolTip("Unsaved pipeline changes" if changed else "Pipeline preset")

    def _select_preset(self, index):
        path = self.presets.itemData(index)
        if path is not None:
            self._load(Path(path))

    def set_locked(self, locked):
        self.setEnabled(not locked)
        if not locked:
            self._refresh_cards()
            self.changed.emit()

    def set_preview_available(self, available):
        self.preview_available = available
        for card in self.stage_cards.values():
            card.set_preview_available(available)

    def set_source_histogram(self, bins):
        self.source_histogram = bins
        for card in self.stage_cards.values():
            if card.levels is not None:
                card.levels.set_histogram(bins)

    def show_diagnostic_operation(self, event):
        card = self.stage_cards.get(event.stage_id)
        if (card is None or (event.operation and card.descriptor.operation != event.operation)
                or (event.operation_version is not None and card.descriptor.version != event.operation_version)):
            return False
        self.focus_stage(event.stage_id)
        return True

    def _collapse_all(self):
        for card in self.stage_cards.values():
            card.expand.setChecked(False)

    def _fill_jump_menu(self):
        menu = self.jump.menu()
        menu.clear()
        for i, status in enumerate(self.service.status.stages, 1):
            state = {"ready": "", "skipped": " · Off", "unavailable": " · Unavailable", "blocked": " · Blocked"}
            action = menu.addAction(f"{i:02}  {status.title.replace('&', '&&')}{state[status.state]}")
            action.triggered.connect(lambda _, key=status.stage.id: self.focus_stage(key))

    def focus_stage(self, stage_id):
        card = self.stage_cards.get(stage_id)
        if card is not None:
            card.expand.setChecked(True)
            self._reveal_card(card)
            card.expand.setFocus()

    def _reveal_card(self, card):
        # insertWidget otherwise queues the first show after this refresh.
        card.show()
        self.scroll.ensureWidgetVisible(card)

        def after_layout():
            # Insertions and expansion can change both the card position and
            # the scroll range. Keep the header in view even for tall forms.
            if card.isVisible():
                bar = self.scroll.verticalScrollBar()
                top = card.y() - bar.value()
                if top < 0 or top + card.height() > self.scroll.viewport().height():
                    bar.setValue(card.y())

        QTimer.singleShot(0, card, after_layout)

    def _refresh_cards(self):
        pipeline = self.service.status
        stages = pipeline.stages
        self.jump.setEnabled(bool(stages))
        self.collapse_all.setEnabled(bool(stages))
        self.undo.setEnabled(self.service.can_undo)
        self.redo.setEnabled(self.service.can_redo)
        modified = self.service.modified_stages()
        self._sync_preset()
        self._show_details(pipeline.definition.name)
        self.empty.setVisible(not stages)
        current_ids = {status.stage.id for status in stages}
        for stage_id in self.stage_cards.keys() - current_ids:
            self._discard_card(stage_id)
        for index, status in enumerate(stages):
            stage = status.stage
            descriptor = self.service.registry.descriptor(stage.operation, stage.operation_version)
            card = self.stage_cards.get(stage.id)
            if card is not None and card.descriptor != descriptor:
                self._discard_card(stage.id)
                card = None
            if card is None:
                card = StageCard(
                    stage.id, descriptor,
                    on_enable=lambda key, enabled: self._command(self.service.set_enabled, key, enabled),
                    on_parameter=lambda key, name, value: self._command(self.service.set_parameter, key, name, value),
                    on_recheck=self._recheck_stage,
                    on_move=self._move_stage,
                    on_remove=self._remove_stage,
                    on_duplicate=self._duplicate,
                    on_reset=lambda key: self._command(self.service.reset_parameters, key),
                    on_models=self.models_requested.emit,
                    on_preview=self.preview_requested.emit,
                    on_insert=self._insert,
                    on_fix=self._fix,
                )
                self.stage_cards[stage.id] = card
                if card.levels is not None:
                    card.levels.set_histogram(self.source_histogram)
                self.cards.insertWidget(index, card)
                card.expand.setChecked(stage.id == self.reveal_stage)
            elif self.cards.indexOf(card) != index:
                self.cards.removeWidget(card)
                self.cards.insertWidget(index, card)
            card.show_status(status, can_move_up=index > 0, can_move_down=index + 1 < len(stages),
                             scaling=self.service.scaling)
            card.show_summary(status, index + 1, stage.id in modified, self.service.guidance(stage.id))
            card.set_preview_available(self.preview_available)
        if self.reveal_stage in self.stage_cards:
            self._reveal_card(self.stage_cards[self.reveal_stage])
        self.reveal_stage = None

    def _discard_card(self, stage_id):
        card = self.stage_cards.pop(stage_id)
        self.cards.removeWidget(card)
        card.hide()
        card.setParent(None)
        card.deleteLater()

    def _command(self, action, *args, **kwargs):
        previous = self.service.status
        try:
            result = editor_command(self, action, *args, **kwargs)
        except RetouchingError as exc:
            self._show_message(f"{exc.code}: {exc}")
            result = None
        else:
            self._show_message("")
        if self.service.status is not previous:
            self._sync_preset()
            self.changed.emit()
        # Defer layout changes until the originating widget's signal has returned.
        self.refresh_timer.start()
        return result

    def _show_message(self, text):
        self.command_message = text
        message = "\n".join(filter(None, (text, self.preset_folder_error, self.service.diagnostics.failure)))
        self.message.setText(message)
        self.message.setVisible(bool(message))

    def _recheck_stage(self, stage_id):
        status = self._command(self.service.recheck, write_unchanged=False)
        if status is None:
            return
        item = next(s for s in status.stages if s.stage.id == stage_id)
        if item.issues or item.dependency_errors:
            self._show_message(f"{item.title} needs attention. See the details on its card.")
        elif item.stage.model_ref:
            self._show_message(f"{item.title} · Required model files verified.")
        else:
            detail = "Dependencies checked." if item.stage.enabled else "Stage is off."
            self._show_message(f"{item.title} · {detail}")

    def _choose_operation(self, checked=False, *, query="", before=None, after=None):
        picker = OperationPicker(self.service.registry.descriptors(), self,
                                 editor=self.service, before=before, after=after,
                                 license_warning=self.service.catalog.license_warning, query=query)
        picker.added.connect(self._added)
        picker.locate.connect(self.focus_stage)
        picker.open()

    def _insert(self, stage_id, before):
        if before:
            self._choose_operation(before=stage_id)
        else:
            self._choose_operation(after=stage_id)

    def _fix(self, stage_id):
        self.show_producer(self.service.guidance(stage_id), stage_id)

    def show_producer(self, guide, stage_id):
        if guide.producer:
            self.focus_stage(guide.producer.stage_id)
        elif guide.suggestion:
            self._choose_operation(query=guide.suggestion, before=stage_id)

    def _duplicate(self, stage_id):
        previous = set(self.stage_cards)
        status = self._command(self.service.duplicate, stage_id)
        if status:
            self.reveal_stage = next(item.stage.id for item in status.stages if item.stage.id not in previous)

    def _added(self, stage_id):
        self.reveal_stage = stage_id
        self._show_message("")
        self._refresh_cards()
        self.changed.emit()

    def _remove_stage(self, stage_id):
        card = self.stage_cards[stage_id]
        position = self.cards.indexOf(card) + 1
        answer = QMessageBox.question(
            self, "Remove stage", f"Remove stage {position} ({card.descriptor.title}) from the pipeline?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Yes:
            self._command(self.service.remove, stage_id)

    def _move_stage(self, stage_id, step):
        order = [stage.id for stage in self.service.status.definition.stages]
        if stage_id in order:
            index = order.index(stage_id)
            target = index + step
            if 0 <= target < len(order):
                order[index], order[target] = order[target], order[index]
                if self._command(self.service.reorder, order) is not None:
                    self.reveal_stage = stage_id

    def _choose_file(self, *, save=False):
        dialog = QFileDialog(self, "Save pipeline" if save else "Open pipeline", str(self.service.preset_folder))
        dialog.setNameFilter("Pipeline JSON (*.json)")
        if save:
            dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
            dialog.setDefaultSuffix("json")
        else:
            dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        try:
            if dialog.exec():
                return Path(dialog.selectedFiles()[0])
            return None
        finally:
            dialog.deleteLater()

    def _new_pipeline(self):
        answer = QMessageBox.question(
            self, "New pipeline", "Clear all stages and start a new pipeline? Any unsaved changes will be lost.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Yes and self._command(self.service.new_pipeline) is not None:
            self.origin = "New pipeline"

    def _open(self):
        path = self._choose_file()
        if path is not None:
            self._load(path)

    def _load(self, path):
        self._sync_preset()
        if self.service.has_unsaved_changes:
            answer = QMessageBox.question(
                self, "Unsaved pipeline changes", f"Discard the current pipeline changes and load {path.name}?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Discard:
                return
        if self._command(self.service.load, path) is not None:
            self.origin = str(path)
            self.scroll.verticalScrollBar().setValue(0)
            if self.service.preset_notice:
                self._show_message(self.service.preset_notice)

    def _save(self):
        path = self._choose_file(save=True)
        if path is None:
            return
        if path.suffix.casefold() != ".json":
            self._show_message("Choose a filename ending in .json to save the pipeline.")
            return
        try:
            self.service.save(path)
        except RetouchingError as exc:
            self._show_message(f"{exc.code}: {exc}")
        else:
            self.origin = str(path)
            self._show_details(self.service.status.definition.name)
            self._show_message(self.service.preset_notice or f"Saved pipeline to {path}")
            self._refresh_presets()
            self._refresh_cards()
            self.changed.emit()
