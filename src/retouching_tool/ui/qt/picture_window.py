"""A separate picture window for an original or a before/after comparison."""

from math import ceil, floor, isclose

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (QApplication, QBoxLayout, QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout,
                               QLabel, QMenu, QProgressBar, QPushButton, QSizePolicy, QToolButton, QVBoxLayout,
                               QWidget)

from ...pipeline.image_state import DefocusEstimate, ImageStatistics, MotionEstimate
from .controls import Choices, ToolRow, icon_button, primary
from .icons import icon
from .photo_grid import display_image, pixmap


class PicturePane(QLabel):
    pixel_picked = Signal(int, int)

    def __init__(self, name, comparison):
        super().__init__(objectName=name)
        self.comparison = comparison
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(130, 120)
        self.setToolTip("Scroll to zoom. Drag to pan.")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._drag_position = None
        self.picking = False
        self._painted_target = QRectF()
        self._native = QImage()

    def show_pixels(self, display):
        self._native = QImage()
        if display is None:
            self._drag_position = None
            self._painted_target = QRectF()
            self.clear()
        else:
            if display.overview is not None:
                self._native = display_image(display)
            self.setPixmap(pixmap(display.overview or display))

    def image_size(self):
        return self.pixmap().size() if self._native.isNull() else self._native.size()

    def paintEvent(self, event):
        pixels = self.pixmap()
        with QPainter(self) as surround:
            surround.fillRect(event.rect(), self.palette().base())
        if pixels.isNull():
            return
        scale = self.comparison.scale()
        center = self.comparison.center
        size = self.image_size()
        width, height = size.width() * scale, size.height() * scale
        with QPainter(self) as painter:
            dpr = self.devicePixelRatioF()
            one_to_one = isclose(scale * dpr, 1.0)
            middle = QPointF(self.width() / 2, self.height() / 2)
            corner = middle - QPointF(center.x() * width, center.y() * height)
            if one_to_one:
                # Align the inspected pixel to the physical grid, including a fractional window offset.
                transform = painter.deviceTransform()
                midpoint = transform.map(middle)
                corner = QPointF((floor(midpoint.x()) - floor(center.x() * size.width()) - transform.dx()) / dpr,
                                 (floor(midpoint.y()) - floor(center.y() * size.height()) - transform.dy()) / dpr)
            target = QRectF(corner.x(), corner.y(), width, height)
            self._painted_target = target
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, not one_to_one)
            if self._native.isNull() or (width * dpr <= pixels.width() and height * dpr <= pixels.height()):
                painter.drawPixmap(target, pixels, QRectF(pixels.rect()))
            else:
                visible = target.intersected(QRectF(self.rect()))
                source = QRectF((visible.x() - corner.x()) / scale, (visible.y() - corner.y()) / scale,
                                visible.width() / scale, visible.height() / scale)
                painter.drawImage(visible, self._native, source)

    def _relative_offset(self, offset):
        size = self.image_size()
        return QPointF(offset.x() / size.width(), offset.y() / size.height())

    def wheelEvent(self, event):
        steps = (event.angleDelta().y() or event.pixelDelta().y()) / 120
        if steps and not self.pixmap().isNull():
            offset = event.position() - QPointF(self.width() / 2, self.height() / 2)
            self.comparison.zoom(steps, self._relative_offset(offset))
            event.accept()
        else:
            event.ignore()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.pixmap().isNull():
            if self.picking:
                point, target, size = event.position(), self._painted_target, self.image_size()
                if not target.isEmpty():
                    x = floor((point.x() - target.x()) * size.width() / target.width())
                    y = floor((point.y() - target.y()) * size.height() / target.height())
                    if 0 <= x < size.width() and 0 <= y < size.height():
                        self.pixel_picked.emit(x, y)
                event.accept()
                return
            self._drag_position = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_position is not None:
            delta = self._drag_position - event.position()
            self._drag_position = event.position()
            self.comparison.pan(self._relative_offset(delta))
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag_position is not None:
            self._drag_position = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
        else:
            super().mouseReleaseEvent(event)


