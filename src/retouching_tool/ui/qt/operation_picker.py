"""Task browser for inspecting and adding registered operations."""

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QBoxLayout, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from ...application.operation_browser import TASKS, operation_entries, search_operations
from ...errors import RetouchingError
from ...pipeline.definition import ContextChoiceParameter, MaskTargetParameter
from ...pipeline.image_state import DEFOCUS_BLUR, EXPOSED_SKIN, FACE_REGIONS, FACIAL_FEATURES, MOTION_BLUR, PERSON_FOREGROUND
from .controls import dialog_heading, icon_button, license_badge, primary
from .editor_task import editor_command


CONTEXT_NAMES = {
    DEFOCUS_BLUR.key: "Defocus radius",
    MOTION_BLUR.key: "Motion estimate",
    EXPOSED_SKIN.key: "Exposed skin mask",
    FACE_REGIONS.key: "Face regions",
    FACIAL_FEATURES.key: "Facial feature protection mask",
    PERSON_FOREGROUND.key: "Person foreground mask",
    "image.luminance": "Luminance histogram",
}
RUNTIME_NAMES = {"cpu": "CPU", "onnxruntime": "ONNX Runtime", "pytorch": "PyTorch"}
DEVICE_NAMES = {"directml": "DirectML", "cpu": "CPU", "cuda": "CUDA"}


def _context_name(spec):
    return CONTEXT_NAMES.get(spec.key, spec.key)


def _details(descriptor, model_ref):
    representation = descriptor.representation
    pixels = "Pixels (linear sRGB, float32)" if representation == "linear-srgb-float32" else f"Pixels ({representation})"
    inputs = [pixels, *map(_context_name, descriptor.requires)]
    outputs = ([pixels] if descriptor.changes_pixels else []) + list(map(_context_name, descriptor.provides))
    yield "Inputs", ", ".join(inputs)
    if descriptor.optional:
        yield "Optional inputs", ", ".join(map(_context_name, descriptor.optional))
    for parameter in descriptor.parameters:
        if isinstance(parameter, MaskTargetParameter):
            yield "Conditional input", f"{_context_name(parameter.mask)} (required with “{parameter.label}”)"
        elif isinstance(parameter, ContextChoiceParameter):
            for choice, spec in parameter.requirements:
                yield "Conditional input", f"{_context_name(spec)} (required with “{choice}”)"
    yield "Outputs", ", ".join(outputs) or "None"
    engine = descriptor.inference_runtime
    runtime = RUNTIME_NAMES.get(engine, engine)
    if model_ref is None:
        platform = "ONNX" if engine == "onnxruntime" else runtime
        yield "Processing", f"Conventional on {platform}"
    else:
        devices = ", ".join(DEVICE_NAMES.get(device, device) for device in descriptor.backends)
        yield "AI engine", f"{runtime}  ·  Supports {devices}"
        yield "Model", model_ref


def _label(text="", name="", *, bold=False):
    label = QLabel(text, objectName=name, textFormat=Qt.TextFormat.PlainText, wordWrap=True)
    label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    if bold:
        font = label.font()
        font.setBold(True)
        label.setFont(font)
    return label


