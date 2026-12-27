"""Auto ReTouch desktop colors. Windows high contrast takes precedence over the studio palette."""

from pathlib import Path

from PySide6.QtCore import QDir, QObject, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication


def _studio_palette():
    palette = QPalette()
    role = QPalette.ColorRole
    colors = {
        role.Window: "#202124", role.WindowText: "#f0f1f3",
        role.Base: "#191a1c", role.AlternateBase: "#282a2d", role.Text: "#f0f1f3",
        role.Button: "#303236", role.ButtonText: "#eaebed", role.Mid: "#494c51",
        role.Light: "#595c62", role.Dark: "#151619", role.Midlight: "#3d4045", role.Shadow: "#101113",
        role.Highlight: "#78b2ff", role.HighlightedText: "#101c2a", role.Accent: "#78b2ff",
        role.Link: "#8ebfff", role.PlaceholderText: "#a7abb2", role.BrightText: "#ffffff",
        role.ToolTipBase: "#303236", role.ToolTipText: "#f0f1f3",
    }
    for key, color in colors.items():
        palette.setColor(key, QColor(color))
    for key in (role.Text, role.ButtonText, role.WindowText):
        palette.setColor(QPalette.ColorGroup.Disabled, key, QColor("#90949c"))
    palette.setColor(QPalette.ColorGroup.Disabled, role.Highlight, QColor("#50565f"))
    return palette