def statistics_text(context):
    lines = []
    for entry in context:
        value = entry.value
        if isinstance(value, ImageStatistics):
            lines.append(f"Last measured mean linear luminance {value.mean_luminance:.3f} · "
                         f"Range {value.minimum:.3f}–{value.maximum:.3f} · "
                         f"Clipped {value.clipped_low:,} dark / {value.clipped_high:,} bright")
        elif isinstance(value, DefocusEstimate):
            if value.reason:
                lines.append(f"No reliable radius ({value.reason}). Auto defocus leaves this photo unchanged.")
            else:
                lines.append(f"Estimated defocus · Gaussian radius {value.radius_px:g} px · "
                             f"Signal strength {entry.confidence:.0%}")
        elif isinstance(value, MotionEstimate):
            if value.reason:
                lines.append(f"No reliable straight streak ({value.reason}). Auto motion leaves this photo unchanged.")
            else:
                lines.append(f"Detected motion · {value.length_px:g} px · {value.angle_degrees:g}° clockwise "
                             f"from horizontal · Signal strength {entry.confidence:.0%}")
    return "\n".join(lines)


class PhotoActions(QWidget):
    """Keyboard and mouse controls common to both preview windows."""

    def __init__(self, *, sample=False):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.previous = icon_button("previous", "Previous photo (Left or Alt+Left)", "previousPhoto")
        if sample:
            self.position = QToolButton(accessibleName="Sample photos and review status",
                                        toolTip="Jump to a photo and see which ones match this draft")
            self.position.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            self.position.setMenu(QMenu(self.position))
            self.position.menu().setStyleSheet("QMenu { menu-scrollable: 1; }")
        else:
            self.position = QLabel()
        self.next = icon_button("next", "Next photo (Right or Alt+Right)", "nextPhoto")
        self.sample = QComboBox(accessibleName="Photos to compare")
        self.sample.addItems(("All photos", "Pinned"))
        self.sample.setVisible(sample)
        for widget in (self.previous, self.position, self.next, self.sample):
            layout.addWidget(widget)
        layout.addSpacing(6)
        self.included = QCheckBox("Included", toolTip="Include this photo in the batch (I)")
        self.pin = icon_button("pin", "Pin for comparison (P)", "previewPin")
        self.pin.setCheckable(True)
        self.notes = icon_button("note", "Review photo (R)", "previewReview")
        for widget in (self.pin, self.notes, self.included):
            layout.addWidget(widget)
        layout.addStretch()
        for key, control in (("I", self.included), ("P", self.pin), ("R", self.notes),
                             ("Left", self.previous), ("Right", self.next),
                             ("Alt+Left", self.previous), ("Alt+Right", self.next)):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(control.click)

    def set_choice(self, choice):
        self.included.setChecked(choice.included)
        self.pin.setChecked(choice.pinned)
        for button, label in ((self.pin, "Unpin (P)" if choice.pinned else "Pin for comparison (P)"),
                              (self.notes, "Edit notes (R)" if choice.review else "Review photo (R)")):
            button.setAccessibleName(label)
            button.setToolTip(label)


