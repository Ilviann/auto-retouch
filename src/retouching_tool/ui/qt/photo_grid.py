"""In-memory thumbnails for the current scan, with one background decode at a time."""

from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QRect, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QColorSpace, QIcon, QImage, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QListView, QListWidget, QListWidgetItem, QMenu, QStyle,
                               QStyledItemDelegate, QStyleOptionButton)

from ...application.curation import Choice, Review
from ...application.preview import THUMBNAIL_SIZE
from ...errors import RetouchingError


SRGB = QColorSpace(QColorSpace.NamedColorSpace.SRgb)
THUMBNAIL_SIZES = (("Small", 80), ("Medium", 160), ("Large", THUMBNAIL_SIZE))


def display_image(display):
    image = QImage(display.rgb, display.width, display.height, display.width * 3, QImage.Format.Format_RGB888)
    image.setColorSpace(SRGB)
    return image


def pixmap(display):
    return QPixmap.fromImage(display_image(display).copy())


class PhotoTile(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return self.parent().gridSize()

    @staticmethod
    def check_rect(rect):
        return QRect(rect.left() + 6, rect.top() + 6, 22, 22)

    def paint(self, painter, option, index):
        grid = self.parent()
        rect = option.rect.adjusted(2, 2, -2, -2)
        palette = option.palette
        accent = palette.highlight().color()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        painter.save()
        painter.setClipRect(rect)
        painter.fillRect(rect, palette.base())
        area = rect.adjusted(3, 3, -3, -option.fontMetrics.height() - 9)
        neutral = QColor("#353535") if palette.base().color().lightness() < 128 else QColor("#e6e6e6")
        painter.fillRect(area, palette.base() if QApplication.instance().property("contrastMode") else neutral)
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if icon:
            icon.paint(painter, area, Qt.AlignmentFlag.AlignCenter)
        if selected:
            painter.setPen(QPen(accent, 3))
            painter.drawRect(rect.adjusted(1, 1, -2, -2))
        if option.state & QStyle.StateFlag.State_HasFocus:
            painter.setPen(QPen(palette.text().color(), 1, Qt.PenStyle.DotLine))
            painter.drawRect(rect.adjusted(3, 3, -4, -4))
        check = QStyleOptionButton()
        check_area = self.check_rect(option.rect)
        check.palette = palette
        enabled = index.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked.value
        check.state = QStyle.StateFlag.State_Enabled | (QStyle.StateFlag.State_On if enabled else QStyle.StateFlag.State_Off)
        painter.fillRect(check_area, palette.base())
        check.rect = check_area.adjusted(3, 3, -3, -3)
        grid.style().drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorCheckBox, check, painter, grid)
        row = index.row()
        badges = []
        if row in grid.conflicts:
            badges.append("Conflict")
        elif row in grid.unreadable:
            badges.append("Error")
        if row in grid.pinned:
            badges.append("Pinned")
        if row in grid.reviews:
            badges.append("Note")
        if badges:
            self._paint_badges(painter, option, area, check_area, badges)
        painter.setPen(palette.text().color())
        caption = option.fontMetrics.elidedText(index.data(), Qt.TextElideMode.ElideMiddle, rect.width() - 12)
        painter.drawText(QRect(rect.left(), area.bottom(), rect.width(), rect.bottom() - area.bottom() - 1),
                         Qt.AlignmentFlag.AlignCenter, caption)
        painter.restore()

    @staticmethod
    def _paint_badges(painter, option, area, check_area, badges):
        # Keep the whole stack beside the checkbox, even at Small with large UI fonts.
        space = area.adjusted(0, 2, -2, -2)
        space.setLeft(check_area.right() + 2)
        widths = [option.fontMetrics.horizontalAdvance(badge) + 10 for badge in badges]
        height = option.fontMetrics.height() + 3
        scale = min(1, space.width() / max(widths), space.height() / (len(badges) * (height + 2) - 2))
        painter.save()
        painter.translate(space.right() + 1, space.top())
        painter.scale(scale, scale)
        for i, (badge, width) in enumerate(zip(badges, widths)):
            rect = QRect(-width, i * (height + 2), width, height)
            warning = badge in ("Conflict", "Error")
            painter.fillRect(rect, QColor("#942b35") if warning else option.palette.highlight())
            painter.setPen(QColor("white") if warning else option.palette.highlightedText().color())
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, badge)
        painter.restore()

    def editorEvent(self, event, model, option, index):
        # The grid handles only the anchored indicator and keyboard toggles.
        return False