class OperationChoice(QPushButton):
    """The compact row and its accessible description refer to one exact model/version."""

    activated = Signal()

    def __init__(self, entry, warning, *, distinguish=False):
        super().__init__(checkable=True, autoDefault=False)
        self.entry = entry
        self.warning = warning
        descriptor = entry.descriptor
        self.setProperty("operationRow", True)
        model = f" · {entry.model_ref}" if distinguish and entry.model_ref else ""
        self.setAccessibleName(f"{descriptor.title} · v{descriptor.version}{model}")
        self.setToolTip(warning or descriptor.operation)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        grid = QGridLayout(self)
        grid.setContentsMargins(12, 9, 12, 9)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        grid.setColumnStretch(0, 1)
        title = descriptor.title
        if distinguish:
            title += f" · v{descriptor.version}{model}"
        grid.addWidget(_label(title, bold=True), 0, 0)
        if warning:
            badge = license_badge(warning)
            badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            grid.addWidget(badge, 0, 1, Qt.AlignmentFlag.AlignTop)
        self.note = _label(name="stageNotice")
        self.note.setAlignment(Qt.AlignmentFlag.AlignRight)
        grid.addWidget(self.note, 1 if warning else 0, 1, Qt.AlignmentFlag.AlignTop)
        if entry.summary:
            grid.addWidget(_label(entry.summary, "operationLabel"), 2, 0, 1, 2)

    def update_status(self, issue, plan, readiness):
        desc = self.entry.descriptor
        notes = [] if desc.changes_pixels else ["Analysis only"]
        if issue:
            notes.append(issue.split(" · ")[0])
        if plan and plan.missing:
            if len(plan.missing) > 1:
                notes.append(f"Needs {len(plan.missing)} inputs")
            elif EXPOSED_SKIN in desc.requires:
                notes.append("Needs skin mask")
            elif FACE_REGIONS in desc.requires:
                notes.append("Needs faces")
            else:
                notes.append("Needs input")
        self.note.setText("\n".join(notes))
        self.note.setVisible(bool(notes))
        style = "stageNotice" if issue or (plan and plan.missing) else "operationLabel"
        if style != self.note.objectName():
            self.note.setObjectName(style)
            self.note.style().unpolish(self.note)
            self.note.style().polish(self.note)
        self.details = list(_details(desc, self.entry.model_ref))
        if desc.description:
            self.details.insert(0, ("Effect", desc.description))
        if plan:
            if plan.warning:
                self.details.insert(0, ("Note", plan.warning))
            if not plan.missing:
                self.details.insert(0, ("Target", plan.target))
        if readiness:
            self.details.insert(0, ("Availability", readiness))
        if self.warning:
            self.details.append(("Use", f"non-commercial. {self.warning}"))
        self.setAccessibleDescription("\n".join(f"{caption}: {value}" for caption, value in self.details))

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def sizeHint(self):
        return self.layout().sizeHint()

    def minimumSizeHint(self):
        return self.layout().minimumSize()


ALL = "All A–Z"
FAVORITES = "Favorites"
RECENT = "Recently added"