class PictureComparison(QWidget):
    SIDE_BY_SIDE, OVERLAY = range(2)

    def __init__(self, source_caption, result_caption, *, source_only=False, photos=None):
        super().__init__()
        self._magnification = None  # Physical display pixels per image pixel, or Fit.
        self.center = QPointF(.5, .5)
        self._result_caption = result_caption
        self._shift_held = False
        self._show_input = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.mode = Choices(["Side-by-side", "Overlay"], glyphs=("split", "overlay"),
                            accessibleName="Comparison view")
        self.controls = self.mode
        self.overlay_hint = QLabel("Shift · input", objectName="hint", toolTip="Hold Shift to view the input")
        self.mode.group.button(self.OVERLAY).setToolTip(self.overlay_hint.toolTip())
        # Holding Shift must not make the toolbar wrap or move the canvas.
        hint_policy = self.overlay_hint.sizePolicy()
        hint_policy.setRetainSizeWhenHidden(True)
        self.overlay_hint.setSizePolicy(hint_policy)
        view_tools = QWidget()
        actions = QHBoxLayout(view_tools)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.addWidget(self.mode)
        actions.addWidget(self.overlay_hint, 1)
        self.zoom_controls = QWidget()
        zoom_row = QHBoxLayout(self.zoom_controls)
        zoom_row.setContentsMargins(0, 0, 0, 0)
        self.zoom_label = QLabel("—", objectName="currentZoom", alignment=Qt.AlignmentFlag.AlignCenter)
        self.zoom_label.setFixedWidth(self.fontMetrics().horizontalAdvance("1600.0%") + 4)
        for label, hint, action in (("−", "Zoom out", lambda: self.zoom(-1)),
                                    ("+", "Zoom in", lambda: self.zoom(1)),
                                    ("100%", "Show one image pixel per screen pixel", self.actual_size),
                                    ("Fit", "Fit and center the image", self.fit)):
            button = QToolButton(text=label, accessibleName=hint, toolTip=hint)
            if label in ("−", "+"):
                button.setIcon(icon("zoomOut" if label == "−" else "zoomIn"))
                button.setAutoRaise(True)
            button.clicked.connect(action)
            zoom_row.addWidget(button)
            if label == "−":
                zoom_row.addWidget(self.zoom_label)
        self.zoom_controls.setEnabled(False)
        actions.addWidget(self.zoom_controls)
        self.tools = ToolRow(photos or QWidget(), view_tools, objectName="previewTools")
        self.tools.row.setContentsMargins(12, 8, 12, 8)
        self.tools.row.setStretch(0, 4)
        self.tools.row.setStretch(1, 5)
        layout.addWidget(self.tools)

        self.workspace = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.workspace.setSpacing(0)
        layout.addLayout(self.workspace, 1)
        self.info = QLabel(self, objectName="photoInfo")
        pictures = QHBoxLayout()
        pictures.setSpacing(3)
        self.before = PicturePane("previewBefore", self)
        self.after = PicturePane("previewAfter", self)
        self.source_label = source_label = QLabel(source_caption, objectName="pictureCaption")
        self.result_label = QLabel(result_caption, objectName="pictureCaption")
        self.source_pane = QWidget()
        self.result_pane = QWidget()
        for pane, caption, picture in ((self.source_pane, source_label, self.before),
                                       (self.result_pane, self.result_label, self.after)):
            column = QVBoxLayout(pane)
            caption.setWordWrap(True)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(0)
            column.addWidget(caption)
            column.addWidget(picture, 1)
            pictures.addWidget(pane, 1)
        self.workspace.addLayout(pictures, 1)
        self.mode.currentIndexChanged.connect(self._change_mode)
        self.controls.setVisible(not source_only)
        self.controls.setEnabled(False)
        self.overlay_hint.hide()
        self.result_pane.setVisible(not source_only)
        self._refresh_zoom = QTimer(self, interval=0, singleShot=True)
        self._refresh_zoom.timeout.connect(self._show_scale)
        self.before.installEventFilter(self)
        self.after.installEventFilter(self)

    def view_state(self):
        return self.mode.currentIndex(), self._magnification, QPointF(self.center)

    def restore_view(self, state):
        mode, magnification, center = state
        self.mode.setCurrentIndex(mode)
        self.center = QPointF(center)
        self._magnification = magnification
        if self.controls.isEnabled():
            self._show_mode(mode)
        self._show_scale()
        self.before.update()
        self.after.update()

    def _show_scale(self):
        if self.zoom_controls.isEnabled():
            zoom = 100 * self.scale() * self.devicePixelRatioF()
            self.zoom_label.setText(f"{zoom:.1f}%" if zoom < 100 else f"{zoom:.0f}%")

    def reveal_input(self, enabled):
        self._show_input = enabled
        self._show_mode(self.mode.currentIndex())

    def showEvent(self, event):
        super().showEvent(event)
        QApplication.instance().installEventFilter(self)

    def hideEvent(self, event):
        QApplication.instance().removeEventFilter(self)
        self._set_shift_held(False)
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Type.Resize and watched in (self.before, self.after):
            self._refresh_zoom.start()
        elif kind == QEvent.Type.WindowDeactivate and watched is self.window():
            self._set_shift_held(False)
        elif (kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress, QEvent.Type.KeyRelease)
              and isinstance(watched, QWidget) and watched.window() is self.window()):
            if event.key() == Qt.Key.Key_Space and event.modifiers() == Qt.KeyboardModifier.NoModifier:
                event.accept()
                return True
            if event.key() == Qt.Key.Key_Shift and kind != QEvent.Type.ShortcutOverride and not event.isAutoRepeat():
                self._set_shift_held(kind == QEvent.Type.KeyPress)
        return False

    def _set_shift_held(self, held):
        if self._shift_held == held:
            return
        self._shift_held = held
        if self.mode.currentIndex() == self.OVERLAY and self.controls.isEnabled():
            self._show_mode(self.OVERLAY)

    def scale(self):
        if self._magnification is not None:
            return self._magnification / self.devicePixelRatioF()
        scale = 1 / self.devicePixelRatioF()
        for pane in (self.before, self.after):
            size = pane.image_size()
            if not pane.parentWidget().isHidden() and not size.isEmpty():
                scale = min(scale, pane.width() / size.width(), pane.height() / size.height())
        return scale

    def _move_center(self, delta):
        point = self.center + delta
        self._show_scale()
        self.center = QPointF(max(0, min(1, point.x())), max(0, min(1, point.y())))
        self.before.update()
        self.after.update()

    def zoom(self, steps, offset=QPointF()):
        old = self.scale()
        physical = old * self.devicePixelRatioF()
        requested = physical * 1.25 ** max(-32, min(32, steps))
        self._magnification = max(min(.05, physical), min(16.0, requested))
        # Keep the image point beneath the cursor fixed as magnification changes.
        self._move_center(offset * (1 / old - 1 / self.scale()))

    def pan(self, delta):
        scale = self.scale()
        self._magnification = scale * self.devicePixelRatioF()
        self._move_center(delta / scale)

    def actual_size(self):
        self._magnification = 1.0
        self._show_scale()
        self.before.update()
        self.after.update()

    def fit(self):
        self._magnification = None
        self.center = QPointF(.5, .5)
        self._show_scale()
        self.before.update()
        self.after.update()

    def _change_mode(self, index):
        self._magnification = self.scale() * self.devicePixelRatioF()
        self._show_mode(index)

    def _show_mode(self, index):
        overlay = index == self.OVERLAY
        self.overlay_hint.setVisible(overlay and not self._show_input)
        before = self._shift_held or self._show_input
        self.source_pane.setVisible(not overlay or before)
        self.result_pane.setVisible(not overlay or not before)
        self._refresh_zoom.start()

    def display_input(self, original):
        self.info.setText(f"{original.width} × {original.height} px   ·   sRGB")
        self.before.show_pixels(original)
        self.zoom_controls.setEnabled(True)
        self._refresh_zoom.start()

    def display(self, preview):
        self.display_input(preview.original)
        if preview.result is not None:
            self.after.show_pixels(preview.result)
            self.result_label.setText(preview.result_caption or self._result_caption)
            self.controls.show()
            self.controls.setEnabled(True)
            self._show_mode(self.mode.currentIndex())

    def clear(self):
        self.info.clear()
        self.before.show_pixels(None)
        self.after.show_pixels(None)
        self.zoom_controls.setEnabled(False)
        self.zoom_label.setText("—")


