"""Qt stage cards and shared controls for the stage comparison dialog."""

from PySide6.QtCore import QRect, QRectF, QSignalBlocker, Qt, QUrl, QVariantAnimation, Signal
from PySide6.QtGui import QDesktopServices, QDoubleValidator, QPainter
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QMenu, QPushButton, QSizePolicy, QSlider, QSpinBox, QStyle, QStyleOptionButton,
    QToolButton, QVBoxLayout, QWidget,
)

from ...config import SCALING_METHODS, ScalingSettings
from ...pipeline.definition import (
    BLEND, BLEND_MODE, BooleanParameter, ChoiceParameter, ContextChoiceParameter, IntegerParameter, MaskTargetParameter,
    Parameter, RangeParameter, ScalingParameter,
)
from ...pipeline.image_state import DEFOCUS_BLUR, EXPOSED_SKIN, FACE_REGIONS, FACIAL_FEATURES, MOTION_BLUR, PERSON_FOREGROUND
from .controls import license_badge
from .icons import icon
from .levels_editor import INPUT, OUTPUT, LevelsEditor


class BooleanControl(QCheckBox):
    def value(self):
        return self.isChecked()

    def setValue(self, value):
        self.setChecked(value)

    @property
    def valueChanged(self):
        return self.toggled


class ChoiceControl(QComboBox):
    def value(self):
        return self.currentData()

    def setValue(self, method):
        self.setCurrentIndex(self.findData(method))


_FILTERS = {
    "bilinear": ("Bilinear", "Smooth transitions. Fine edges may soften."),
    "nearest": ("Nearest neighbor", "Keeps individual samples. Edges can look jagged."),
    "area": ("Area averaging", "Reduces moiré in fabric. Fine texture may soften."),
    "bicubic": ("Bicubic", "Keeps edges crisp. Halos may appear around hair."),
    "bicubic_smoother": ("Bicubic smoother", "Smooths gradual tone changes. Edges may blur."),
    "mitchell": ("Mitchell–Netravali", "Limits halos. Softens some fine detail."),
    "catmull_rom": ("Catmull–Rom", "Keeps fine lines distinct. Can accentuate noise."),
    "lanczos2": ("Lanczos 2", "Fewer halos than Lanczos 3. Slightly softer texture."),
    "lanczos3": ("Lanczos 3", "Retains fine texture. Ripples can appear near sharp edges."),
    "gaussian": ("Gaussian", "Suppresses noise and moiré. Blurs fine detail."),
}


