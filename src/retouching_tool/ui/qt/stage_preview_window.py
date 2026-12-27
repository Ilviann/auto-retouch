"""Modal stage comparison, including local draft settings and preview scheduling."""

from time import monotonic

from PySide6.QtCore import Qt, QSignalBlocker, QTimer, Signal
from PySide6.QtWidgets import (QBoxLayout, QDialog, QFormLayout, QFrame, QLabel, QMessageBox, QProgressBar,
                               QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from ...application.preview import PreviewProgress, StagePreviewMode
from ...config import ScalingSettings
from ...errors import PreviewCancelled, ResizeApprovalRequired, RetouchingError
from ...pipeline.definition import BooleanParameter, MaskTargetParameter
from ...pipeline.image_state import FACE_REGIONS
from .controls import Choices, primary, title
from .editor_task import editor_command
from .icons import IconLabel, icon
from .picture_window import PhotoActions, PictureComparison, RenderProgressDialog, preview_footer, statistics_text, tile_status
from .stage_card import ChoiceControl, ScalingControl, parameter_control, populate_parameter_form, update_choice_dependents


def confirm_resize(parent, message):
    buttons = QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
    return QMessageBox.question(parent, "Allow temporary resizing?", message, buttons,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes


class StagePreviewWindow(QDialog):
    rendered = Signal()
    navigate = Signal(int)
    scope_requested = Signal()

    def __init__(self, parent, stage, descriptor, filename, *, through_stage, submit, save, neutral_settings=None,
                 guide=None, photo_id=None, stage_number=None, scaling=ScalingSettings()):
        super().__init__(parent, objectName="stagePreviewWindow")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(1240, 790)
        self._submit, self._save = submit, save
        self.descriptor = descriptor
        self.stage = stage
        self.through_stage = through_stage
        self._set_title(filename)
        self._guide = guide
        self.photo_id = photo_id
        self._visited = {}
        self._rendered_parameters = None
        self._faces = None
        self._initial = {}
        self._neutral_settings = neutral_settings
        self._original = dict(stage.parameters)
        self._draft = self._original.copy()
        self._requested = self._original.copy()
        self._submitted = None
        self._future = None
        self._resize_approvals = ()
        self._failed = False
        self._cancelled = False
        self._close_requested = False
        self._live_timer = QTimer(self, interval=120, singleShot=True)
        self._live_timer.timeout.connect(self.start_preview)
        self._poll_timer = QTimer(self, interval=35)
        self._poll_timer.timeout.connect(self._finish_preview)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.photos = PhotoActions(sample=True)
        self.photos.setVisible(photo_id is not None)
        self.photos.previous.clicked.connect(lambda: self.navigate.emit(-1))
        self.photos.next.clicked.connect(lambda: self.navigate.emit(1))
        self.previous, self.next = self.photos.previous, self.photos.next
        self.comparison = PictureComparison("Before this stage" if through_stage else "Source", "After this stage",
                                            photos=self.photos)
        layout.addWidget(self.comparison, 1)
        # Show progress only in the empty result pane. A refresh keeps both previous images visible.
        pending = QVBoxLayout(self.comparison.after)
        pending.addStretch()
        self.pending_title = title("")
        self.pending_detail = QLabel(objectName="hint")
        for label in (self.pending_title, self.pending_detail):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(True)
            label.hide()
            pending.addWidget(label)
        pending.addStretch()
        self.inspector = QFrame(objectName="inspector")
        self.comparison.workspace.addWidget(self.inspector)
        panel = QVBoxLayout(self.inspector)
        panel.setContentsMargins(0, 0, 0, 0)
        panel.setSpacing(0)
        self.settings_scroll = QScrollArea(widgetResizable=True, objectName="stageSettingsScroll")
        self.settings_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        panel.addWidget(self.settings_scroll, 1)
        settings = QWidget()
        content = QVBoxLayout(settings)
        content.setContentsMargins(16, 16, 16, 12)
        content.setSpacing(10)
        if stage_number is not None:
            content.addWidget(QLabel(f"STAGE {stage_number:02d}", objectName="stageNumber"))
        heading = title(descriptor.title, point_increase=5)
        heading.setWordWrap(True)
        content.addWidget(heading)
        self.target = QLabel(objectName="previewTarget", wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.target.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.target.setVisible(guide is not None)
        self.switch_scope = QPushButton("Preview in pipeline", autoDefault=False)
        self.switch_scope.clicked.connect(self.scope_requested)
        self.switch_scope.hide()
        content.addWidget(self.target)
        content.addWidget(self.switch_scope)
        self.settings_toggle = QPushButton("Settings", checkable=True, checked=True, autoDefault=False)
        self.settings_toggle.hide()
        self.settings_toggle.toggled.connect(self.settings_scroll.setVisible)

        self._controls = {}
        self.pick_neutral = None
        self.levels = None
        self._levels_input = None
        self._point_to_pick = ""
        if descriptor.editable_parameters:
            content.addWidget(self._section("Adjustments"))
            form = QFormLayout()
            form.setVerticalSpacing(9)
            content.addLayout(form)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            for parameter in descriptor.editable_parameters:
                control = parameter_control(parameter)
                self._controls[parameter.name] = control
                control.setValue(self._original[parameter.name])
                self._initial[parameter.name] = control.value()
                # Let the form wrap long rows at the styled combo's full text width.
                if not isinstance(control, ScalingControl):
                    control.setMinimumWidth(max(control.minimumWidth(), 95))
                hint = ("Updates the preview automatically." if parameter.preview_on_change
                        else "Select Preview changes to update the preview.")
                if isinstance(control, ScalingControl):
                    control.set_defaults(scaling, preview_hint=hint)
                elif isinstance(parameter, BooleanParameter) and parameter.help_text:
                    control.setToolTip(parameter.help_text + "\n" + hint)
                else:
                    control.setToolTip(hint)
                signal = control.currentIndexChanged if isinstance(control, ChoiceControl) else control.valueChanged
                signal.connect(lambda _, p=parameter, widget=control:
                               self._change(p, widget.value(), self._initial[p.name]))
            self.levels = populate_parameter_form(form, descriptor, self._controls, preview=True)
            if self.levels is not None:
                self.levels.pick_requested.connect(self._arm_levels_picker)
                self.comparison.before.pixel_picked.connect(self._pick_level)
            for target in descriptor.parameters:
                if isinstance(target, MaskTargetParameter):
                    toggle = self._controls[target.name]
                    for option in descriptor.parameters:
                        if isinstance(option, BooleanParameter) and option.optional_context_key:
                            region = self._controls[option.name]
                            region.setDisabled(toggle.isChecked())
                            toggle.toggled.connect(region.setDisabled)
            update_choice_dependents(descriptor, self._controls)
            if descriptor.neutral_picker:
                self.pick_neutral = QPushButton("Pick neutral from input", checkable=True, autoDefault=False)
                self.pick_neutral.setToolTip("Click a gray card or neutral midtone to reuse this correction across photos.")
                self.pick_neutral.setEnabled(False)
                self.pick_neutral.toggled.connect(self._arm_picker)
                self.comparison.before.pixel_picked.connect(self._pick)
                form.addRow(self.pick_neutral)
            if descriptor.changes_pixels:
                hint = ("Strength changes the operation. " if "strength" in self._controls else "")
                hint += "Blending mixes its result with the input."
                form.addRow(QLabel(hint, wordWrap=True, objectName="hint"))

        self.preview_mode = Choices(list(StagePreviewMode), radio=True, accessibleName="Stage preview mode")
        self.preview_mode.setVisible(descriptor.changes_pixels)
        self.preview_mode.currentIndexChanged.connect(self.start_preview)
        if descriptor.changes_pixels:
            content.addWidget(self._section("Display"))
        content.addWidget(self.preview_mode)
        self.scope_note = QLabel(wordWrap=True, objectName="draftScope")
        self.scope_note.setText("Apply updates this stage for all included photos." if stage.enabled else
                                "Apply saves this stage for all included photos. The stage stays off.")
        self.scope_note.setVisible(bool(descriptor.editable_parameters))
        content.addStretch()
        content.addWidget(self.scope_note)
        self.settings_scroll.setWidget(settings)
        self.draft_actions = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.draft_actions.setSpacing(9)
        panel.addLayout(self.draft_actions)
        self._has_manual_settings = any(not p.preview_on_change for p in descriptor.editable_parameters)
        self._manual_refresh = self._has_manual_settings
        self.render_dialog = RenderProgressDialog(self)
        self.render_dialog.cancel_preview.clicked.connect(self._cancel_preview)
        self.apply_preview = QPushButton("Preview changes", objectName="previewChanges", autoDefault=False)
        self.apply_preview.clicked.connect(self._preview_changes)
        self.draft_actions.addWidget(self.apply_preview)
        self.revert = QPushButton("Revert draft", objectName="revertDraft", autoDefault=False)
        self.revert.setIcon(icon("undo"))
        self.revert.clicked.connect(self._revert_draft)
        self.apply = QPushButton("Apply to pipeline", objectName="applyDraft", autoDefault=False)
        primary(self.apply, "play")
        self.apply.clicked.connect(self._apply_draft)
        for control in (self.revert, self.apply):
            control.setVisible(bool(descriptor.editable_parameters))
            self.draft_actions.addWidget(control)

        self.statistics = QLabel(objectName="previewStatistics", wordWrap=True)
        self.feedback = QLabel(objectName="stagePreviewFeedback", wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.statistics.setContentsMargins(12, 5, 12, 5)
        self.statistics.hide()
        layout.addWidget(self.statistics)
        self.feedback.hide()
        actions = preview_footer(layout)
        self.ready_mark = IconLabel("ready", 20)
        actions.addWidget(self.ready_mark)
        self.status = QLabel(objectName="previewStatus")
        actions.addWidget(self.status)
        self.cancel_preview = QPushButton("Cancel preview", autoDefault=False)
        self.cancel_preview.clicked.connect(self._cancel_preview)
        actions.addWidget(self.cancel_preview)
        self.live_progress = QProgressBar(accessibleName="Automatic preview progress", textVisible=False,
                                          objectName="liveProgress")
        self.live_progress.setFixedSize(96, 6)
        if self._has_manual_settings and not any(p.preview_on_change for p in descriptor.editable_parameters):
            self.live_progress.hide()
        actions.addWidget(self.feedback, 1)
        self.feedback.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        actions.addStretch(0)
        actions.addWidget(self.live_progress)
        actions.addWidget(self.comparison.info)
        actions.addWidget(self.settings_toggle)
        self.close_button = QPushButton("Close", objectName="closeStagePreview", autoDefault=False)
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.close_button)
        self._update_actions()
        self.finished.connect(self.comparison.clear)
        self.finished.connect(self._clear_levels_input)

    def _set_title(self, filename):
        scope = "Preview in pipeline" if self.through_stage else "Preview"
        self.setWindowTitle(f"{scope} · {self.descriptor.title} · {filename}")

    @staticmethod
    def _section(text):
        heading = title(text, point_increase=1)
        heading.setObjectName("inspectorHeading")
        return heading

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = max(365 if self.levels else 345, self.settings_scroll.widget().minimumSizeHint().width() + 16)
        wide = event.size().width() >= max(930, width + 560)
        direction = QBoxLayout.Direction
        self.comparison.workspace.setDirection(direction.LeftToRight if wide else direction.TopToBottom)
        self.draft_actions.setDirection(direction.TopToBottom if wide else direction.LeftToRight)
        self.draft_actions.setContentsMargins(16, 8, 16, 16 if wide else 8)
        self.settings_toggle.setVisible(not wide)
        if wide:
            self.inspector.setFixedWidth(width)
            self.settings_scroll.setMaximumHeight(16777215)
        else:
            self.inspector.setMinimumWidth(0)
            self.inspector.setMaximumWidth(16777215)
            self.settings_scroll.setMaximumHeight(max(90, min(228, event.size().height() // 3)))
        self.settings_scroll.setVisible(wide or self.settings_toggle.isChecked())

    def _revert_draft(self):
        if self.levels:
            self.levels.set_limits(self._original["input_black"], self._original["input_white"])
        for name, value in self._original.items():
            control = self._controls[name]
            with QSignalBlocker(control):
                control.setValue(value)
        self._draft = self._original.copy()
        update_choice_dependents(self.descriptor, self._controls)
        for target in self.descriptor.parameters:
            if isinstance(target, MaskTargetParameter):
                for option in self.descriptor.parameters:
                    if isinstance(option, BooleanParameter) and option.optional_context_key:
                        self._controls[option.name].setDisabled(self._draft[target.name])
        if self.levels:
            self.levels.refresh()
        self._preview_changes()

    def _apply_draft(self):
        try:
            editor_command(self, self._save, self._draft.copy(), image_id=self.photo_id)
        except RetouchingError as exc:
            self.feedback.setText(f"{exc.code}: {exc}")
            self.feedback.show()
            return False
        self._original = self._draft.copy()
        self._initial = {name: control.value() for name, control in self._controls.items()}
        self._update_actions()
        return True

    def change_photo(self, image):
        self._live_timer.stop()
        self.photo_id = image.image_id
        self._set_title(image.path.name)
        self.render_dialog.setWindowTitle(self.windowTitle())
        self.comparison.clear()
        if self.pick_neutral:
            self.pick_neutral.setChecked(False)
            self.pick_neutral.setEnabled(False)
        if self.levels:
            self.levels.clear_picker()
            self._clear_levels_input()
            for button in self.levels.pickers.values():
                button.setEnabled(False)
        self._faces = self._rendered_parameters = self._submitted = None
        self._resize_approvals = ()
        self.feedback.hide()
        self.statistics.hide()
        self._preview_changes()

    def sample_status(self, image_id):
        viewed = self._visited.get(image_id)
        if viewed is None:
            return "Not yet viewed"
        return "Current settings" if viewed == self._draft else "Earlier settings"

    def _clear_levels_input(self):
        self._levels_input = None

    def _arm_levels_picker(self, name):
        self._point_to_pick = name
        if name:
            self.comparison.mode.setCurrentIndex(self.comparison.SIDE_BY_SIDE)
        self._arm_picker(bool(name))

    def _pick_level(self, x, y):
        name, image = self._point_to_pick, self._levels_input
        if not name or image is None or not (0 <= x < image.width and 0 <= y < image.height):
            return
        start = (y * image.width + x) * 3
        rgb = image.rgb[start:start + 3]
        channel = self._controls["channel"].value()
        if channel == "RGB":
            value = max(rgb) if name == "input_black" else min(rgb)
        else:
            value = rgb[("Red", "Green", "Blue").index(channel)]
        control = self._controls[name]
        if not control.minimum() <= value <= control.maximum():
            self.feedback.setText(f"Sampled {value}. Choose an {name.replace('_', ' ')} point "
                                  f"between {control.minimum()} and {control.maximum()}.")
            self.feedback.show()
            return
        control.setValue(value)
        self.levels.clear_picker()
        self.feedback.hide()

    def _arm_picker(self, armed):
        before = self.comparison.before
        before.picking = armed
        self.comparison.reveal_input(armed)
        before.setCursor(Qt.CursorShape.CrossCursor if armed else Qt.CursorShape.OpenHandCursor)

    def _pick(self, x, y):
        try:
            settings = self._neutral_settings(x, y)
        except RetouchingError as exc:
            self.feedback.setText(str(exc))
            self.feedback.show()
            return
        for name, value in settings.items():
            self._controls[name].setValue(value)
        self.feedback.hide()
        self.pick_neutral.setChecked(False)

    def _change(self, parameter, value, initial):
        update_choice_dependents(self.descriptor, self._controls)
        name = parameter.name
        self._draft[name] = self._original[name] if value == initial else value
        if parameter.preview_on_change:
            self._requested[name] = self._draft[name]
            if not self._close_requested and (self._future is None or not self.progress.cancelled):
                self._live_timer.start()
        self._update_actions()

    def _preview_changes(self):
        self._requested = self._draft.copy()
        self._manual_refresh = self._has_manual_settings
        if self._failed:
            self._submitted = None
        self._live_timer.stop()
        self.start_preview()
        self._update_actions()

    def start_preview(self):
        request = (self._requested.copy(), self.preview_mode.currentText())
        if self._close_requested or self._future is not None or request == self._submitted:
            self._update_actions()
            return
        guide = self._guide(request[0]) if self._guide else None
        if guide and guide.needs:
            self._failed = True
            self.feedback.setText(guide.fix)
            self.feedback.show()
            self._update_actions()
            return
        self._submitted = request
        self.progress = PreviewProgress()
        self._started = monotonic()
        self._cancelled = False
        self._future = self._submit(request[0], self._resize_approvals, request[1])
        self._failed = False
        self._poll_timer.start()
        self._update_actions()

    def _finish_preview(self):
        if not self._future.done():
            self._update_progress()
            return
        future, self._future = self._future, None
        self._poll_timer.stop()
        current = (self._requested, self.preview_mode.currentText()) == self._submitted
        try:
            preview = future.result()
            self.progress.check_cancelled()
        except PreviewCancelled:
            self._submitted = None
            self._cancelled = True
            self._manual_refresh = False
        except RetouchingError as exc:
            self._failed = current
            if current:
                self.render_dialog.hide()
                self.feedback.setText(f"{exc.code}: {exc}")
                self.feedback.show()
                if (isinstance(exc, ResizeApprovalRequired) and not self._close_requested
                        and confirm_resize(self, f"{exc}\nAllow this for this stage preview?")):
                    self._resize_approvals += (exc.stage_id,)
                    self._submitted = None
        else:
            if current:
                self.comparison.display(preview)
                self._rendered_parameters = self._submitted[0].copy()
                self._visited[self.photo_id] = self._rendered_parameters
                faces = next((entry.value for entry in preview.context if entry.spec == FACE_REGIONS), None)
                self._faces = len(faces.regions) if faces is not None else None
                self.rendered.emit()
                if self.levels is not None and self._levels_input is not preview.original:
                    self._levels_input = preview.original
                    self.levels.set_histogram(preview.original.histogram)
                    for button in self.levels.pickers.values():
                        button.setEnabled(True)
                if self.pick_neutral is not None:
                    self.pick_neutral.setEnabled(True)
                measurements = statistics_text(preview.context)
                self.statistics.setText(measurements)
                self.statistics.setVisible(bool(measurements))
                self.feedback.setText(preview.stage_warning or "")
                self.feedback.setVisible(bool(preview.stage_warning))
        # An approved resize retries the same request with the same progress UI.
        if current and self._submitted is not None:
            self._manual_refresh = False
        if self._close_requested:
            self._close_requested = False
            self.close_button.setEnabled(True)
            self._update_actions()
            self.reject()
        else:
            if not self._cancelled and not self._live_timer.isActive():
                self.start_preview()
            self._update_actions()

    def _cancel_preview(self):
        self._live_timer.stop()
        self.progress.cancel()
        self._update_progress()

    def _update_progress(self):
        tiles = self.progress.tiles
        stopping = self.progress.cancelled
        elapsed = int(monotonic() - self._started)
        original = self.progress.original
        if tiles and original is not None and self.comparison.before.pixmap().isNull():
            self.comparison.display_input(original)
        pending = bool(tiles and not self._manual_refresh and self.comparison.after.pixmap().isNull())
        if pending:
            minutes, seconds = divmod(elapsed, 60)
            self.pending_title.setText(tiles.title)
            percent = 100 * tiles.completed // tiles.total
            self.pending_detail.setText(f"{percent}% complete · {minutes}:{seconds:02} elapsed")
        self.pending_title.setVisible(pending)
        self.pending_detail.setVisible(pending)
        if stopping:
            message = "Stopping after the current tile…" if tiles else "Stopping preview…"
        elif tiles:
            message = tile_status(tiles)
        else:
            message = f"Rendering preview… {elapsed}s"
        self.cancel_preview.setEnabled(not stopping)
        self.status.setText(message)
        self.status.setToolTip(tiles.title if tiles else "")
        if self._manual_refresh:
            if tiles:
                message = f"{tiles.title}\n{message}"
            self.render_dialog.show_progress(message, tiles, stopping)
        elif tiles:
            self.live_progress.setRange(0, tiles.total)
            self.live_progress.setValue(tiles.completed)
        else:
            self.live_progress.setRange(0, 0)

    def _update_actions(self):
        unapplied = self._draft != self._requested
        changed = self._draft != self._original
        self.photos.setEnabled(self._future is None and not self._close_requested)
        self.photos.notes.setEnabled(self._rendered_parameters is not None)
        self.apply.setEnabled(changed and self._future is None and not self._close_requested)
        self.revert.setEnabled(changed and not self._close_requested)
        if self._guide:
            guide = self._guide(self._draft)
            scope = "In pipeline" if self.through_stage else "Standalone"
            parts = [scope, guide.target]
            if self._faces is not None and guide.target.startswith("Detected faces"):
                parts.append(f"{self._faces} detected" if self._faces else "0 detected · edit skipped")
            if guide.warning:
                parts.append(guide.warning)
            if guide.needs:
                parts.append(guide.fix)
            self.target.setText(" · ".join(parts))
            self.switch_scope.setVisible(bool(guide.needs and not self.through_stage and
                                              guide.producer and guide.fix.startswith("Preview in pipeline")))
            self.switch_scope.setEnabled(self._future is None)
        if self.photo_id:
            matches = sum(settings == self._draft for settings in self._visited.values())
            pending = " · Unrendered changes" if self._rendered_parameters != self._draft else ""
            scope = "Apply affects all included photos" if self.stage.enabled else "Apply saves settings and keeps this stage off"
            self.scope_note.setText(f"{scope} · {matches} viewed with these settings{pending}")
        busy = self._future is not None
        self.render_dialog.close_preview.setEnabled(not self._close_requested)
        self.cancel_preview.setVisible(busy and not self._manual_refresh)
        if busy:
            self._update_progress()
        else:
            self.live_progress.setRange(0, 1)
            self.live_progress.setValue(0)
            self.pending_title.hide()
            self.pending_detail.hide()
            self.status.setToolTip("")
            if self._cancelled:
                self.status.setText("Preview canceled")
            elif unapplied or self._live_timer.isActive():
                self.status.setText("Changes pending")
            else:
                self.status.setText("Preview failed" if self._failed else "Ready")
        self.render_dialog.setVisible(busy and self._manual_refresh)
        self.ready_mark.setVisible(self.status.text() == "Ready")
        retry = self._failed or self._cancelled
        self.apply_preview.setVisible(self._has_manual_settings or retry)
        self.apply_preview.setEnabled(not self._close_requested and (unapplied or retry))

    def reject(self):
        self._live_timer.stop()
        if self._future is not None:
            self._close_requested = True
            self.progress.cancel()
            self.close_button.setEnabled(False)
            self._update_actions()
            return
        if self._draft != self._original:
            buttons = (QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                       | QMessageBox.StandardButton.Cancel)
            choice = QMessageBox.question(self, "Save stage settings?",
                                          "Save the changed settings for this pipeline stage?",
                                          buttons, QMessageBox.StandardButton.Save)
            if choice == QMessageBox.StandardButton.Cancel:
                if not self._cancelled:
                    self.start_preview()
                return
            if choice == QMessageBox.StandardButton.Save and not self._apply_draft():
                return
        super().reject()
