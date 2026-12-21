"""Small groups of desktop controls shared between the workspace and previews."""

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QFont, QPalette
from PySide6.QtWidgets import (QBoxLayout, QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton,
                               QRadioButton, QSizePolicy, QVBoxLayout, QWidget)

from .icons import IconLabel, icon


def license_badge(warning):
    badge = QLabel("non-commercial", objectName="nonCommercial", textFormat=Qt.TextFormat.PlainText)
    badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    badge.setToolTip(warning)
    badge.setAccessibleDescription(warning)
    return badge


def title(text, *, point_increase=3):
    label = QLabel(text, objectName="sectionTitle", textFormat=Qt.TextFormat.PlainText)
    font = label.font()
    if font.pointSizeF() > 0:
        font.setPointSizeF(font.pointSizeF() + point_increase)
    else:
        font.setPixelSize(font.pixelSize() + point_increase)
    font.setWeight(QFont.Weight.DemiBold)
    label.setFont(font)
    return label


def dialog_heading(glyph, text, field=None):
    row = QHBoxLayout()
    row.setSpacing(9)
    row.setContentsMargins(0, 0, 0, 6)
    row.addWidget(IconLabel(glyph, 22))
    row.addWidget(title(text))
    if field is not None:
        row.addSpacing(8)
        row.addWidget(field, 1)
    else:
        row.addStretch()
    return row


def icon_button(glyph, label, name, action=None):
    button = QPushButton(icon(glyph), "", flat=True, autoDefault=False, objectName=name,
                         accessibleName=label, toolTip=label)
    button.setProperty("glyphOnly", True)
    if action:
        button.clicked.connect(action)
    return button


def primary(button, glyph=None):
    button.setProperty("primary", True)
    if glyph:
        button.setIcon(icon(glyph, QPalette.ColorRole.HighlightedText))


class Choices(QWidget):
    """One visible, mutually exclusive choice among two or three options."""

    currentIndexChanged = Signal(int)

    def __init__(self, labels, *, radio=False, glyphs=(), **kwargs):
        super().__init__(**kwargs)
        self._labels = tuple(labels)
        self.group = QButtonGroup(self)
        layout = QVBoxLayout(self) if radio else QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9 if radio else 0)
        for index, label in enumerate(self._labels):
            if radio:
                button = QRadioButton(label)
            else:
                button = QPushButton(label, checkable=True, autoDefault=False)
                if glyphs:
                    button.setIcon(icon(glyphs[index], checked_role=QPalette.ColorRole.HighlightedText))
                button.setProperty("segment", "first" if not index else
                                   "last" if index == len(self._labels) - 1 else "middle")
            layout.addWidget(button)
            self.group.addButton(button, index)
            button.installEventFilter(self)
        self.setCurrentIndex(0)
        self.group.idToggled.connect(self._select)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def eventFilter(self, button, event):
        # A focused selector owns plain arrows. Alt+Left/Right stay available for photos.
        if (event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            key = event.key()
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_Right, Qt.Key.Key_Down,
                       Qt.Key.Key_Return, Qt.Key.Key_Enter):
                event.accept()
                if event.type() == QEvent.Type.KeyPress:
                    step = (-1 if key in (Qt.Key.Key_Left, Qt.Key.Key_Up) else
                            1 if key in (Qt.Key.Key_Right, Qt.Key.Key_Down) else 0)
                    target = self.group.button(self.group.id(button) + step)
                    if target and target.isEnabled():
                        target.setFocus(Qt.FocusReason.TabFocusReason)
                        target.click()
                return True
        return False

    def _select(self, index, checked):
        if checked:
            self.currentIndexChanged.emit(index)

    def currentIndex(self):
        return self.group.checkedId()

    def currentText(self):
        return self._labels[self.currentIndex()]

    def count(self):
        return len(self._labels)

    def itemText(self, index):
        return self._labels[index]

    def setCurrentIndex(self, index):
        self.group.button(index).setChecked(True)

    def setCurrentText(self, text):
        self.setCurrentIndex(self._labels.index(text))


class ToolRow(QFrame):
    """Keep both groups of commands reachable when the available width shrinks."""

    def __init__(self, first, second, **kwargs):
        super().__init__(**kwargs)
        self.row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(8)
        self.row.addWidget(first, 1)
        self.row.addWidget(second)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        # A parent toolbar needs the single-line width even when this group is wrapped.
        size = super().sizeHint()
        widgets = [self.row.itemAt(i).widget() for i in range(self.row.count())]
        visible = [widget.sizeHint().width() for widget in widgets if not widget.isHidden()]
        left, _, right, _ = self.row.getContentsMargins()
        size.setWidth(sum(visible) + left + right + (self.row.spacing() if len(visible) > 1 else 0))
        return size

    def event(self, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            narrow = self.contentsRect().width() < self.sizeHint().width()
            direction = QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
            if direction != self.row.direction():
                self.row.setDirection(direction)
        return super().event(event)
