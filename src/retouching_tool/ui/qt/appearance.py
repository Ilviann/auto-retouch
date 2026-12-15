"""Neutral application surfaces with one accent. Preserve the system high-contrast palette."""

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QComboBox

from ...errors import RetouchingError


STYLE = """
    QPushButton, QToolButton {
        background: palette(button); color: palette(button-text);
        border: 1px solid palette(mid); border-radius: 5px;
        padding: 4px 9px;
    }
    QToolButton { padding: 2px 4px; border-radius: 4px; }
    QToolButton[popupMode="InstantPopup"] { padding-right: 17px; }
    QToolButton::menu-indicator { subcontrol-origin: padding; subcontrol-position: center right; right: 3px; }
    QPushButton:disabled, QToolButton:disabled { color: palette(placeholder-text); background: palette(window); }
    QToolButton[autoRaise="true"] { background: transparent; border-color: transparent; padding: 0; }
    QPushButton:hover, QToolButton:hover { border-color: palette(highlight); background: palette(alternate-base); }
    QPushButton:checked, QPushButton:pressed, QToolButton:checked, QToolButton:pressed {
        background: palette(alternate-base); border-color: palette(highlight);
    }
    QLineEdit {
        background: palette(base); color: palette(text); border: 1px solid palette(mid);
        border-radius: 4px; padding: 4px 6px; placeholder-text-color: palette(placeholder-text);
    }
    QLineEdit:read-only { background: palette(alternate-base); }
    QLineEdit:disabled { color: palette(placeholder-text); }
    QPushButton:focus, QLineEdit:focus, QToolButton:focus {
        border: 1px solid palette(highlight);
    }
    QComboBox QAbstractItemView { background: palette(base); color: palette(text); }
    QGroupBox { border: 1px solid palette(mid); border-radius: 5px; margin-top: 0.6em; padding-top: 0.5em; }
    QGroupBox::title {
        subcontrol-origin: margin; left: 8px; padding: 0 4px; color: palette(window-text); background: palette(window);
    }
    QListWidget#batchImages, QTableWidget#jobImages {
        border: 1px solid palette(mid); border-radius: 5px;
    }
    QScrollArea#pipelineScroll, QScrollArea#pipelineScroll > QWidget > QWidget {
        border: none; background: palette(window);
    }
    QLabel#stageNumber { color: palette(highlight); font-weight: 600; }
    QPushButton#startBatch, QPushButton#applyDraft, QPushButton#runPreviewPipeline {
        border: 1px solid palette(highlight); background: palette(highlight); color: palette(highlighted-text);
        font-weight: 600; padding: 6px 15px;
    }
    QPushButton#startBatch:disabled, QPushButton#applyDraft:disabled, QPushButton#runPreviewPipeline:disabled {
        background: palette(mid); border-color: palette(mid); color: palette(window-text);
    }
    QPushButton#startBatch:focus, QPushButton#applyDraft:focus, QPushButton#runPreviewPipeline:focus {
        border: 1px solid palette(text);
    }
    QPushButton#toggleExportSettings { text-align: left; padding-left: 12px; }
    QFrame#modelRow { border: 1px solid palette(mid); border-radius: 6px; background: palette(base); }
    QSplitter::handle { background: palette(window); }
"""


