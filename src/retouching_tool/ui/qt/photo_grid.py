"""In-memory thumbnails for the current scan, with one background decode at a time."""

from concurrent.futures import ThreadPoolExecutor
from math import ceil

from PySide6.QtCore import QPointF, QRect, QRectF, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QColorSpace, QIcon, QImage, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QListView, QListWidget, QListWidgetItem, QMenu, QStyle,
                               QStyledItemDelegate, QStyleOptionButton)

from ...application.curation import Choice, Review
from ...application.preview import THUMBNAIL_SIZE
from ...errors import RetouchingError
from .icons import icon


SRGB = QColorSpace(QColorSpace.NamedColorSpace.SRgb)
THUMBNAIL_SIZES = (("Small", 80), ("Medium", 160), ("Large", THUMBNAIL_SIZE))


def display_image(display):
    image = QImage(display.rgb, display.width, display.height, display.width * 3, QImage.Format.Format_RGB888)
    image.setColorSpace(SRGB)
    return image


def pixmap(display):
    return QPixmap.fromImage(display_image(display).copy())


class PhotoTile(QStyledItemDelegate):
    def __init__(self, parent):
        super().__init__(parent)
        self.badge_icons = {key: icon(key, QPalette.ColorRole.Text) for key in ("pin", "note")}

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
        contrast = QApplication.instance().property("contrastMode")
        painter.fillRect(rect, palette.base())
        area = rect.adjusted(3, 3, -3, -option.fontMetrics.height() - 9)
        photo = index.data(Qt.ItemDataRole.DecorationRole)
        if photo:
            photo.paint(painter, area, Qt.AlignmentFlag.AlignCenter)
        if selected:
            painter.setPen(QPen(accent, 3))
            painter.drawRect(area.adjusted(-2, -2, 1, 1))
        if option.state & QStyle.StateFlag.State_HasFocus:
            painter.setPen(QPen(palette.text().color(), 1, Qt.PenStyle.DotLine))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))

        check_area = self.check_rect(option.rect)
        checked = index.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked.value
        if contrast:
            check = QStyleOptionButton()
            check.palette = palette
            check.state = QStyle.StateFlag.State_Enabled | (QStyle.StateFlag.State_On if checked
                                                           else QStyle.StateFlag.State_Off)
            painter.fillRect(check_area, palette.base())
            check.rect = check_area.adjusted(3, 3, -3, -3)
            grid.style().drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorCheckBox, check, painter, grid)
        else:
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.translate(check_area.topLeft())
            painter.setPen(QColor(0, 0, 0, 85) if checked else QColor("#e6e8ed"))
            painter.setBrush(accent if checked else QColor(22, 23, 24, 180))
            painter.drawRoundedRect(QRectF(2.5, 2.5, 17, 17), 3, 3)
            if checked:
                pen = QPen(palette.highlightedText().color(), 2)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                painter.drawLine(QPointF(6.5, 11), QPointF(10, 14.5))
                painter.drawLine(QPointF(10, 14.5), QPointF(16, 8))
            painter.restore()

        row = index.row()
        badges = []
        if row in grid.conflicts:
            badges.append("Conflict")
        elif row in grid.unreadable:
            badges.append("Error")
        if row in grid.pinned:
            badges.append("pin")
        if row in grid.reviews:
            badges.append("note")
        if badges:
            self._paint_badges(painter, option, area, check_area, badges, contrast)
        painter.setPen(accent if selected and not contrast else palette.text().color())
        caption = option.fontMetrics.elidedText(index.data(), Qt.TextElideMode.ElideMiddle, area.width())
        painter.drawText(QRect(area.left(), area.bottom() + 2, area.width(), rect.bottom() - area.bottom() - 2),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, caption)
        painter.restore()

    def _paint_badges(self, painter, option, area, check_area, badges, contrast):
        space = area.adjusted(0, 3, -3, -3)
        space.setLeft(check_area.right() + 2)
        y = space.top()
        for badge in badges:
            if badge in ("pin", "note"):
                box = QRect(space.right() - 21, y, 22, 22)
                painter.fillRect(box, option.palette.base() if contrast else QColor(18, 19, 20, 180))
                self.badge_icons[badge].paint(painter, box.adjusted(2, 2, -2, -2))
                y += 24
            else:
                width = option.fontMetrics.horizontalAdvance(badge) + 10
                height = option.fontMetrics.height() + 3
                scale = min(1, space.width() / width, (space.height() - 48) / height)
                painter.save()
                painter.translate(space.right() + 1, y)
                painter.scale(scale, scale)
                box = QRect(-width, 0, width, height)
                painter.fillRect(box, option.palette.highlight() if contrast else QColor("#942b35"))
                painter.setPen(option.palette.highlightedText().color() if contrast else Qt.GlobalColor.white)
                painter.drawText(box, Qt.AlignmentFlag.AlignCenter, badge)
                painter.restore()
                y += ceil(height * scale) + 2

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
        self._aspect = 1.
        self.set_thumbnail_size(1)
        self.setMinimumHeight(140)
        self.setAccessibleName("Source photos. Double-click or press Enter to preview. Check photos to include them in the batch.")
        self._empty_icon = icon("photos", QPalette.ColorRole.PlaceholderText)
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
        self.setIconSize(QSize(edge, edge))
        self._size_cells()
        if self.currentItem() and not self.currentItem().isHidden():
            self.scrollToItem(self.currentItem())
        self._prioritize()

    def _size_cells(self):
        # Portrait-only folders can fit more columns without cropping or reducing the longest side.
        edge = self.iconSize().width()
        width = max(80, ceil(self._aspect * edge))
        self.setGridSize(QSize(width + 10, edge + self.fontMetrics().height() + 16))
        self.doItemsLayout()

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
        if self._visible:
            return
        with QPainter(self.viewport()) as painter:
            rect = self.viewport().rect().adjusted(10, 8, -10, -8)
            flags = Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap
            painter.setPen(self.palette().text().color())
            if self.count():
                painter.drawText(rect, flags, "No photos match this filter")
                return
            size = 38
            top = rect.center().y() - (size + 2 * self.fontMetrics().height() + 24) // 2
            self._empty_icon.paint(painter, QRect(rect.center().x() - size // 2, top, size, size))
            painter.save()
            font = self.font()
            font.setBold(True)
            painter.setFont(font)
            rect.setTop(top + size + 12)
            rect.setHeight(self.fontMetrics().height() + 2)
            painter.drawText(rect, flags, "Drop a folder or photos here")
            painter.restore()
            rect.moveTop(rect.bottom() + 7)
            rect.setBottom(self.viewport().height() - 3)
            painter.setPen(self.palette().placeholderText().color())
            painter.drawText(rect, Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
                             "Double-click a photo or press Enter to preview it.")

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
            headers = (img.header for img in index.images if img.header) if index is not None else ()
            self._aspect = min(1., max((h.width / h.height for h in headers), default=1.))
            self._size_cells()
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
                        # A rotated EXIF frame can be wider than its stored header indicates.
                        if self._aspect < 1 and display.width > ceil(self._aspect * display.height):
                            self._aspect = 1.
                            self._size_cells()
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