def preview_footer(layout):
    bar = QFrame(objectName="previewFooter")
    actions = QHBoxLayout(bar)
    actions.setContentsMargins(12, 8, 12, 8)
    actions.setSpacing(12)
    layout.addWidget(bar)
    return actions


def tile_status(tiles):
    text = f"{tiles.backend.upper()} · {tiles.completed}/{tiles.total} tiles"
    if 0 < tiles.completed < tiles.total:
        remaining = ceil(tiles.elapsed * (tiles.total - tiles.completed) / tiles.completed)
        minutes, seconds = divmod(remaining, 60)
        text += f" · ~{minutes}m {seconds:02}s left" if minutes else f" · ~{seconds}s left"
    return text


class RenderProgressDialog(QDialog):
    def __init__(self, preview):
        super().__init__(preview)
        self.setWindowTitle(preview.windowTitle())
        self.setWindowModality(Qt.WindowModality.WindowModal)
        layout = QVBoxLayout(self)
        self.message = QLabel(textFormat=Qt.TextFormat.PlainText)
        layout.addWidget(self.message)
        self.bar = QProgressBar(accessibleName="Preview progress")
        self.bar.setRange(0, 0)
        self.bar.setMinimumWidth(300)
        layout.addWidget(self.bar)
        actions = QHBoxLayout()
        actions.addStretch()
        self.cancel_preview = QPushButton("Cancel preview", autoDefault=False)
        actions.addWidget(self.cancel_preview)
        self.close_preview = QPushButton("Close preview", autoDefault=False)
        self.close_preview.clicked.connect(self.reject)
        actions.addWidget(self.close_preview)
        layout.addLayout(actions)

    def show_progress(self, message, tiles, stopping):
        self.message.setText(message)
        self.cancel_preview.setEnabled(not stopping)
        self.bar.setRange(0, tiles.total if tiles else 0)
        if tiles:
            self.bar.setValue(tiles.completed)

    def reject(self):
        self.parentWidget().reject()