class PhotoGrid(QListWidget):
    dropped = Signal(tuple)
    marked = Signal()
    review_requested = Signal(int)
    histogram_changed = Signal(object)
    _histogram_role = Qt.ItemDataRole.UserRole + 1

    def __init__(self, preview_service):
        super().__init__(objectName="batchImages")
        self.preview_service = preview_service
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setWrapping(True)
        self.setWordWrap(False)
        self.setUniformItemSizes(True)
        self.pinned = set()
        self.reviews = {}
        self.conflicts = set()
        self.unreadable = set()
        self._filter = "all"
        self._visible = []
        self._pending = {}
        self._priority = []
        self._checking = None
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setItemDelegate(PhotoTile(self))
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.set_thumbnail_size(1)
        self.setMinimumHeight(140)
        self.setAccessibleName("Source photos. Double-click or press Enter to preview. Check photos to include them in the batch.")
        self._placeholder = self.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon)
        self._warning = self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)
        self._index = None
        self._future = None
        self._closing = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="desktop-thumbnail")
        self._timer = QTimer(self, interval=10, singleShot=True)
        self._timer.timeout.connect(self._load_next)
        self.itemSelectionChanged.connect(self.publish_histogram)
        self.verticalScrollBar().valueChanged.connect(self._prioritize)

    def set_thumbnail_size(self, size):
        _, edge = THUMBNAIL_SIZES[size]
        # Leave the tile borders and filename outside the square image area.
        self.setGridSize(QSize(edge + 10, edge + self.fontMetrics().height() + 16))
        self.setIconSize(QSize(edge, edge))
        self.doItemsLayout()
        if self.currentItem() and not self.currentItem().isHidden():
            self.scrollToItem(self.currentItem())
        self._prioritize()

    def _prioritize(self):
        if not self._pending:
            return
        columns = max(1, self.viewport().width() // self.gridSize().width())
        start = self.verticalOffset() // self.gridSize().height() * columns
        count = (2 + self.viewport().height() // self.gridSize().height()) * columns
        self._priority = [r for r in reversed(self._visible[start:start + count]) if r in self._pending]

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_pending"):
            self._prioritize()

    def choice(self, row):
        return Choice(self.item(row).checkState() == Qt.CheckState.Checked, row in self.pinned,
                      self.reviews.get(row, Review()))

    def choices(self):
        return tuple(self.choice(row) for row in range(self.count()))

    def set_review(self, row, review):
        if review:
            self.reviews[row] = review
        else:
            self.reviews.pop(row, None)
        self.marked.emit()
        self.viewport().update()

    def toggle_pin(self, row=None):
        row = self.currentRow() if row is None else row
        if row >= 0 and row not in self.unreadable:
            self.pinned.symmetric_difference_update({row})
            self.marked.emit()
            self.viewport().update()

    def toggle_check(self, row):
        item = self.item(row)
        if item:
            item.setCheckState(Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked
                               else Qt.CheckState.Checked)

    def filter_rows(self, value):
        self._filter = value
        shown = {"pinned": self.pinned, "notes": self.reviews, "conflicts": self.conflicts,
                 "unreadable": self.unreadable}.get(value)
        visible = []
        for row in range(self.count()):
            item = self.item(row)
            if value in ("included", "excluded"):
                show = (item.checkState() == Qt.CheckState.Checked) == (value == "included")
            else:
                show = shown is None or row in shown
            if show:
                visible.append(row)
            if item.isHidden() == show:
                item.setHidden(not show)
        self._visible = visible
        if self.currentRow() not in visible:
            self.setCurrentRow(visible[0] if visible else -1)
        self._prioritize()
        self.viewport().update()

    def mousePressEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if (item and event.button() == Qt.MouseButton.LeftButton
                and PhotoTile.check_rect(self.visualItemRect(item)).contains(event.position().toPoint())):
            self._checking = item
            event.accept()
        else:
            self._checking = None
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._checking is not None:
            pressed, self._checking = self._checking, None
            item = self.itemAt(event.position().toPoint())
            if item is pressed and PhotoTile.check_rect(self.visualItemRect(item)).contains(event.position().toPoint()):
                self.toggle_check(self.row(item))
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if item and PhotoTile.check_rect(self.visualItemRect(item)).contains(event.position().toPoint()):
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        if event.modifiers() == Qt.KeyboardModifier.NoModifier and self.currentItem():
            if event.key() in (Qt.Key.Key_I, Qt.Key.Key_Space):
                self.toggle_check(self.currentRow())
                return
            if event.key() == Qt.Key.Key_P:
                self.toggle_pin()
                return
            if event.key() == Qt.Key.Key_R:
                self.review_requested.emit(self.currentRow())
                return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        item = self.itemAt(event.pos()) or self.currentItem()
        if not item:
            return
        row = self.row(item)
        menu = QMenu(self)
        menu.addAction("Exclude" if self.choice(row).included else "Include", lambda: self.toggle_check(row))
        menu.addAction("Unpin" if row in self.pinned else "Pin for comparison", lambda: self.toggle_pin(row)
                       ).setEnabled(row not in self.unreadable)
        menu.addAction("Review notes…", lambda: self.review_requested.emit(row))
        menu.exec(event.globalPos())
        menu.deleteLater()

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if urls and all(url.isLocalFile() for url in urls):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if urls and all(url.isLocalFile() for url in urls):
            event.acceptProposedAction()
            self.dropped.emit(tuple(url.toLocalFile() for url in urls))

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._visible:
            painter = QPainter(self.viewport())
            painter.setPen(self.palette().color(QPalette.ColorRole.Text))
            text = ("No photos match this filter" if self.count() else
                    "Drop a folder or photos here\n\nDouble-click or press Enter to preview a photo")
            painter.drawText(self.viewport().rect().adjusted(10, 10, -10, -10),
                             Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, text)
            painter.end()

    def publish_histogram(self):
        selected = self.selectedItems()
        bins = selected[0].data(self._histogram_role) if selected else None
        self.histogram_changed.emit(bins or ())

    def set_index(self, index, restored=None):
        with QSignalBlocker(self):
            self._checking = None
            self.clear()
            self._index = index
            self._pending.clear()
            self._priority.clear()
            self.pinned.clear()
            self.reviews.clear()
            self.unreadable.clear()
            self.conflicts.clear()
            if index is not None:
                conflicts = {path for group in index.name_conflicts for path in group}
                for row, image in enumerate(index.images):
                    choice = restored.choices[row] if restored else Choice()
                    if choice.pinned:
                        self.pinned.add(row)
                    if choice.review:
                        self.reviews[row] = choice.review
                    if image.header is not None:
                        self._pending[row] = None
                    else:
                        self.unreadable.add(row)
                    item = QListWidgetItem(self._warning if image.issue else self._placeholder, image.path.name, self)
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
                    item.setData(Qt.ItemDataRole.UserRole, image.image_id)
                    item.setCheckState(Qt.CheckState.Checked if choice.included else Qt.CheckState.Unchecked)
                    details = image.issue or f"{image.header.width} × {image.header.height}"
                    if image.path in conflicts:
                        self.conflicts.add(row)
                        item.setBackground(QColor("#ffd6df"))
                        item.setForeground(QColor("#451324"))
                        details += f"\nDuplicate source name: {image.path.stem}"
                    item.setToolTip(f"{image.path}\n{details}" + ("" if image.issue else "\nDouble-click to preview"))
            if self.count():
                self.setCurrentRow(restored.current if restored else 0)
            self.filter_rows("all")
            self.doItemsLayout()
            if restored:
                self.verticalScrollBar().setValue(restored.scroll)
        self.publish_histogram()
        if not self._closing:
            self._timer.start()

    def _thumbnail_icon(self, display):
        return QIcon(pixmap(display))

    def _load_next(self):
        if self._future is not None:
            index, row, future = self._future
            if not future.done():
                self._timer.start()
                return
            self._future = None
            item = self.item(row) if index is self._index else None
            try:
                display = future.result()
            except RetouchingError as exc:
                if item is not None:
                    with QSignalBlocker(self):
                        item.setIcon(self._warning)
                        item.setToolTip(f"{item.toolTip()}\n{exc}")
            else:
                if item is not None:
                    with QSignalBlocker(self):
                        item.setIcon(self._thumbnail_icon(display))
                        item.setData(self._histogram_role, display.histogram)
                    if item.isSelected():
                        self.publish_histogram()
        if self._pending:
            row = self._priority.pop() if self._priority else next(iter(self._pending))
            self._pending.pop(row)
            image = self._index.images[row]
            self._future = (self._index, row, self._executor.submit(self.preview_service.thumbnail, image))
            self._timer.start()

    def shutdown(self):
        if not self._closing:
            self._closing = True
            self._timer.stop()
            with QSignalBlocker(self):
                for row in range(self.count()):
                    self.item(row).setIcon(self._placeholder)
            self._executor.shutdown(wait=False, cancel_futures=True)
        if self._future is not None and not self._future[2].done():
            return False
        self._future = None
        return True