class Appearance(QObject):
    def __init__(self, window, application):
        super().__init__(window)
        self.window, self.application = window, application
        self.selector = QComboBox(objectName="appearance", accessibleName="Color theme", toolTip="Color theme")
        self.selector.addItems(("System", "Light", "Dark"))
        try:
            choice = application.state.read().get("appearance")
            if choice in ("Light", "Dark"):
                self.selector.setCurrentText(choice)
        except (OSError, RetouchingError) as exc:
            self._warn(exc)
        self.selector.currentTextChanged.connect(self._select)
        self.app = QApplication.instance()
        if not self.app.property("platformStyle"):
            self.app.setProperty("platformStyle", self.app.style().name())
        self.hints = self.app.styleHints()
        self.accessibility = self.hints.accessibility()
        self.hints.colorSchemeChanged.connect(self._apply_palette)
        self.accessibility.contrastPreferenceChanged.connect(self.apply)
        self.apply()

    def _warn(self, exc):
        self.application.window_state_warning = f"Could not restore or save the color theme. {exc}"
        self.application.diagnostics.emit("APPEARANCE_SETTINGS_FAILED", self.application.window_state_warning,
            component="desktop", level="WARNING", exc_info=True, state_path=self.application.state.path)

    def _select(self, value):
        self.apply()
        try:
            self.application.state.update(appearance=value)
        except (OSError, RetouchingError) as exc:
            self._warn(exc)

    def apply(self):
        contrast = self.accessibility.contrastPreference() == Qt.ContrastPreference.HighContrast
        self.selector.setDisabled(contrast)
        self.app.setProperty("contrastMode", contrast)
        # Windows 11 paints native controls from the Qt color scheme even with
        # a custom palette. Relinquish the override for System and high contrast.
        selected = self.selector.currentText()
        previous = self.hints.colorScheme()
        if contrast or selected == "System":
            self.hints.unsetColorScheme()
        else:
            self.hints.setColorScheme(Qt.ColorScheme[selected])
        # A change already triggers _apply_palette via colorSchemeChanged.
        if self.hints.colorScheme() == previous:
            self._apply_palette()

    def _apply_palette(self):
        contrast = self.app.property("contrastMode")
        selected = self.selector.currentText()
        dark = selected == "Dark" or selected == "System" and self.hints.colorScheme() == Qt.ColorScheme.Dark
        # Older Windows styles paint light controls even with a dark scheme.
        style = self.app.property("platformStyle")
        if dark and not contrast and style in ("windowsvista", "windows"):
            style = "fusion"
        if self.app.style().name() != style:
            self.app.setStyle(style)
        if contrast:
            self.app.setPalette(QPalette())
            self.window.setStyleSheet("")
            return
        palette = QPalette()
        role = QPalette.ColorRole
        colors = {
            role.Window: ("#f2f4f7", "#202328"), role.WindowText: ("#202833", "#e7ebf0"),
            role.Base: ("#ffffff", "#2a2e34"), role.AlternateBase: ("#e9eef4", "#343a43"),
            role.Text: ("#202833", "#e7ebf0"), role.Button: ("#ffffff", "#30363e"),
            role.ButtonText: ("#202833", "#e7ebf0"), role.Mid: ("#cdd4dd", "#49515d"),
            role.Light: ("#ffffff", "#515966"), role.Dark: ("#c3cad4", "#87919d"),
            role.Midlight: ("#edf0f5", "#3b414a"), role.Shadow: ("#a7afbd", "#15191e"),
            role.Highlight: ("#1764b6", "#88bfff"), role.HighlightedText: ("#ffffff", "#0f253e"),
            role.Link: ("#125da5", "#9dcbff"), role.PlaceholderText: ("#606c7a", "#a5aebb"),
            role.ToolTipBase: ("#ffffff", "#2a2e34"), role.ToolTipText: ("#202833", "#e7ebf0"),
        }
        for key, shades in colors.items():
            palette.setColor(key, QColor(shades[dark]))
        palette.setColor(role.Accent, palette.color(role.Highlight))
        for key in (role.Text, role.ButtonText, role.WindowText):
            palette.setColor(QPalette.ColorGroup.Disabled, key, palette.color(role.PlaceholderText))
        self.app.setPalette(palette)
        warning = "#ffb489" if dark else "#983f13"
        self.window.setStyleSheet(STYLE + """
            QLabel#stageNotice, QLabel#batchBlocker, QLabel#stageStatus, QLabel#diagnosticsWarning,
            QLabel#pipelineCommandError { color: """ + warning + "; }")
