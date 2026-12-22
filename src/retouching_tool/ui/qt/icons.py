"""Original vector artwork for the desktop. Tint at paint time for system contrast changes."""

from functools import lru_cache

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QIcon, QIconEngine, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QWidget


# One 24-unit view box, including the stroke, for legible 16–20 px toolbar glyphs.
_PATHS = {
    "models": "M12 2 3 7l9 5 9-5-9-5ZM3 12l9 5 9-5M3 17l9 5 9-5",
    "pulse": "M2 12h5l3-9 4 18 3-9h5",
    "settings": "M9 5V2h6v3l2 1 2.5-1.3 2.6 4.6-2.6 1.5v2.4l2.6 1.5-2.6 4.6L17 18l-2 1v3H9v-3l-2-1"
                "-2.5 1.3-2.6-4.6 2.6-1.5v-2.4L1.9 9.3l2.6-4.6L7 6l2-1ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z",
    "about": "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM12 17v-6h-1M12 7v.5",
    "folder": "M2 6a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2ZM2 10h20",
    "new": "M14 2H5v20h14V7ZM14 2v5h5M9 14h6m-3-3v6",
    "save": "M4 3h13l4 4v14H3V3ZM8 3v6h8V3M7 21v-8h10v8",
    "undo": "M9 4 3 10l6 6M3 10h11a6 6 0 0 1 0 12h-2",
    "redo": "M15 4l6 6-6 6m6-6H10a6 6 0 0 0 0 12h2",
    "refresh": "M21 5v6h-6M3 19v-6h6M4 8a9 9 0 0 1 17 3M3 13a9 9 0 0 0 17 3",
    "add": "M12 3v18M3 12h18",
    "favorite": "M12 2.5 15 9l7 .8-5.2 4.9 1.4 7-6.2-3.5-6.2 3.5 1.4-7L2 9.8 9 9Z",
    "collapseAll": "M6 9l6-6 6 6M6 21l6-6 6 6",
    "jump": "M9 5h12M9 12h12M9 19h12M3 5h1M3 12h1M3 19h1",
    "up": "M5 11l7-7 7 7M12 4v16",
    "down": "M5 13l7 7 7-7M12 20V4",
    "remove": "M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
    "expand": "M5 9l7 7 7-7",
    "collapse": "M5 15l7-7 7 7",
    "next": "M9 5l7 7-7 7",
    "previous": "M15 5l-7 7 7 7",
    "pin": "M11 3l10 10M12 4l-6 7-3 1 9 9 1-3 7-6M7.5 16.5 2 22",
    "note": "M5 3h14a2 2 0 0 1 2 2v10l-6 6H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM15 21v-6h6M8 8h8M8 12h4",
    "play": "M6 3l14 9-14 9Z",
    "pause": "M8 4v16m8-16v16",
    "stop": "M5 5h14v14H5Z",
    "ready": "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM7.5 12l3 3 6-6",
    "split": "M2 4h20v16H2ZM12 4v16",
    "overlay": "M3 3h13v13H3ZM16 8h5v13H8v-5",
    "zoomIn": "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0ZM15 15l7 7M7 10h6m-3-3v6",
    "zoomOut": "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0ZM15 15l7 7M7 10h6",
    "photos": "M5 3h16v16H5ZM5 16l5-6 4 4 3-3 4 4M2 7v15h15M16 7h.2",
}


@lru_cache(maxsize=128)
def _renderer(name, color):
    if name == "aperture":
        shapes = "".join(
            f'<path transform="rotate({turn} 12 12)" fill="{color}" d="M1.5 8.1A11.2 11.2 0 0 1 9.2 1.15L13.2 8.1Z"/>'
            for turn in range(0, 360, 60))
    else:
        shapes = (f'<path d="{_PATHS[name]}" stroke="{color}" stroke-width="1.8" fill="none" '
                  'stroke-linecap="round" stroke-linejoin="round"/>')
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{shapes}</svg>'
    return QSvgRenderer(svg.encode())


class _Glyph(QIconEngine):
    def __init__(self, name, role, checked_role):
        super().__init__()
        self.name, self.role, self.checked_role = name, role, checked_role

    def clone(self):
        return _Glyph(self.name, self.role, self.checked_role)

    def paint(self, painter, rect, mode, state):
        palette = QApplication.palette()
        group = QPalette.ColorGroup.Disabled if mode == QIcon.Mode.Disabled else QPalette.ColorGroup.Active
        contrast = QApplication.instance().property("contrastMode")
        role = self.role
        if contrast:
            # Native buttons use their own face color in high contrast, even for primary actions.
            if role == QPalette.ColorRole.HighlightedText:
                role = QPalette.ColorRole.ButtonText
            elif role in (QPalette.ColorRole.Highlight, QPalette.ColorRole.PlaceholderText):
                role = QPalette.ColorRole.WindowText
        elif mode == QIcon.Mode.Disabled:
            role = QPalette.ColorRole.ButtonText
        elif state == QIcon.State.On:
            role = self.checked_role
        color = palette.color(group, role).name()
        if self.name == "ready" and not contrast:
            color = "#8cda9e"
        _renderer(self.name, color).render(painter, QRectF(rect))

    def pixmap(self, size, mode, state):
        pixmap = QPixmap(size)
        pixmap.fill(Qt.GlobalColor.transparent)
        with QPainter(pixmap) as painter:
            self.paint(painter, pixmap.rect(), mode, state)
        return pixmap


def icon(name, role=QPalette.ColorRole.ButtonText, *, checked_role=QPalette.ColorRole.Highlight):
    return QIcon(_Glyph(name, role, checked_role))


class IconLabel(QWidget):
    """Paint at the current display scale and palette, including after monitor changes."""

    def __init__(self, glyph, size):
        super().__init__()
        self.setFixedSize(size, size)
        self.icon = icon(glyph, QPalette.ColorRole.Highlight)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            self.icon.paint(painter, self.rect())
