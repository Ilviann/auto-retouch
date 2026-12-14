"""Qt stage cards and shared controls for the stage comparison dialog."""

from PySide6.QtCore import QRect, QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QMenu, QPushButton, QSizePolicy, QSlider, QSpinBox, QStyle, QStyleOptionButton, QStylePainter,
    QToolButton, QVBoxLayout, QWidget,
)

from ...config import SCALING_METHODS
from ...pipeline.definition import BLEND, BLEND_MODE, BooleanParameter, ChoiceParameter, IntegerParameter, MaskTargetParameter, Parameter, ScalingParameter
from ...pipeline.image_state import EXPOSED_SKIN, FACE_REGIONS, FACIAL_FEATURES, PERSON_FOREGROUND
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


class ScalingControl(ChoiceControl):
    """Keep portable filter names independent of their display labels."""

    def __init__(self, *, inherit=False, **kwargs):
        super().__init__(**kwargs)
        if inherit:
            self.addItem("Use app setting", "inherit")
        for method in SCALING_METHODS:
            self.addItem({"bilinear": "Bilinear", "nearest": "Nearest neighbor"}[method], method)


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
        self.slider.setRange(0, 100)
        self.slider.setTracking(False)
        self.slider.setMinimumWidth(54)
        self.entry = QDoubleSpinBox(objectName=f"parameter-{name}", decimals=6, singleStep=.01)
        self.entry.setRange(parameter.minimum, parameter.maximum)
        self.entry.setKeyboardTracking(False)
        self.entry.setAccessibleName(f"Exact {parameter.label.lower()}")
        self.entry.setMinimumWidth(max(self.entry.sizeHint().width(), self.fontMetrics().horizontalAdvance("0.000000") + 30))
        self.reset = QToolButton(text="Reset", accessibleName=f"Reset {parameter.label.lower()}")
        self.reset.setToolTip(f"Reset to {parameter.default:g}")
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
        hint = ("Blending mixes this result with the input. Zero keeps the input." if parameter == BLEND
                else "Strength changes the operation before blending.")
        self.slider.setToolTip(hint)
        self.entry.setToolTip(hint)

    def _amount(self, step):
        p = self._parameter
        return p.minimum + (p.maximum - p.minimum) * step / 100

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
            self.slider.setValue(round(100 * (value - p.minimum) / (p.maximum - p.minimum)))
            self.entry.setValue(value)
        if changed:
            self.valueChanged.emit(value)


def parameter_control(parameter):
    if parameter == BLEND or isinstance(parameter, Parameter) and parameter.name == "strength":
        return AmountControl(parameter)
    if isinstance(parameter, BooleanParameter):
        return BooleanControl(parameter.label, objectName=f"parameter-{parameter.name}")
    if isinstance(parameter, IntegerParameter):
        control = QSpinBox(objectName=f"parameter-{parameter.name}")
        control.setRange(parameter.minimum, parameter.maximum)
        return control
    if isinstance(parameter, ScalingParameter):
        return ScalingControl(inherit=True, objectName=f"parameter-{parameter.name}")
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


def add_parameter_row(form, parameter, control):
    if isinstance(control, BooleanControl):
        form.addRow(control)
    elif isinstance(control, AmountControl):
        label = QLabel(parameter.label)
        label.setBuddy(control)
        row = QHBoxLayout()
        row.addWidget(label)
        row.addWidget(control, 1)
        form.addRow(row)
    else:
        form.addRow(parameter.label, control)


def populate_parameter_form(form, descriptor, controls, *, preview=False):
    levels = None
    for parameter in descriptor.editable_parameters:
        if descriptor.operation == "core.levels" and parameter.name in (*INPUT, *OUTPUT):
            if levels is None:
                levels = LevelsEditor(controls, preview=preview)
                form.addRow(levels)
        else:
            add_parameter_row(form, parameter, controls[parameter.name])
    return levels


def tag_row(label, entries, hint):
    row = QHBoxLayout()
    row.setSpacing(5)
    caption = QLabel(label)
    caption.setToolTip(hint)
    caption.setFixedWidth(caption.fontMetrics().horizontalAdvance("Out") + 4)
    row.addWidget(caption)
    aliases = {FACE_REGIONS.key: "areas:face", PERSON_FOREGROUND.key: "areas:people",
               EXPOSED_SKIN.key: "areas:skin", FACIAL_FEATURES.key: "areas:facial features"}
    for key, version, optional in entries:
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
    return row