STYLE = """
    QToolTip { padding: 4px; border: 1px solid palette(mid); }
    QFrame#appBar, QFrame#batchFooter, QFrame#previewFooter, QFrame#previewTools {
        background: #1b1c1e;
    }
    QFrame#appBar, QFrame#folders, QFrame#previewTools { border-bottom: 1px solid #393b3e; }
    QFrame#batchFooter, QFrame#previewFooter { border-top: 1px solid #404247; }
    QFrame#pipeline, QFrame#inspector, QFrame#operationDetails { background: #222326; }
    QFrame#operationDetails { border-top: 1px solid #424448; }
    QFrame#inspector { border-left: 1px solid #3c3e42; }
    QFrame#pipelineHead { border-bottom: 1px solid #424448; }
    QSplitter::handle { background: #323438; }
    QSplitter::handle:hover { background: palette(highlight); }
    QLabel#sectionTitle, QLabel#jobHeading { font-weight: 600; }
    QLabel#nonCommercial {
        color: #ffda92; background: #43331f; border: 1px solid #936d38;
        border-radius: 5px; padding: 1px 6px; font-weight: 600;
    }
    QFrame#appBar QPushButton { icon-size: 19px; }
    QLabel#stageNumber, QLabel#stageSummary, QLabel#stageVersion, QLabel#batchSourceSummary,
    QLabel#previewTarget, QLabel#draftScope, QLabel#previewStatistics, QLabel#photoInfo,
    QLabel#hint, QLabel#currentZoom, QLabel#operationLabel, QLabel#jobTiming { color: #b7bbc3; }
    QLabel#stageNotice, QLabel#stageSpeedNote, QLabel#batchBlocker, QLabel#stageStatus, QLabel#diagnosticsWarning,
    QLabel#stagePreviewFeedback, QLabel#jobWorkerWarning, QLabel#photoWarning,
    QLabel#pipelineCommandError { color: #ffc287; }
    QLabel#stageNotice[severity="error"], QLabel#batchBlocker { color: #ff999b; }
    QLabel#pictureCaption { color: #ebedf0; background: #191a1c; padding: 3px 8px; }
    QLabel#inspectorHeading { border-top: 1px solid #474a4e; margin-top: 6px; padding-top: 12px; }
    QProgressBar#liveProgress { border: none; border-radius: 3px; background: #414449; }
    QLabel#previewStatus, QLabel#batchReadiness { font-weight: 600; }
    QProgressBar#liveProgress::chunk { background: palette(highlight); border-radius: 3px; }
    QFrame[stageCard="true"] { background: #222326; border-bottom: 1px solid #404246; }
    QFrame[stageCard="true"][expanded="true"] { background: #292b2e; border-left: 3px solid palette(highlight); }
    QFrame#modelRow { border: 1px solid #404246; border-radius: 5px; background: #26282b; }
    QGroupBox { font-weight: 600; border: 1px solid #414348; border-radius: 5px;
                margin-top: 0.8em; padding: 0.7em 3px 3px; }
    QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 5px; }
    QScrollArea { background: transparent; border: none; }
    QScrollArea > QWidget > QWidget { background: palette(window); }
    QScrollArea#pipelineScroll > QWidget > QWidget, QScrollArea#stageSettingsScroll > QWidget > QWidget,
    QScrollArea#taskScroll > QWidget > QWidget, QScrollArea#operationInfo > QWidget > QWidget {
        background: #222326;
    }
    QAbstractItemView, QPlainTextEdit, QMenu {
        background: palette(base); color: palette(text); selection-color: palette(highlighted-text);
        selection-background-color: palette(highlight); border: 1px solid #45474d; border-radius: 4px;
    }
    QPlainTextEdit { padding: 5px; }
    QTableWidget { gridline-color: #36383c; alternate-background-color: #202225; }
    QTableWidget::item { padding: 1px 5px; }
    OperationChoice { background: #26282b; border: 1px solid #474a4e; border-radius: 6px; padding: 0; }
    OperationChoice:hover, OperationChoice:focus { background: #2c333d; border-color: palette(highlight); }
    QPushButton[operationRow="true"]:checked { background: #2c333d; border-color: palette(highlight);
        border-left-width: 3px; }
    QPushButton[taskButton="true"]:checked { background: #28394e; border-color: #557fb2; }
    OperationChoice:pressed { background: #28394e; }
    QHeaderView::section { border: none; border-right: 1px solid #474a50; padding: 5px 7px;
                           background: #2b2d31; color: #d3d7de; font-weight: 600; }
    QListWidget#batchImages { border: none; background: palette(base); }
    QMenu { padding: 4px; }
    QMenu::item { padding: 6px 21px; border-radius: 3px; }
    QMenu::item:selected { background: #354961; color: palette(text); }
    QMenu::item:disabled { color: palette(placeholder-text); }
    QMenu::separator { height: 1px; background: palette(mid); margin: 4px; }

    QPushButton, QToolButton, QLineEdit, QComboBox, QAbstractSpinBox {
        background: palette(button); color: palette(button-text);
        border: 1px solid #54575d; border-radius: 4px; padding: 5px 9px;
    }
    QLineEdit, QComboBox, QAbstractSpinBox { padding: 5px 6px; selection-color: palette(highlighted-text);
                                          selection-background-color: #78b2ff; }
    QLineEdit { placeholder-text-color: palette(placeholder-text); }
    QLineEdit:read-only { background: #292b2f; }
    QAbstractSpinBox { padding: 3px 4px; }
    QAbstractSpinBox::up-button, QAbstractSpinBox::down-button { width: 16px; border: none; }
    QAbstractSpinBox::up-arrow { image: url(retouch:up.svg); width: 12px; height: 12px; }
    QAbstractSpinBox::down-arrow { image: url(retouch:down.svg); width: 12px; height: 12px; }
    QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover { background: #52565b; }
    PercentEntry::up-button, PercentEntry::down-button { width: 0; height: 0; }
    PercentEntry::up-arrow, PercentEntry::down-arrow { width: 0; height: 0; image: none; }
    QComboBox { padding-right: 22px; }
    QComboBox::drop-down { border: none; width: 20px; }
    QComboBox::down-arrow { image: url(retouch:down.svg); width: 16px; height: 16px; }
    QComboBox QAbstractItemView { background: #292b2e; padding: 3px; }
    QComboBox QAbstractItemView::item { min-height: 1.65em; }
    QPushButton[flat="true"], QToolButton[autoRaise="true"] {
        background: transparent; border-color: transparent; padding: 4px 6px;
    }
    QPushButton[glyphOnly="true"], QToolButton { padding: 4px; }
    QToolButton[autoRaise="true"] { padding: 3px; }
    QPushButton[hasMenu="true"], QToolButton[popupMode="InstantPopup"] { padding-right: 18px; }
    QPushButton::menu-indicator, QToolButton::menu-indicator {
        subcontrol-origin: padding; subcontrol-position: center right; right: 3px;
    }
    QPushButton:hover, QToolButton:hover, QPushButton[flat="true"]:hover, QToolButton[autoRaise="true"]:hover {
        background: #3b3e43; border-color: #656970;
    }
    QLineEdit:hover, QComboBox:hover, QAbstractSpinBox:hover { border-color: #797e86; }
    QPushButton:checked, QToolButton:checked, QPushButton[flat="true"]:checked, QToolButton[autoRaise="true"]:checked,
    QPushButton[preferredPreview="true"]:enabled {
        color: #9ac6ff; background: #28394e; border-color: #557fb2;
    }
    QPushButton:pressed, QToolButton:pressed { background: #22252a; }
    QPushButton:disabled, QToolButton:disabled, QLineEdit:disabled, QAbstractSpinBox:disabled, QComboBox:disabled {
        background: #27292c; color: #9599a1; border-color: #393c41;
    }
    QPushButton[flat="true"]:disabled, QToolButton[autoRaise="true"]:disabled {
        background: transparent; border-color: transparent;
    }
    QPushButton[segment] { padding: 5px 8px; border-radius: 0; border-right-width: 0; }
    QPushButton[segment="first"] { border-top-left-radius: 4px; border-bottom-left-radius: 4px; }
    QPushButton[segment="last"] { border-top-right-radius: 4px; border-bottom-right-radius: 4px; border-right-width: 1px; }
    QPushButton[segment]:checked:enabled, QPushButton[primary="true"]:enabled {
        background: palette(highlight); border-color: palette(highlight); color: palette(highlighted-text);
    }
    QPushButton[primary="true"] { font-weight: 600; padding: 7px 15px; }
    QPushButton[primary="true"]:hover:enabled { background: #99c5ff; }
    QPushButton[primary="true"]:pressed:enabled { background: #619ce7; }
    QPushButton#cancelJob:enabled { color: #ffa6a6; }
    QPushButton#toggleExportSettings { text-align: left; }
    QPushButton:focus, QLineEdit:focus, QAbstractSpinBox:focus, QComboBox:focus, QToolButton:focus,
    QPlainTextEdit:focus, QPushButton[flat="true"]:focus, QToolButton[autoRaise="true"]:focus {
        border-color: #9bcaff;
    }
    QPushButton[primary="true"]:enabled:focus, QPushButton[segment]:checked:enabled:focus {
        border: 1px solid white;
    }
    QCheckBox, QRadioButton { spacing: 7px; }
    QCheckBox::indicator, QRadioButton::indicator {
        width: 14px; height: 14px; border: 1px solid #93979e; border-radius: 3px; background: #232528;
    }
    QCheckBox::indicator:checked { background: palette(highlight); border-color: palette(highlight);
                                    image: url(retouch:check.svg); }
    QRadioButton::indicator { border-radius: 8px; }
    QRadioButton::indicator:checked {
        border: 4px solid palette(highlight); width: 8px; height: 8px; background: #19212a;
    }
    QCheckBox::indicator:disabled, QRadioButton::indicator:disabled { border-color: #676a70; background: #51555a; }
    QCheckBox::indicator:focus, QRadioButton::indicator:focus,
    QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: #ffffff; }
    QSlider:horizontal { min-height: 20px; }
    QSlider::groove:horizontal { height: 5px; border-radius: 2px; background: #64676d; }
    QSlider::sub-page:horizontal { background: #74acfb; border-radius: 2px; }
    QSlider::handle:horizontal { width: 12px; margin: -4px 0; border-radius: 6px; background: #f5f6f7; }
    QSlider::handle:horizontal:hover, QSlider::handle:horizontal:focus {
        background: #ffffff; border: 2px solid #83b7ff; width: 10px; margin: -5px 0; border-radius: 7px;
    }
    QSlider::handle:horizontal:disabled, QSlider::sub-page:horizontal:disabled { background: #9298a0; }
    QScrollBar:vertical { width: 12px; margin: 0; background: transparent; }
    QScrollBar:horizontal { height: 12px; margin: 0; background: transparent; }
    QScrollBar::handle { background: #696d75; border-radius: 3px; margin: 3px; min-height: 28px; min-width: 28px; }
    QScrollBar::handle:hover { background: #969ba3; }
    QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
    QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
"""