class ScalingControl(ChoiceControl):
    """Keep the current trade-off visible and describe other filters in the list."""

    def __init__(self, direction, *, inherit=False, **kwargs):
        super().__init__(**kwargs)
        self.direction = direction
        self.hint = QLabel(objectName="hint", wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._preview_hint = ""
        if inherit:
            self.addItem("Use app setting", "inherit")
            self.set_defaults(ScalingSettings())
        for method in SCALING_METHODS[direction]:
            label, hint = _FILTERS[method]
            self.addItem(label, method)
            self._describe(self.count() - 1, hint)
        self.currentIndexChanged.connect(self._refresh)
        self._refresh()

    def _describe(self, index, hint):
        self.setItemData(index, hint, Qt.ItemDataRole.ToolTipRole)
        self.setItemData(index, hint, Qt.ItemDataRole.AccessibleDescriptionRole)

    def set_defaults(self, scaling, *, preview_hint=""):
        self._preview_hint = preview_hint
        name, hint = _FILTERS[getattr(scaling, self.direction)]
        self._describe(0, f"{name} · {hint}")
        self._refresh()

    def setValue(self, method):
        super().setValue(method)
        self._refresh()  # Card refresh and Revert draft block signals.

    def _refresh(self):
        hint = self.currentData(Qt.ItemDataRole.ToolTipRole) or ""
        self.hint.setText(hint)
        self.setAccessibleDescription(hint)
        self.setToolTip("\n".join(filter(None, (hint, self._preview_hint))))

    def add_to(self, form, title):
        form.addRow(title, self)
        form.addRow(self.hint)


class PercentEntry(QDoubleSpinBox):
    """Edit a 0–1 fraction as a percentage. Keep the engine's fractional unit in value()."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.setSuffix("%")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def textFromValue(self, value):
        locale = self.locale()
        return locale.toString(value * 100, "f", 4).rstrip(locale.zeroDigit()).removesuffix(locale.decimalPoint())

    def valueFromText(self, text):
        value, _ = self.locale().toDouble(text.removesuffix("%").strip())
        return round(value / 100, self.decimals())

    def validate(self, text, pos):
        value = text.removesuffix("%").strip()
        validator = QDoubleValidator(0, 100, 4)
        validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        validator.setLocale(self.locale())
        state, _, _ = validator.validate(value, min(pos, len(value)))
        return state, text, pos


class RangeEntry(QDoubleSpinBox):
    def textFromValue(self, value):
        locale = self.locale()
        return locale.toString(value, "f", self.decimals()).rstrip(locale.zeroDigit()).removesuffix(locale.decimalPoint())


class AmountControl(QWidget):
    """One exact draft value per committed gesture. Never round a loaded value during display."""

    valueChanged = Signal(float)

    def __init__(self, parameter):
        name = parameter.name
        super().__init__(objectName=f"amount-{name}")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.slider = QSlider(Qt.Orientation.Horizontal, objectName=f"{name}Slider")
        self.slider.setAccessibleName(parameter.label)
        span = parameter.maximum - parameter.minimum
        steps = int(span) if span >= 100 else 100
        self.slider.setRange(0, steps)
        self.slider.setTracking(False)
        self.slider.setMinimumWidth(54)
        entry = PercentEntry if (parameter.minimum, parameter.maximum) == (0, 1) else RangeEntry
        self.entry = entry(objectName=f"parameter-{name}", decimals=6, singleStep=1 if span >= 100 else .01)
        self.entry.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.entry.setRange(parameter.minimum, parameter.maximum)
        self.entry.setKeyboardTracking(False)
        self.entry.setAccessibleName(f"Exact {parameter.label.lower()}")
        entry_width = self.fontMetrics().horizontalAdvance("99.9999%") + 16
        self.entry.setMinimumWidth(entry_width)
        if entry is RangeEntry:
            self.entry.setMaximumWidth(entry_width)
        self.reset = QToolButton(icon=icon("refresh"), autoRaise=True, accessibleName=f"Reset {parameter.label.lower()}")
        self.reset.setToolTip(f"Reset to {parameter.default:.0%}" if entry is PercentEntry else
                              f"Reset to {parameter.default:g}")
        self.setFocusProxy(self.entry)
        row.addWidget(self.slider, 1)
        row.addWidget(self.entry)
        row.addWidget(self.reset)
        self._parameter = parameter
        self._value = parameter.default
        self.slider.sliderMoved.connect(self._display)
        self.slider.valueChanged.connect(lambda step: self.setValue(self._amount(step)))
        self.entry.valueChanged.connect(self.setValue)
        self.reset.clicked.connect(lambda: self.setValue(parameter.default))
        self.setValue(parameter.default)
        hint = parameter.label
        if parameter == BLEND:
            hint = "Blending mixes this result with the input. Zero keeps the input."
        elif name == "strength":
            hint = "Strength changes the operation before blending."
        self.slider.setToolTip(hint)
        self.entry.setToolTip(hint)

    def _amount(self, step):
        p = self._parameter
        return p.minimum + (p.maximum - p.minimum) * step / self.slider.maximum()

    def _display(self, step):
        with QSignalBlocker(self.entry):
            self.entry.setValue(self._amount(step))

    def value(self):
        return self._value

    def setValue(self, value):
        p = self._parameter
        changed = value != self._value
        self._value = value
        with QSignalBlocker(self.slider), QSignalBlocker(self.entry):
            self.slider.setValue(round(self.slider.maximum() * (value - p.minimum) / (p.maximum - p.minimum)))
            self.entry.setValue(value)
        if changed:
            self.valueChanged.emit(value)


def parameter_control(parameter):
    if (isinstance(parameter, RangeParameter) or parameter == BLEND
            or isinstance(parameter, Parameter) and parameter.name == "strength"):
        return AmountControl(parameter)
    if isinstance(parameter, BooleanParameter):
        label = "Protect facial features" if parameter.name == "protect_features" else parameter.label
        return BooleanControl(label, toolTip=parameter.help_text or parameter.label,
                              objectName=f"parameter-{parameter.name}")
    if isinstance(parameter, IntegerParameter):
        control = QSpinBox(objectName=f"parameter-{parameter.name}")
        control.setRange(parameter.minimum, parameter.maximum)
        return control
    if isinstance(parameter, ScalingParameter):
        return ScalingControl(parameter.name, inherit=True, objectName=f"parameter-{parameter.name}")
    if isinstance(parameter, ChoiceParameter):
        control = ChoiceControl(objectName=f"parameter-{parameter.name}")
        for value in parameter.choices:
            control.addItem(value.title() if parameter == BLEND_MODE else value, value)
        return control
    control = QDoubleSpinBox(objectName=f"parameter-{parameter.name}")
    control.setDecimals(4)
    control.setRange(parameter.minimum, parameter.maximum)
    control.setSingleStep(.1)
    return control


def add_parameter_row(form, parameter, control, amount_width=0):
    if isinstance(control, ScalingControl):
        control.add_to(form, parameter.label)
    elif isinstance(control, BooleanControl):
        form.addRow(control)
    elif isinstance(control, AmountControl):
        label = QLabel(parameter.label.removesuffix(" (0–1)"))
        label.setBuddy(control)
        label.setMinimumWidth(amount_width)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(label)
        row.addWidget(control, 1)
        form.addRow(row)
    else:
        form.addRow(parameter.label, control)


def populate_parameter_form(form, descriptor, controls, *, preview=False):
    levels = None
    parameters = descriptor.editable_parameters
    amount_width = max((controls[p.name].fontMetrics().horizontalAdvance(p.label.removesuffix(" (0–1)"))
                        for p in parameters if isinstance(controls[p.name], AmountControl)), default=0)
    if "strength" in controls:
        # Keep the two amount sliders together in the card and the preview inspector.
        order = ("strength", "blend", "blend_mode")
        parameters = sorted(parameters, key=lambda p: order.index(p.name) if p.name in order else len(order))
    for parameter in parameters:
        if descriptor.operation == "core.levels" and parameter.name in (*INPUT, *OUTPUT):
            if levels is None:
                levels = LevelsEditor(controls, preview=preview)
                form.addRow(levels)
        else:
            add_parameter_row(form, parameter, controls[parameter.name], amount_width)
    return levels


def tag_row(label, entries, hint, *, alternatives=()):
    rows = QVBoxLayout()
    rows.setSpacing(4)
    row = QHBoxLayout()
    rows.addLayout(row)
    row.setSpacing(5)
    caption = QLabel(label)
    caption.setToolTip(hint)
    caption.setFixedWidth(caption.fontMetrics().horizontalAdvance("Out") + 4)
    row.addWidget(caption)
    aliases = {FACE_REGIONS.key: "areas:face", PERSON_FOREGROUND.key: "areas:people",
               EXPOSED_SKIN.key: "areas:skin", FACIAL_FEATURES.key: "areas:facial features",
               MOTION_BLUR.key: "Motion estimate", DEFOCUS_BLUR.key: "Defocus radius"}
    columns = 0
    for key, version, optional in entries:
        # Mutually exclusive inputs share the same space on the card.
        if columns == 2 and key not in alternatives:
            row.addStretch()
            row = QHBoxLayout()
            rows.addLayout(row)
            row.addSpacing(caption.width() + 5)
            columns = 0
        if key not in alternatives:
            columns += 1
        name = aliases.get(key, key)
        tag = QLabel(f"{name} · optional" if optional else name, objectName=f"tag-{label}-{key}")
        tag.setTextFormat(Qt.TextFormat.PlainText)
        kind = "Optional input" if optional else "Required input" if label == "In" else "Output"
        tag.setToolTip(f"{kind} · {key}" + (f" v{version}" if version else ""))
        tag.setAccessibleName(f"{kind}, {name}")
        border = "dashed" if optional else "solid"
        fill = "transparent" if optional else "palette(alternate-base)"
        tag.setStyleSheet(f"border: 1px {border} palette(mid); border-radius: 5px; "
                          f"background: {fill}; padding: 1px 6px;")
        row.addWidget(tag, alignment=Qt.AlignmentFlag.AlignVCenter)
    if not entries:
        row.addWidget(QLabel("None"))
    row.addStretch()
    return rows


def update_choice_dependents(descriptor, controls):
    for parameter in descriptor.parameters:
        if isinstance(parameter, Parameter) and parameter.active_choice:
            name, value = parameter.active_choice
            controls[parameter.name].setEnabled(controls[name].value() == value)


class StageToggle(QCheckBox):
    """Native checkbox input and accessibility with a compact animated switch."""

    indent = 40

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.motion = QVariantAnimation(self, duration=115)
        self.motion.valueChanged.connect(lambda _: self.update())
        self.toggled.connect(self._slide)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _slide(self, checked):
        current = self.motion.currentValue() if self.motion.state() == QVariantAnimation.State.Running else None
        self.motion.stop()
        if self.isVisible() and not QApplication.instance().property("contrastMode") and self.style().styleHint(
                QStyle.StyleHint.SH_Widget_Animate, None, self):
            self.motion.setStartValue(current if current is not None else float(not checked))
            self.motion.setEndValue(float(checked))
            self.motion.start()

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def _text_rect(self):
        return self.rect().adjusted(self.indent, 0, -2, 0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = max(50, self._text_rect().width())
        bounds = self.fontMetrics().boundingRect(QRect(0, 0, width, 1000), Qt.TextFlag.TextWordWrap, self.text())
        height = max(24, bounds.height() + 4)
        if self.minimumHeight() != height:
            self.setFixedHeight(height)

    def paintEvent(self, event):
        palette = self.palette()
        with QPainter(self) as painter:
            if QApplication.instance().property("contrastMode"):
                option = QStyleOptionButton()
                self.initStyleOption(option)
                option.text = ""
                self.style().drawControl(QStyle.ControlElement.CE_CheckBox, option, painter, self)
            else:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                position = (self.motion.currentValue() if self.motion.state() == QVariantAnimation.State.Running
                            else float(self.isChecked()))
                y = self.height() / 2 - 8
                track = palette.highlight().color() if self.isChecked() else palette.light().color()
                if self.underMouse() and self.isEnabled():
                    track = track.lighter(115)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(track)
                painter.drawRoundedRect(QRectF(2, y, 30, 16), 8, 8)
                painter.setBrush(palette.brightText() if self.isEnabled() else palette.mid())
                painter.drawEllipse(QRectF(4 + 14 * position, y + 2, 12, 12))
            if self.hasFocus():
                painter.setPen(palette.highlight().color())
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 4, 4)
            painter.setPen(palette.windowText().color())
            painter.drawText(self._text_rect(), Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignVCenter, self.text())


class StageCard(QFrame):
    def __init__(self, stage_id, descriptor, *, on_enable, on_parameter, on_recheck, on_move, on_remove, on_preview,
                 on_duplicate=None, on_reset=None, on_models=None, on_insert=None, on_fix=None):
        super().__init__(objectName=f"stage-{stage_id}")
        self.descriptor = descriptor
        self.setProperty("stageCard", True)
        # Use the actual wrapped height at the current panel width. Treating
        # the narrow size hint as a minimum leaves blank space below long lists.
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Preferred)
        self.setAccessibleName(f"{descriptor.title}, version {descriptor.version}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 8, 9)
        layout.setSpacing(3)

        header = QHBoxLayout()
        header.setSpacing(2)
        self.number = QLabel(objectName="stageNumber")
        self.number.setFixedWidth(self.number.fontMetrics().horizontalAdvance("00*") + 2)
        header.addWidget(self.number)
        self.toggle = StageToggle(descriptor.title, objectName="stageEnabled")
        self.toggle.setAccessibleName(f"Enable {descriptor.title}")
        font = self.toggle.font()
        font.setBold(True)
        self.toggle.setFont(font)
        self.toggle.setToolTip(f"Enable or disable {descriptor.title}\n{descriptor.description}")
        self.toggle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.toggle.toggled.connect(lambda checked: on_enable(stage_id, checked))
        header.addWidget(self.toggle, 1)
        version = QLabel(f"v{descriptor.version}", objectName="stageVersion")
        version.setToolTip(f"Implementation version {descriptor.version}\nStage ID {stage_id}")
        self.move_up = self._action("Move up", "moveStageUp", "up")
        self.move_up.clicked.connect(lambda: on_move(stage_id, -1))
        header.addWidget(self.move_up)
        self.move_down = self._action("Move down", "moveStageDown", "down")
        self.move_down.clicked.connect(lambda: on_move(stage_id, 1))
        header.addWidget(self.move_down)
        remove = self._action("Remove", "removeStage", "remove")
        remove.clicked.connect(lambda: on_remove(stage_id))
        header.addWidget(remove)
        self.expand = QToolButton(checkable=True, autoRaise=True, icon=icon("expand"),
                                  accessibleName=f"Expand {descriptor.title}", toolTip="Show stage settings")
        header.addWidget(self.expand)
        layout.addLayout(header)
        self.status_label = QLabel(objectName="stageStatus", wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.summary = QLabel(objectName="stageSummary", textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        summary = QHBoxLayout()
        summary.addSpacing(self.number.width() + header.spacing() + self.toggle.indent)
        summary.addWidget(self.summary, 1)
        self.license_badge = license_badge("")
        self.license_badge.hide()
        summary.addWidget(self.license_badge)
        summary.addWidget(version)
        layout.addLayout(summary)
        if descriptor.speed_note:
            speed = QLabel(descriptor.speed_note, objectName="stageSpeedNote", wordWrap=True,
                           textFormat=Qt.TextFormat.PlainText)
            speed.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            layout.addWidget(speed)
        self.notice = QLabel(objectName="stageNotice", textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.notice.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.notice.hide()
        layout.addWidget(self.notice)
        self.fix = None
        if on_fix:
            self.fix = QPushButton(objectName="fixStageInput", flat=True)
            self.fix.clicked.connect(lambda: on_fix(stage_id))
            self.fix.hide()
            layout.addWidget(self.fix, alignment=Qt.AlignmentFlag.AlignLeft)
        body = QWidget()
        layout.addWidget(body)
        body.hide()
        self.expand.toggled.connect(body.setVisible)
        self.expand.toggled.connect(self._fold)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(4, 4, 6, 4)
        layout.setSpacing(7)
        self.settings = QToolButton(objectName="stageMenu")
        self.settings.setText("Settings")
        self.settings.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.settings.setAccessibleName("Stage settings menu")
        self.settings.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(self.settings)
        if on_insert:
            self.menu.addAction("Insert before…", lambda: on_insert(stage_id, True)).setObjectName("insertBefore")
            self.menu.addAction("Insert after…", lambda: on_insert(stage_id, False)).setObjectName("insertAfter")
            self.menu.addSeparator()
        self.model_page = None
        if descriptor.model_refs:
            self.link = self.menu.addAction("Open model page in browser", self._open_model_page)
            self.link.setObjectName("modelPage")
        check = self.menu.addAction("Check required model files" if descriptor.model_refs else "Check dependencies",
                                    lambda: on_recheck(stage_id))
        check.setObjectName("recheckStage")
        self.settings.setMenu(self.menu)
        actions = QHBoxLayout()
        if on_duplicate:
            duplicate = QPushButton("Duplicate", flat=True, objectName="duplicateStage")
            duplicate.clicked.connect(lambda: on_duplicate(stage_id))
            actions.addWidget(duplicate)
        if on_reset and descriptor.editable_parameters:
            reset = QPushButton("Reset", flat=True, objectName="resetStage", toolTip="Restore default parameters for this stage")
            reset.clicked.connect(lambda: on_reset(stage_id))
            actions.addWidget(reset)
        actions.addStretch()
        actions.addWidget(self.settings)
        layout.addWidget(self.status_label)
        self.asset_actions = QWidget()
        buttons = QHBoxLayout(self.asset_actions)
        buttons.setContentsMargins(0, 0, 0, 0)
        self.paths = ""
        copy = QPushButton("Copy paths", objectName="copyModelPaths")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.paths))
        buttons.addWidget(copy)
        self.copy_paths = copy
        if on_models:
            models = QPushButton("AI models…", objectName="manageStageModels")
            models.clicked.connect(on_models)
            buttons.addWidget(models)
        recheck = QPushButton("Recheck", objectName="checkStageFiles")
        recheck.clicked.connect(lambda: on_recheck(stage_id))
        buttons.addWidget(recheck)
        self.asset_actions.hide()
        layout.addWidget(self.asset_actions)

        inputs = [("pixels", None, False)]
        inputs.extend((spec.key, spec.version, False) for spec in descriptor.requires)
        inputs.extend((p.mask.key, p.mask.version, False) for p in descriptor.parameters
                      if isinstance(p, MaskTargetParameter))
        inputs.extend((spec.key, spec.version, False) for p in descriptor.parameters
                      if isinstance(p, ContextChoiceParameter) for _, spec in p.requirements)
        inputs.extend((spec.key, spec.version, True) for spec in descriptor.optional)
        outputs = [("pixels", None, False)] if descriptor.changes_pixels else []
        outputs.extend((spec.key, spec.version, False) for spec in descriptor.provides)
        effects = ["Source metadata is preserved."]
        if descriptor.changes_geometry:
            effects.append("A geometry change drops upstream context.")
        else:
            effects.append("Later stages can reuse each output until another stage writes the same key.")

        self.parameters = {}
        self.levels = None
        self.displayed_values = {}
        if descriptor.editable_parameters:
            settings = QFrame(objectName="stageParameters")
            form = QFormLayout(settings)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            form.setContentsMargins(0, 3, 0, 3)
            form.setVerticalSpacing(7)
            for parameter in descriptor.editable_parameters:
                name = parameter.name
                control = parameter_control(parameter)
                self.parameters[name] = control
                if isinstance(control, (BooleanControl, AmountControl)):
                    control.valueChanged.connect(lambda value, n=name: on_parameter(stage_id, n, value))
                elif isinstance(control, ChoiceControl):
                    control.activated.connect(lambda _, n=name, c=control: on_parameter(stage_id, n, c.value()))
                else:
                    control.editingFinished.connect(lambda n=name, c=control:
                        self._commit_parameter(stage_id, n, c, on_parameter))
            self.levels = populate_parameter_form(form, descriptor, self.parameters)
            layout.addWidget(settings)

        self.preview = QPushButton(icon("play"), "Preview", objectName="previewStage")
        self.preview.setToolTip("Run this operation on the original selected photo.")
        self.preview.clicked.connect(lambda: on_preview(stage_id, False))
        self.preview_pipeline = QPushButton(icon("models"), "Preview in pipeline", objectName="previewStagePipeline")
        self.preview_pipeline.setToolTip("Compare this operation's input and output after earlier enabled stages.")
        self.preview_pipeline.clicked.connect(lambda: on_preview(stage_id, True))
        self._preview_ready = False
        self.preview_hint = QLabel(objectName="hint", wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.preview_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.preview_hint.hide()
        layout.addWidget(self.preview_hint)
        self.set_preview_available(False)
        previews = QHBoxLayout()
        previews.addWidget(self.preview)
        previews.addWidget(self.preview_pipeline)
        layout.addLayout(previews)
        layout.addSpacing(3)
        alternatives = {spec.key for p in descriptor.parameters if isinstance(p, ContextChoiceParameter)
                        for _, spec in p.requirements[1:]}
        layout.addLayout(tag_row("In", inputs, "Data used by this stage. Dashed tags are optional.",
                                 alternatives=alternatives))
        layout.addLayout(tag_row("Out", outputs, " ".join(effects)))
        layout.addLayout(actions)

    def _fold(self, opened):
        verb = "Collapse" if opened else "Expand"
        self.expand.setIcon(icon("collapse" if opened else "expand"))
        self.expand.setAccessibleName(f"{verb} {self.descriptor.title}")
        self.expand.setToolTip(f"{verb} stage settings")
        self.setProperty("expanded", opened)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def _action(self, label, name, glyph):
        button = QToolButton(objectName=name)
        button.setIcon(icon(glyph))
        button.setAutoRaise(True)
        button.setAccessibleName(label)
        button.setToolTip(label)
        return button

    def _commit_parameter(self, stage_id, name, control, on_parameter):
        if control.value() != self.displayed_values[name]:
            on_parameter(stage_id, name, control.value())

    def set_preview_available(self, available):
        self.preview.setEnabled(available and self._preview_ready)
        self.preview_pipeline.setEnabled(available and self._preview_ready)

    def show_summary(self, status, number, modified, guide):
        self.number.setFixedWidth(self.number.fontMetrics().horizontalAdvance("000*" if number >= 100 else "00*") + 2)
        self.number.setText(f"{number:02d}{'*' if modified else ''}")
        self.number.setToolTip("Changed since the last saved pipeline" if modified else f"Stage {number}")
        values = dict(status.stage.parameters)
        parts = [] if status.stage.enabled else ["Off"]
        for p in self.descriptor.parameters:
            if isinstance(p, RangeParameter) and p.minimum < 0:
                edits = [f"{param.label.split(' (')[0]} {values[param.name]:+g}"
                         for param in self.descriptor.parameters
                         if isinstance(param, RangeParameter) and values[param.name] != param.default]
                parts.extend(edits[:2] or ["Neutral"])
                if len(edits) > 2:
                    parts.append(f"+{len(edits) - 2} more")
                break
            if isinstance(p, (ChoiceParameter, Parameter, IntegerParameter)):
                value = values[p.name]
                if isinstance(p, ChoiceParameter):
                    parts.append(str(value))
                elif p.name == "strength" and (p.minimum, p.maximum) == (0, 1):
                    parts.append(f"Strength {value:.0%}")
                else:
                    parts.append(f"{p.label.split(' (')[0]} {value:g}")
                break
        if self.descriptor.changes_pixels:
            parts.append(f"{values['blend_mode'].title()} {values['blend']:.0%}")
        if self.descriptor.optional or self.descriptor.active_required_inputs(status.stage) or not parts:
            target = guide.target
            if target.startswith("Exposed skin · #") or target.startswith("Detected faces · #"):
                name, source, *extra = target.split(" · ")
                target = " · ".join([f"{name}\u00a0{source.split()[0]}", *extra])
            parts.append(target if target != "Analysis" else "Analysis only")
        self.summary.setText(" · ".join(parts))
        self.summary.setToolTip(f"{self.descriptor.description}\n{guide.target}")
        if status.issues:
            note = ("Model files need attention · expand to resolve" if self.paths else
                    "Backend unavailable · expand for details")
        elif guide.needs:
            note = guide.fix
        else:
            note = guide.warning
        severity = "error" if status.state in ("unavailable", "blocked") else "warning"
        if self.notice.property("severity") != severity:
            self.notice.setProperty("severity", severity)
            self.notice.style().unpolish(self.notice)
            self.notice.style().polish(self.notice)
        self.notice.setText(note)
        self.notice.setVisible(bool(note))
        if self.fix:
            self.fix.setVisible(bool(not status.issues and (guide.suggestion or guide.producer)))
            self.fix.setText(f"Show stage #{guide.producer.position}" if guide.producer else "Find operation…")
            self.fix.setToolTip(guide.fix)
        requires = bool(self.descriptor.active_required_inputs(status.stage))
        emphasize = requires and not guide.needs and not status.issues
        self.preview_hint.setVisible(requires and not status.issues)
        self.preview_hint.setText("Standalone Preview has no analysis inputs. Use Preview in pipeline."
                                  if emphasize else "Resolve the missing inputs above to preview this stage.")
        if self.preview_pipeline.property("preferredPreview") != emphasize:
            self.preview_pipeline.setProperty("preferredPreview", emphasize)
            self.preview_pipeline.style().unpolish(self.preview_pipeline)
            self.preview_pipeline.style().polish(self.preview_pipeline)
        self.preview_pipeline.setToolTip(guide.fix or guide.target)
        self.preview.setToolTip("This operation needs an earlier analysis. Choose Preview in pipeline."
                                if requires else
                                "Run this operation on the original selected photo.")

    def show_status(self, status, *, can_move_up, can_move_down, scaling=ScalingSettings()):
        self.license_badge.setVisible(bool(status.license_warning))
        self.license_badge.setToolTip(status.license_warning)
        self.license_badge.setAccessibleDescription(status.license_warning)
        active_inputs = self.descriptor.active_optional_inputs(status.stage)
        mask = self.descriptor.selected_mask(status.stage)
        for parameter in self.descriptor.parameters:
            if isinstance(parameter, MaskTargetParameter):
                self.findChild(QLabel, f"tag-In-{parameter.mask.key}").setVisible(mask == parameter.mask)
            elif isinstance(parameter, ContextChoiceParameter):
                for choice, spec in parameter.requirements:
                    tag = self.findChild(QLabel, f"tag-In-{spec.key}")
                    tag.setVisible(status.stage.parameter(parameter.name) == choice)
            elif isinstance(parameter, BooleanParameter) and parameter.optional_context_key:
                self.parameters[parameter.name].setEnabled(mask is None)
        for spec in self.descriptor.optional:
            self.findChild(QLabel, f"tag-In-{spec.key}").setVisible(spec in active_inputs)
        with QSignalBlocker(self.toggle):
            self.toggle.setChecked(status.stage.enabled)
        self.toggle.setEnabled(not status.issues)
        self._preview_ready = not status.issues
        self.move_up.setEnabled(can_move_up)
        self.move_down.setEnabled(can_move_down)
        text = {"ready": "", "skipped": "Off — settings retained", "blocked": "Missing inputs",
                "unavailable": "Error: model or backend unavailable — stage is off"}[status.state]
        if status.missing_inputs:
            text += " · " + ", ".join(f"{spec.key} v{spec.version}" for spec in status.missing_inputs)
        self.status_label.setToolTip("\n".join(status.dependency_errors))
        details = [text, *(f"{i.code} · {i.path}" if i.path and i.code == "MODEL_MISSING"
                           else f"{i.code}: {i.message}" for i in status.issues)]
        self.status_label.setText("\n".join(filter(None, details)))
        self.status_label.setVisible(bool(self.status_label.text()))
        self.paths = "\n".join(dict.fromkeys(str(i.path) for i in status.issues if i.path))
        self.copy_paths.setEnabled(bool(self.paths))
        self.asset_actions.setVisible(bool(status.issues and self.descriptor.model_refs))
        if self.levels is not None:
            self.levels.set_limits(status.stage.parameter("input_black"), status.stage.parameter("input_white"))
        for name, value in status.stage.parameters:
            control = self.parameters[name]
            with QSignalBlocker(control):
                if isinstance(control, ScalingControl):
                    control.set_defaults(scaling)
                control.setValue(value)
            self.displayed_values[name] = control.value()
        update_choice_dependents(self.descriptor, self.parameters)
        if self.levels is not None:
            self.levels.refresh()
        self.model_page = status.model_page
        if self.descriptor.model_refs:
            self.link.setEnabled(bool(self.model_page))

    def _open_model_page(self):
        if self.model_page:
            QDesktopServices.openUrl(QUrl(self.model_page))