def update_choice_dependents(descriptor, controls):
    for parameter in descriptor.parameters:
        if isinstance(parameter, Parameter) and parameter.active_choice:
            name, value = parameter.active_choice
            controls[parameter.name].setEnabled(controls[name].value() == value)


class StageToggle(QCheckBox):
    """Keep long operation names readable beside the always-available actions."""

    def _text_rect(self):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        return self.style().subElementRect(QStyle.SubElement.SE_CheckBoxContents, option, self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = max(50, self._text_rect().width())
        bounds = self.fontMetrics().boundingRect(QRect(0, 0, width, 1000), Qt.TextFlag.TextWordWrap, self.text())
        height = max(self.sizeHint().height(), bounds.height() + 3)
        if self.minimumHeight() != height:
            self.setFixedHeight(height)

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ""
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_CheckBox, option)
        painter.setPen(self.palette().windowText().color())
        painter.drawText(self._text_rect(), Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignVCenter, self.text())
        painter.end()


class StageCard(QFrame):
    def __init__(self, stage_id, descriptor, *, on_enable, on_parameter, on_recheck, on_move, on_remove, on_preview,
                 on_duplicate=None, on_reset=None, on_models=None):
        super().__init__(objectName=f"stage-{stage_id}")
        self.descriptor = descriptor
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setProperty("stageCard", True)
        self.setStyleSheet("""
            QFrame[stageCard="true"] {
                background: palette(base); border: 1px solid palette(mid); border-radius: 6px;
            }
            QFrame#stageParameters {
                background: palette(alternate-base); border: 0; border-radius: 4px;
            }
        """)
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Minimum)
        self.setAccessibleName(f"{descriptor.title}, version {descriptor.version}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 6, 9, 6)
        layout.setSpacing(3)

        header = QHBoxLayout()
        header.setSpacing(2)
        self.number = QLabel(objectName="stageNumber")
        self.number.setStyleSheet("color: palette(highlight); font-weight: 600;")
        header.addWidget(self.number)
        self.toggle = StageToggle(descriptor.title, objectName="stageEnabled")
        self.toggle.setAccessibleName(f"Enable {descriptor.title}")
        font = self.toggle.font()
        font.setBold(True)
        self.toggle.setFont(font)
        self.toggle.setStyleSheet("QCheckBox:disabled { color: palette(text); }")
        self.toggle.setToolTip(f"Enable or disable {descriptor.title}\n{descriptor.description}")
        self.toggle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.toggle.toggled.connect(lambda checked: on_enable(stage_id, checked))
        header.addWidget(self.toggle, 1)
        version = QLabel(f"v{descriptor.version}", objectName="stageVersion")
        version.setToolTip(f"Implementation version {descriptor.version}\nStage ID {stage_id}")
        icon = QStyle.StandardPixmap
        self.move_up = self._action("Move up", "moveStageUp", icon.SP_ArrowUp)
        self.move_up.setArrowType(Qt.ArrowType.UpArrow)
        self.move_up.clicked.connect(lambda: on_move(stage_id, -1))
        header.addWidget(self.move_up)
        self.move_down = self._action("Move down", "moveStageDown", icon.SP_ArrowDown)
        self.move_down.setArrowType(Qt.ArrowType.DownArrow)
        self.move_down.clicked.connect(lambda: on_move(stage_id, 1))
        header.addWidget(self.move_down)
        remove = self._action("Remove", "removeStage", icon.SP_TrashIcon)
        remove.clicked.connect(lambda: on_remove(stage_id))
        header.addWidget(remove)
        self.expand = QToolButton(checkable=True, accessibleName=f"Expand {descriptor.title}")
        self.expand.setArrowType(Qt.ArrowType.RightArrow)
        header.addWidget(self.expand)
        layout.addLayout(header)
        self.status_label = QLabel(objectName="stageStatus", wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.summary = QLabel(objectName="stageSummary", textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        summary = QHBoxLayout()
        summary.addWidget(self.summary, 1)
        summary.addWidget(version)
        layout.addLayout(summary)
        self.notice = QLabel(objectName="stageNotice", textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.notice.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.notice.hide()
        layout.addWidget(self.notice)
        body = QWidget()
        layout.addWidget(body)
        body.hide()
        self.expand.toggled.connect(body.setVisible)
        self.expand.toggled.connect(lambda opened: self.expand.setArrowType(
            Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow))
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        self.settings = QToolButton(objectName="stageMenu")
        self.settings.setText("Settings")
        self.settings.setAccessibleName("Stage settings menu")
        self.settings.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(self.settings)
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
            duplicate = QPushButton("Duplicate", objectName="duplicateStage")
            duplicate.clicked.connect(lambda: on_duplicate(stage_id))
            actions.addWidget(duplicate)
        if on_reset and descriptor.editable_parameters:
            reset = QPushButton("Reset", objectName="resetStage", toolTip="Restore default parameters for this stage")
            reset.clicked.connect(lambda: on_reset(stage_id))
            actions.addWidget(reset)
        actions.addStretch()
        actions.addWidget(self.settings)
        layout.addLayout(actions)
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
        inputs.extend((spec.key, spec.version, True) for spec in descriptor.optional)
        outputs = [("pixels", None, False)] if descriptor.changes_pixels else []
        outputs.extend((spec.key, spec.version, False) for spec in descriptor.provides)
        layout.addLayout(tag_row("In", inputs, "Data used by this stage. Dashed tags are optional."))
        effects = ["Source metadata is preserved."]
        if descriptor.changes_geometry:
            effects.append("A geometry change drops upstream context.")
        else:
            effects.append("Later stages can reuse each output until another stage writes the same key.")
        layout.addLayout(tag_row("Out", outputs, " ".join(effects)))

        self.parameters = {}
        self.levels = None
        self.displayed_values = {}
        if descriptor.editable_parameters:
            settings = QFrame(objectName="stageParameters")
            settings.setFrameShape(QFrame.Shape.StyledPanel)
            form = QFormLayout(settings)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            form.setContentsMargins(9, 6, 9, 6)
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

        self.preview = QPushButton("Preview", objectName="previewStage")
        self.preview.setToolTip("Run this operation on the original selected photo.")
        self.preview.clicked.connect(lambda: on_preview(stage_id, False))
        self.preview_pipeline = QPushButton("Preview in pipeline", objectName="previewStagePipeline")
        self.preview_pipeline.setToolTip("Compare this operation's input and output after earlier enabled stages.")
        self.preview_pipeline.clicked.connect(lambda: on_preview(stage_id, True))
        self._preview_ready = False
        self.set_preview_available(False)
        previews = QHBoxLayout()
        previews.addStretch()
        previews.addWidget(self.preview)
        previews.addWidget(self.preview_pipeline)
        layout.addLayout(previews)

    def _action(self, label, name, icon):
        button = QToolButton(objectName=name)
        button.setIcon(self.style().standardIcon(icon))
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
        self.number.setText(f"{number:02d}{'*' if modified else ''}")
        self.number.setToolTip("Changed since the last saved pipeline" if modified else f"Stage {number}")
        values = dict(status.stage.parameters)
        parts = [] if status.stage.enabled else ["Off"]
        for p in self.descriptor.parameters:
            if isinstance(p, (ChoiceParameter, Parameter, IntegerParameter)):
                value = values[p.name]
                parts.append(str(value) if isinstance(p, ChoiceParameter)
                             else f"{p.label.split(' (')[0]} {value:g}")
                break
        if self.descriptor.changes_pixels:
            parts.append(f"{values['blend_mode'].title()} {values['blend']:.0%}")
        if self.descriptor.optional or self.descriptor.requires or not parts:
            target = guide.target
            if target.startswith("Exposed skin · #") or target.startswith("Detected faces · #"):
                name, source, *extra = target.split(" · ")
                target = " · ".join([f"{name} {source.split()[0]}", *extra])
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
        self.notice.setText(note)
        self.notice.setVisible(bool(note))
        self.preview_pipeline.setToolTip(guide.fix or guide.target)
        self.preview.setToolTip("This operation needs an earlier analysis. Choose Preview in pipeline."
                                if self.descriptor.active_required_inputs(status.stage) else
                                "Run this operation on the original selected photo.")

    def show_status(self, status, *, can_move_up, can_move_down):
        active_inputs = self.descriptor.active_optional_inputs(status.stage)
        mask = self.descriptor.selected_mask(status.stage)
        for parameter in self.descriptor.parameters:
            if isinstance(parameter, MaskTargetParameter):
                self.findChild(QLabel, f"tag-In-{parameter.mask.key}").setVisible(mask == parameter.mask)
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
        text = {"ready": "", "skipped": "Off — settings retained", "blocked": "Error: required analysis context is missing",
                "unavailable": "Error: model or backend unavailable — stage is off"}[status.state]
        details = [text, *(f"{i.code} · {i.path}" if i.path and i.code == "MODEL_MISSING"
                           else f"{i.code}: {i.message}" for i in status.issues), *status.dependency_errors]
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