class Appearance(QObject):
    def __init__(self, window):
        super().__init__(window)
        QDir.setSearchPaths("retouch", [str(Path(__file__).with_name("symbols"))])
        self.window = window
        self.app = QApplication.instance()
        if not self.app.property("platformStyle"):
            self.app.setProperty("platformStyle", self.app.style().name())
        font = self.app.font()
        if 0 < font.pointSizeF() < 10.5:
            font.setPointSizeF(10.5)
            self.app.setFont(font)
        self.hints = self.app.styleHints()
        self.hints.colorSchemeChanged.connect(self._apply_palette)
        self.accessibility = self.hints.accessibility()
        self.accessibility.contrastPreferenceChanged.connect(self.apply)
        self.apply()

    def apply(self):
        contrast = self.accessibility.contrastPreference() == Qt.ContrastPreference.HighContrast
        self.app.setProperty("contrastMode", contrast)
        # Keep the native window frame and dialogs in sync. Fusion gives the
        # widget controls the same dark surfaces on both Windows 10 and 11.
        if contrast:
            self.hints.unsetColorScheme()
        else:
            self.hints.setColorScheme(Qt.ColorScheme.Dark)
        style = self.app.property("platformStyle") if contrast else "fusion"
        if self.app.style().name() != style:
            self.app.setStyle(style)
        self._apply_palette()

    def _apply_palette(self):
        contrast = self.app.property("contrastMode")
        self.app.setPalette(QPalette() if contrast else _studio_palette())
        self.window.setStyleSheet("" if contrast else STYLE)