class OperationPicker(QDialog):
    chosen = Signal(str, int, object)
    added = Signal(str)
    locate = Signal(str)

    def __init__(self, descriptors, parent, *, editor=None, before=None, after=None,
                 readiness=None, license_warning=None, query=""):
        super().__init__(parent, windowTitle="Add operation")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.editor = editor
        self.before, self.after = before, after
        self.entries = operation_entries(descriptors)
        self.readiness = readiness
        self.group = ALL
        self.query = ""
        self.saved_view = None
        self.selected = None
        self.results = ()
        self.rows = {}
        self.statuses = {}
        self.layout_root = QVBoxLayout(self)
        self.layout_root.setContentsMargins(0, 0, 0, 0)
        self.layout_root.setSpacing(0)
        self.search = QLineEdit(placeholderText="Search all operations, e.g. glare or camera shake",
                                accessibleName="Search all operations", objectName="operationSearch")
        self.search.setClearButtonEnabled(True)
        self.search.setMaxLength(160)
        self.search.installEventFilter(self)
        self.search.setToolTip("Search by name, effect or model. Use ↑ and ↓ to inspect, Enter to add one, Esc to clear.")
        QShortcut(QKeySequence.StandardKey.Find, self, activated=self._focus_search)
        heading = dialog_heading("add", "Add operation", self.search)
        heading.setContentsMargins(14, 12, 14, 10)
        self.result_count = _label(name="operationLabel")
        self.result_count.setWordWrap(False)
        heading.addWidget(self.result_count)
        self.layout_root.addLayout(heading)
        self.position = _label(name="hint")
        self.position.setContentsMargins(14, 0, 14, 8)
        self.layout_root.addWidget(self.position)
        self.tasks = QComboBox(objectName="operationTasks", accessibleName="Browse by task")
        self.layout_root.addWidget(self.tasks)
        body = QHBoxLayout()
        body.setSpacing(0)
        self.layout_root.addLayout(body, 3)
        self._build_tasks(body)
        self.scroll = QScrollArea(widgetResizable=True, objectName="operationList")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        self.cards = QVBoxLayout(content)
        self.cards.setContentsMargins(10, 4, 10, 8)
        self.cards.setSpacing(6)
        for entry in self.entries:
            warning = license_warning(entry.model_ref) if license_warning else ""
            distinguish = sum(e.descriptor.title == entry.descriptor.title for e in self.entries) > 1
            card = OperationChoice(entry, warning, distinguish=distinguish)
            card.installEventFilter(self)
            card.clicked.connect(lambda _, item=entry: self._select(item))
            card.activated.connect(lambda item=entry: self._add(item))
            self.cards.addWidget(card)
            self.rows[entry.key] = card
        self.no_matches = _label("No matching operations.", "hint")
        self.no_matches.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cards.addWidget(self.no_matches)
        self.clear = QPushButton("Clear search", autoDefault=False)
        self.clear.clicked.connect(self.search.clear)
        self.cards.addWidget(self.clear, alignment=Qt.AlignmentFlag.AlignCenter)
        self.cards.addStretch()
        self.scroll.setWidget(content)
        self.scroll.setMinimumHeight(90)
        body.addWidget(self.scroll, 1)
        self._build_details()
        self._build_actions()
        self._refresh()
        self.search.textChanged.connect(self._filter)
        self.search.setText(query)
        available = self.screen().availableGeometry()
        self.resize(min(780, available.width() * 9 // 10), min(710, available.height() * 9 // 10))
        self._focus_search()

    def _build_tasks(self, body):
        self.sidebar = QScrollArea(widgetResizable=True, objectName="taskScroll")
        self.sidebar.setFrameShape(QFrame.Shape.NoFrame)
        self.sidebar.setFixedWidth(max(189, self.fontMetrics().horizontalAdvance("Masks & analysis   999") + 50))
        content = QWidget()
        tasks = QVBoxLayout(content)
        tasks.setContentsMargins(8, 4, 8, 8)
        tasks.setSpacing(2)
        self.task_buttons = {}
        groups = [ALL, *(name for name in TASKS if any(e.task == name for e in self.entries))]
        if self.editor:
            groups.extend([FAVORITES, RECENT])
        for group in groups:
            if group == FAVORITES:
                tasks.addSpacing(7)
            button = QPushButton(checkable=True, flat=True, autoDefault=False)
            button.setProperty("taskButton", True)
            button.setMinimumHeight(self.fontMetrics().height() + 14)
            row = QHBoxLayout(button)
            row.setContentsMargins(9, 3, 9, 3)
            row.addWidget(_label(group), 1)
            count = _label(name="operationLabel")
            row.addWidget(count)
            tasks.addWidget(button)
            self.task_buttons[group] = button, count
            self.tasks.addItem(group, group)
            button.clicked.connect(lambda _, task=group: self._set_group(task))
        tasks.addStretch()
        self.sidebar.setWidget(content)
        body.addWidget(self.sidebar)
        self.tasks.activated.connect(lambda _: self._set_group(self.tasks.currentData()))

    def _build_details(self):
        info = QFrame(objectName="operationDetails")
        layout = QVBoxLayout(info)
        layout.setContentsMargins(14, 6, 12, 6)
        heading = QHBoxLayout()
        self.name = _label(bold=True)
        self.version = _label(name="operationLabel")
        self.favorite = icon_button("favorite", "Add to favorites", "favoriteOperation", self._favorite)
        self.favorite.setCheckable(True)
        self.favorite.setAutoDefault(False)
        self.favorite.setVisible(self.editor is not None)
        heading.addWidget(self.name, 1)
        heading.addWidget(self.version)
        heading.addWidget(self.favorite)
        layout.addLayout(heading)
        self.info = QScrollArea(widgetResizable=True, objectName="operationInfo")
        self.info.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        self.fields = QGridLayout(content)
        self.fields.setContentsMargins(0, 0, 3, 4)
        self.fields.setHorizontalSpacing(14)
        self.fields.setVerticalSpacing(3)
        self.fields.setColumnStretch(1, 1)
        self.lines = []
        self.info.setWidget(content)
        layout.addWidget(self.info)
        self.layout_root.addWidget(info, 2)
        self.detail_panel = info

    def _build_actions(self):
        footer = QFrame(objectName="batchFooter")
        layout = QVBoxLayout(footer)
        layout.setContentsMargins(12, 8, 12, 10)
        self.plan_label = _label(name="hint")
        self.feedback = _label(name="stageNotice")
        self.feedback.hide()
        layout.addWidget(self.plan_label)
        layout.addWidget(self.feedback)
        self.action_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        layout.addLayout(self.action_row)
        self.keep_open = QCheckBox("Keep open", objectName="keepPickerOpen")
        self.keep_open.setToolTip("Add and keep open. Ctrl+Enter adds one operation and keeps this window open.")
        self.keep_open.setVisible(self.editor is not None)
        self.action_row.addWidget(self.keep_open)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.cancel = QPushButton("Cancel", autoDefault=False)
        self.cancel.clicked.connect(self.reject)
        self.existing = QPushButton(autoDefault=False, objectName="locateInput")
        self.existing.clicked.connect(self._locate)
        self.single = QPushButton("Add only", autoDefault=False, objectName="addOnly")
        self.single.clicked.connect(lambda: self._add(self.selected))
        self.add = QPushButton("Add operation", autoDefault=False, objectName="confirmOperation")
        primary(self.add)
        self.add.clicked.connect(lambda: self._add(self.selected, with_inputs=True))
        for button in (self.cancel, self.existing, self.single, self.add):
            buttons.addWidget(button)
        self.action_row.addLayout(buttons, 1)
        self.layout_root.addWidget(footer)

    def resizeEvent(self, event):
        narrow = event.size().width() < self.sidebar.width() + 425
        self.sidebar.setVisible(not narrow)
        self.tasks.setVisible(narrow)
        self.result_count.setVisible(bool(self.query) and not narrow)
        self.action_row.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
        self.search.setPlaceholderText("Search all operations…" if narrow else
                                       "Search all operations, e.g. glare or camera shake")
        super().resizeEvent(event)

    def _group_entries(self, group):
        if group == ALL:
            return self.entries
        if group == FAVORITES:
            return tuple(e for e in self.entries if e.key in self.editor.browser.favorites)
        if group == RECENT:
            return tuple(self.rows[k].entry for k in self.editor.browser.recent if k in self.rows)
        return tuple(e for e in self.entries if e.task == group)

    def _focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def _set_group(self, group):
        self.group = group
        self.saved_view = None
        if self.search.text():
            self.search.clear()
        else:
            self._filter("")

    def _refresh(self):
        if self.editor:
            self.statuses = editor_command(self, self.editor.browser_status, before=self.before, after=self.after)
            anchor = self.before or self.after
            if anchor:
                pos = next(i for i, status in enumerate(self.editor.status.stages) if status.stage.id == anchor)
                label = self.editor.status.stages[pos].title
                self.position.setText(f"Insert {'before' if self.before else 'after'} #{pos + 1} {label}")
            self.position.setVisible(bool(anchor))
        else:
            self.position.hide()
        for entry in self.entries:
            desc, ref = entry.descriptor, entry.model_ref
            if self.editor:
                status = self.statuses[entry.key]
                plan, issue, availability = status.plan, status.issue, status.readiness
            else:
                plan, issue = None, ""
                availability = self.readiness(desc, ref) if self.readiness else ""
            self.rows[entry.key].update_status(issue, plan, availability)
        self._update_groups()
        self._filter(self.query, preserve=True)

    def _update_groups(self):
        for i, (group, (button, label)) in enumerate(self.task_buttons.items()):
            count = len(self._group_entries(group))
            label.setText(str(count))
            button.setAccessibleName(f"{group} ({count})")
            self.tasks.setItemText(i, f"{group} ({count})")

    def _filter(self, text, *, preserve=False):
        bar = self.scroll.verticalScrollBar()
        if not preserve:
            self.feedback.hide()
        selection, position = (self.selected, bar.value()) if preserve else (None, 0)
        if text.strip() and not self.query:
            self.saved_view = self.selected, bar.value()
        elif not text.strip() and self.saved_view:
            selection, position = self.saved_view
            self.saved_view = None
        self.query = text.strip()
        group = ALL if self.query else self.group
        for key, (button, _) in self.task_buttons.items():
            button.setChecked(key == group)
        self.tasks.setCurrentIndex(self.tasks.findData(group))
        self.results = (search_operations(self.entries, self.query) if self.query else self._group_entries(group))
        count = len(self.results)
        self.result_count.setText(f"{count} match" if count == 1 else f"{count} matches")
        self.result_count.setVisible(bool(self.query) and self.tasks.isHidden())
        self.tasks.setItemText(0, f"All tasks · {self.result_count.text()}" if self.query else
                               f"{ALL} ({len(self.entries)})")
        shown = {entry.key for entry in self.results}
        for key, card in self.rows.items():
            card.setVisible(key in shown)
        previous = self.search
        for i, entry in enumerate(self.results):
            card = self.rows[entry.key]
            if self.cards.indexOf(card) != i:
                self.cards.insertWidget(i, card)
            QWidget.setTabOrder(previous, card)
            previous = card
        empty = "No matching operations."
        if group == FAVORITES:
            empty = "Select an operation and use the star to add it to Favorites."
        elif group == RECENT:
            empty = "Operations you add will appear here."
        self.no_matches.setText(empty)
        self.no_matches.setVisible(not self.results)
        self.clear.setVisible(bool(self.query) and not self.results)
        self.detail_panel.setVisible(bool(self.results))
        self.add.setEnabled(bool(self.results))
        if self.results:
            self._select(selection if selection in self.results else self.results[0])
        else:
            self.selected = None
            self.single.hide()
            self.existing.hide()
            self.plan_label.hide()
            self.add.setText("Add operation")
        self.cards.activate()
        bar.setValue(position)
        if position:
            results = self.results
            QTimer.singleShot(0, self, lambda: bar.setValue(position) if self.results is results else None)

    def _select(self, entry):
        self.selected = entry
        card = self.rows[entry.key]
        for row in self.rows.values():
            row.setChecked(row is card)
        self.name.setText(entry.descriptor.title)
        self.version.setText(f"v{entry.descriptor.version}")
        if self.editor:
            favorite = entry.key in self.editor.browser.favorites
            self.favorite.setChecked(favorite)
            hint = "Remove from favorites" if favorite else "Add to favorites"
            self.favorite.setToolTip(hint)
            self.favorite.setAccessibleName(hint)
        # A stretch row keeps fields at the top without clipping wrapped values
        # when a narrow viewport acquires a vertical scrollbar.
        self.fields.setRowStretch(len(self.lines), 0)
        for i, (key, text) in enumerate(card.details):
            if i == len(self.lines):
                label, value = _label(name="operationLabel"), _label()
                self.fields.addWidget(label, i, 0, Qt.AlignmentFlag.AlignTop)
                self.fields.addWidget(value, i, 1)
                self.lines.append((label, value))
            label, value = self.lines[i]
            label.setText(key)
            value.setText(text)
            label.show()
            value.show()
        for label, value in self.lines[len(card.details):]:
            label.hide()
            value.hide()
        self.fields.setRowStretch(len(self.lines), 1)
        self.info.verticalScrollBar().setValue(0)
        self._show_plan(self.statuses[entry.key].plan if self.editor else None)

    def _show_plan(self, plan):
        additions = plan.prerequisites if plan else ()
        existing = plan.existing if plan else None
        self.existing.setVisible(existing is not None)
        self.single.setVisible(bool(additions))
        self.add.setText("Add only" if existing else "Add operation")
        hint = ""
        if additions:
            names = []
            issues = []
            for item in additions:
                name = item.descriptor.title
                issue = self.statuses[item.key].issue
                if issue:
                    name += " (off)"
                    if issue not in issues:
                        issues.append(issue)
                if self.rows[item.key].warning:
                    name += " (non-commercial)"
                names.append(name)
            hint = "\n".join(["Add first · " + " → ".join(names), *issues])
            if len(additions) > 1:
                self.add.setText("Add with inputs")
            elif EXPOSED_SKIN in additions[0].descriptor.provides:
                self.add.setText("Add with mask")
            else:
                self.add.setText("Add with input")
            self.single.setToolTip("Enter or double-click adds this operation alone. It needs the missing inputs to run.")
        elif existing:
            self.existing.setText(f"Show #{existing.position}")
            hint = plan.fix
        elif plan and plan.missing:
            hint = "Needs " + ", ".join(plan.missing) + " before this operation."
        self.plan_label.setText(hint)
        self.plan_label.setVisible(bool(hint))

    def _favorite(self):
        try:
            editor_command(self, self.editor.toggle_favorite, self.selected.key)
        except RetouchingError as exc:
            self.feedback.setText(str(exc))
            self.feedback.show()
        else:
            self.feedback.hide()
        self._update_groups()
        self._filter(self.query, preserve=True)

    def _locate(self):
        source = self.statuses[self.selected.key].plan.existing
        self.reject()
        self.locate.emit(source.stage_id)

    def _add(self, entry, *, with_inputs=False, keep=False):
        if entry is None or entry not in self.results:
            return
        if self.editor:
            prerequisites = self.statuses[entry.key].plan.prerequisites if with_inputs else ()
            try:
                index = self.editor.insertion_index(before=self.before, after=self.after)
                status = editor_command(self, self.editor.add_operation, entry.descriptor.operation,
                                        entry.descriptor.version, model_ref=entry.model_ref, before=self.before,
                                        after=self.after, prerequisites=tuple(item.key for item in prerequisites))
            except RetouchingError as exc:
                self.feedback.setText(str(exc))
                self.feedback.show()
                return
            end = index + len(prerequisites) + 1
            stage_id = status.stages[end - 1].stage.id
            if self.after:
                self.after = stage_id
            self.added.emit(stage_id)
            if keep or self.keep_open.isChecked():
                self.cancel.setText("Done")
                state = {"unavailable": " · Off, check model or device", "blocked": " · Needs inputs"}
                self.feedback.setText(f"Added #{end} {entry.descriptor.title}" + state.get(status.stages[end - 1].state, ""))
                self.feedback.show()
                self._refresh()
                self._focus_search()
                return
        self.accept()
        self.chosen.emit(*entry.key)

    def eventFilter(self, source, event):
        if event.type() == QEvent.Type.FocusIn and isinstance(source, OperationChoice):
            if source.entry in self.results:
                self._select(source.entry)
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if not event.isAutoRepeat():
                    self._add(self.selected, keep=bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))
                return True
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and self.results:
                move = 1 if key == Qt.Key.Key_Down else -1
                index = max(0, min(len(self.results) - 1, self.results.index(self.selected) + move))
                self._select(self.results[index])
                row = self.rows[self.selected.key]
                if source is not self.search:
                    row.setFocus()
                self.scroll.ensureWidgetVisible(row, 0, 4)
                return True
        return super().eventFilter(source, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self.search.text():
            self.search.clear()
            self.search.setFocus()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and isinstance(self.focusWidget(), QPushButton):
            if not event.isAutoRepeat():
                self.focusWidget().click()
        else:
            super().keyPressEvent(event)