class PictureWindow(QDialog):
    edit_stage = Signal(str)

    def __init__(self, parent, preview):
        super().__init__(parent)
        self.resize(850, 650)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.photos = PhotoActions()
        self.comparison = PictureComparison("Source", "Pipeline result", source_only=True, photos=self.photos)
        layout.addWidget(self.comparison, 1)
        self.statistics = QLabel(objectName="previewStatistics", wordWrap=True)
        self.statistics.setContentsMargins(12, 5, 12, 5)
        layout.addWidget(self.statistics)
        self.warning_panel = QWidget()
        warning_actions = QHBoxLayout(self.warning_panel)
        warning_actions.setContentsMargins(12, 5, 12, 5)
        self.warning_picker = QComboBox(accessibleName="Stage warning")
        warning_actions.addWidget(self.warning_picker)
        self.warning_text = QLabel(wordWrap=True, objectName="photoWarning", textFormat=Qt.TextFormat.PlainText)
        warning_actions.addWidget(self.warning_text, 1)
        self.edit_warning = QPushButton("Edit stage…", autoDefault=False)
        self.edit_warning.clicked.connect(lambda: self.edit_stage.emit(self.warning_picker.currentData()[0]))
        warning_actions.addWidget(self.edit_warning)
        self.warning_picker.currentIndexChanged.connect(self._show_warning)
        layout.addWidget(self.warning_panel)
        actions = preview_footer(layout)
        self.previous, self.position, self.next = self.photos.previous, self.photos.position, self.photos.next
        self.operations = QPushButton("Edit operation…", objectName="previewOperation", autoDefault=False)
        self.operations.setIcon(icon("models"))
        self.operations.setProperty("hasMenu", True)
        self.operations.setMenu(QMenu(self.operations))
        self.operations.hide()
        actions.addWidget(self.operations)
        self.processed = False
        self.feedback = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        actions.addWidget(self.feedback, 1)
        self.run_pipeline = QPushButton("Run pipeline", objectName="runPreviewPipeline", autoDefault=False)
        primary(self.run_pipeline, "play")
        actions.addWidget(self.comparison.info)
        actions.addWidget(self.run_pipeline)
        self.display(preview)
        self.render_dialog = RenderProgressDialog(self)
        self.render_dialog.setWindowTitle("Pipeline preview")
        self.finished.connect(self.render_dialog.hide)
        self.finished.connect(self.comparison.clear)

    def set_operations(self, stages):
        menu = self.operations.menu()
        menu.clear()
        for pos, item in enumerate(stages, 1):
            extra = " · Off" if not item.stage.enabled else ""
            action = menu.addAction(f"{pos:02d}  {item.title}{extra}")
            action.setEnabled(not item.issues)
            action.triggered.connect(lambda _, key=item.stage.id: self.edit_stage.emit(key))
        self.operations.setVisible(bool(stages))

    def _show_warning(self, index):
        if index >= 0:
            _, title, message = self.warning_picker.itemData(index)
            self.warning_text.setText(f"{title} · {message}")

    def display(self, preview):
        self.processed = preview.result is not None
        warnings = preview.pipeline_warnings
        self.warning_picker.clear()
        for i, warning in enumerate(warnings, 1):
            self.warning_picker.addItem(f"Warning {i} of {len(warnings)}", warning)
        self.warning_picker.setVisible(len(warnings) > 1)
        self.warning_panel.setVisible(bool(warnings))
        self.setWindowTitle(preview.title)
        self.comparison.display(preview)
        measurements = statistics_text(preview.context)
        self.statistics.setText(measurements)
        self.statistics.setVisible(bool(measurements))
