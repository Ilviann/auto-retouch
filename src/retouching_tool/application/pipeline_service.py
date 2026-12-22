"""Transactional pipeline editing and local readiness, without GUI dependencies."""

from collections import deque
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from ..errors import RetouchingError
from ..config import ScalingSettings
from ..json_io import atomic_json, read_json
from ..operations.person_foreground import MODEL as PERSON_FOREGROUND_MODEL
from ..operations.alibaba_skin import BLEMISH_MODEL, MODEL as ALIBABA_MODEL, SMOOTHING_MODEL
from ..operations.auto_color_grade import MODEL as CSRNET_MODEL
from ..operations.iat_exposure import MODEL as IAT_EXPOSURE_MODEL
from ..operations.neural_deblur import DEFOCUS_MODEL, MOTION_MODEL, NAFNET_MODEL
from ..operations.face_detection import MODEL as YUNET_MODEL
from ..operations.facial_features import MODEL as FACIAL_FEATURES_MODEL
from ..operations.exposed_skin import MODEL as EXPOSED_SKIN_MODEL
from ..pipeline.assets import ModelCatalog
from ..pipeline.definition import PipelineDefinition, parse_pipeline
from ..pipeline.guidance import guidance
from ..pipeline.registry import application_registry
from ..pipeline.validation import validate_pipeline
from .operation_browser import BrowserPreferences, ChoiceStatus, insertion_plan, operation_entries
from .state import WorkspaceState


UNTITLED_PIPELINE = "Untitled pipeline"


def _name_untitled_pipeline(definition, path=None):
    if definition.name in ("Empty foundation pipeline", UNTITLED_PIPELINE):
        name = path.stem.strip()[:200] if path else ""
        return replace(definition, name=name or UNTITLED_PIPELINE)
    return definition


class PipelineService:
    def __init__(self, checkpoints, backend, diagnostics, *, autosave=None, registry=None, catalog=None,
                 scaling=ScalingSettings(), pytorch_backend=None, preset_folder=None):
        self.checkpoints, self.backend, self.diagnostics = checkpoints, backend, diagnostics
        self.autosave = autosave
        self.state = WorkspaceState(autosave) if autosave is not None else None
        self.preset_folder = preset_folder if preset_folder is not None else checkpoints.parent / "pipelines"
        self.preset_path = None
        self.preset_notice = ""
        self.scaling = scaling
        self.pytorch_backend = pytorch_backend
        self.registry = registry if registry is not None else application_registry()
        self.catalog = catalog if catalog is not None else ModelCatalog(
            (PERSON_FOREGROUND_MODEL, ALIBABA_MODEL, YUNET_MODEL, SMOOTHING_MODEL, BLEMISH_MODEL,
             EXPOSED_SKIN_MODEL, FACIAL_FEATURES_MODEL, CSRNET_MODEL, IAT_EXPOSURE_MODEL,
             DEFOCUS_MODEL, MOTION_MODEL, NAFNET_MODEL))
        self.status = validate_pipeline(PipelineDefinition(UNTITLED_PIPELINE), self.registry,
                                        self.catalog, checkpoints, backend, pytorch_backend)
        self._saved_definition = self.status.definition
        self._undo = deque(maxlen=50)
        self._redo = deque(maxlen=50)
        self._forced_off = set()
        self.browser = BrowserPreferences()

    @property
    def can_undo(self):
        return bool(self._undo)

    @property
    def can_redo(self):
        return bool(self._redo)

    def modified_stages(self):
        saved = self._saved_definition
        previous = {s.id: (i, s) for i, s in enumerate(saved.stages)} if saved else {}
        return {s.id for i, s in enumerate(self.status.definition.stages) if previous.get(s.id) != (i, s)}

    def _clear_history(self):
        self._undo.clear()
        self._redo.clear()
        self._forced_off = {item.stage.id for item in self.status.stages if item.issues}

    def _apply_edit(self, definition, **state_fields):
        previous = self.status.definition
        checked = self._commit(definition, edit=True, write_unchanged=False, **state_fields)
        if previous != checked.definition:
            self._undo.append(previous)
            self._redo.clear()
        return checked

    def _restore_edit(self, source, destination):
        if not source:
            return self.status
        previous = self.status.definition
        # History cannot turn an operation back on after its model was forced off.
        stages = tuple(replace(s, enabled=False) if s.id in self._forced_off else s
                       for s in source[-1].stages)
        checked = self._commit(replace(previous, stages=stages), edit=True)
        source.pop()
        destination.append(previous)
        return checked

    def undo(self):
        return self._command(lambda: self._restore_edit(self._undo, self._redo))

    def redo(self):
        return self._command(lambda: self._restore_edit(self._redo, self._undo))

    @property
    def has_unsaved_changes(self):
        return self.status.definition != self._saved_definition

    def list_presets(self):
        folder = self.preset_folder
        try:
            folder.mkdir(parents=True, exist_ok=True)
            return sorted((path for path in folder.iterdir() if path.suffix.casefold() == ".json" and path.is_file()),
                          key=lambda path: path.name.casefold())
        except OSError as exc:
            message = f"Cannot list pipeline presets in {folder}. Check the folder in Settings: {exc}"
            self.diagnostics.emit("PRESET_FOLDER_UNAVAILABLE", message, component="pipeline", level="ERROR",
                                  exc_info=True, preset_folder=folder)
            raise RetouchingError("PRESET_FOLDER_UNAVAILABLE", message) from exc

    def stage_backend(self, stage):
        return self.registry.descriptor(stage.operation, stage.operation_version).execution_backend(
            self.backend, self.pytorch_backend)

    def guidance(self, stage_id, *, standalone=False, stage=None):
        statuses = self.status.stages
        position = next(i for i, item in enumerate(statuses) if item.stage.id == stage_id)
        return guidance(statuses, self.registry, position, standalone=standalone, stage=stage)

    def restore_browser(self, data):
        try:
            self.browser = BrowserPreferences.parse(data.get("operation_browser", {}),
                                                    operation_entries(self.registry.descriptors()))
        except ValueError as exc:
            message = f"Could not restore favorite and recent operations. {exc}"
            self.diagnostics.emit("OPERATION_BROWSER_INVALID", message, component="pipeline", level="WARNING",
                                  exc_info=True, state_path=self.autosave)
            return message
        return ""

    def toggle_favorite(self, key):
        def action():
            if not any(item.key == key for item in operation_entries(self.registry.descriptors())):
                raise RetouchingError("OPERATION_UNKNOWN", "This operation is no longer available. Reopen Add operation.")
            updated = self.browser.toggle(key)
            if self.state is not None:
                try:
                    self.state.update(operation_browser=updated.to_json())
                except OSError as exc:
                    raise RetouchingError("STATE_WRITE_FAILED", f"Cannot save favorites to {self.autosave}: {exc}") from exc
            self.browser = updated
        self._command(action, operation=key[0], operation_version=key[1], model_ref=key[2])

    def insertion_index(self, *, before=None, after=None):
        stages = self.status.stages
        if before is None and after is None:
            return len(stages)
        if before is not None and after is not None:
            raise RetouchingError("STAGE_ORDER_INVALID", "Choose either before or after a stage.")
        anchor = before if before is not None else after
        for index, item in enumerate(stages):
            if item.stage.id == anchor:
                return index if before is not None else index + 1
        raise RetouchingError("STAGE_UNKNOWN", "The insertion point has changed. Reopen Add operation.")

    def browser_status(self, *, before=None, after=None):
        entries = operation_entries(self.registry.descriptors())
        index = self.insertion_index(before=before, after=after)
        return {entry.key: ChoiceStatus(insertion_plan(entry, entries, self.status.stages, self.registry, index),
                                        self._choice_issue(entry.descriptor, entry.model_ref), entry.model_ref)
                for entry in entries}

    def _choice_issue(self, descriptor, model_ref):
        """Fast catalog hints. Adding an operation always goes through pipeline validation."""
        device = descriptor.execution_backend(self.backend, self.pytorch_backend)
        if device not in descriptor.backends:
            return "Prepared device unavailable"
        if model_ref:
            model = self.catalog.manifest(model_ref)
            if model and device not in model.backends:
                return "Prepared device unavailable"
            if not model or any(not (self.checkpoints / file.relative_path).is_file() for file in model.files):
                return "Missing files · open AI models"
            if any(item.issues and item.stage.model_ref == model_ref for item in self.status.stages):
                return "Check files in AI models"
        return ""

    def choice_readiness(self, descriptor, model_ref, *, before=None, after=None):
        return self.browser_status(before=before, after=after)[descriptor.operation, descriptor.version, model_ref].readiness

    def _commit(self, definition, *, persist=True, write_unchanged=True, edit=False, **state_fields):
        checked = validate_pipeline(definition, self.registry, self.catalog, self.checkpoints, self.backend,
                                    self.pytorch_backend, edit=edit)
        if persist and self.autosave is not None and (write_unchanged or checked.definition != self.status.definition):
            self._persist(checked.definition, **state_fields)
        self._apply_status(checked)
        return checked

    def _apply_status(self, checked):
        previous = {s.stage.id: s for s in self.status.stages}
        self.status = checked
        self._forced_off.update(item.stage.id for item in checked.stages if item.issues)
        for stage in checked.stages:
            old = previous.get(stage.stage.id)
            context = dict(stage_instance_id=stage.stage.id, operation=stage.stage.operation,
                           operation_version=stage.stage.operation_version, model_ref=stage.stage.model_ref,
                           component="pipeline", backend=self.stage_backend(stage.stage))
            if stage.issues and (old is None or old.issues != stage.issues):
                self.diagnostics.emit("STAGE_ASSET_UNAVAILABLE", "Stage is off; supply/validate required model files, then recheck and enable explicitly",
                    level="ERROR", issues=[{"code": i.code, "message": i.message, "path": i.path, "technical_cause": i.technical_cause} for i in stage.issues], **context)
            elif old is not None and old.issues and not stage.issues:
                self.diagnostics.emit("STAGE_ASSET_RECOVERED", "Stage assets validated; stage remains off until explicitly enabled", **context)
            if stage.dependency_errors and (old is None or old.dependency_errors != stage.dependency_errors):
                self.diagnostics.emit("STAGE_CONTEXT_BLOCKED", "; ".join(stage.dependency_errors), level="ERROR", **context)

    @contextmanager
    def changing_checkpoints(self, checkpoints):
        """Persist forced disables, then publish readiness when the folder change commits."""
        if checkpoints == self.checkpoints:
            yield
            return
        previous = self.status.definition
        checked = validate_pipeline(previous, self.registry, self.catalog, checkpoints, self.backend, self.pytorch_backend)
        save_disabled = self.autosave is not None and checked.definition != previous
        if save_disabled:
            self._persist(checked.definition)
        try:
            yield
        except Exception:
            if save_disabled:
                self._persist(previous)
            raise
        self.checkpoints = checkpoints
        self._apply_status(checked)

    def _command(self, action, **context):
        try:
            return action()
        except Exception as exc:
            self.diagnostics.emit("PIPELINE_COMMAND_FAILED", str(exc), component="pipeline", level="ERROR",
                                  exc_info=True, **context)
            raise

    def new_pipeline(self):
        def action():
            checked = self._commit(PipelineDefinition(UNTITLED_PIPELINE), preset=None)
            self._clear_history()
            self.preset_path = None
            self._saved_definition = checked.definition
            self.preset_notice = ""
            return checked
        return self._command(action)

    def load(self, path: Path, *, persist=True):
        def action():
            definition = _name_untitled_pipeline(parse_pipeline(read_json(path), self.registry), path)
            checked = self._commit(definition, persist=persist, preset=str(path.absolute()))
            self._clear_history()
            self.preset_path, self._saved_definition = path, definition
            self.preset_notice = ""
            return checked
        return self._command(action, preset_path=path)

    def _persist(self, definition, **fields):
        try:
            self.state.update(pipeline=definition.to_json(), **fields)
        except OSError as exc:
            raise RetouchingError("PIPELINE_WRITE_FAILED", f"Cannot save working pipeline to {self.autosave}: {exc}") from exc

    def _remember_preset(self):
        self.preset_notice = ""
        if self.autosave is None:
            return
        try:
            self._persist(self.status.definition, preset=str(self.preset_path.absolute()))
        except RetouchingError as exc:
            self.preset_notice = f"Cannot remember the selected preset for the next launch: {exc}"
            self.diagnostics.emit("PRESET_SELECTION_WRITE_FAILED", self.preset_notice, level="WARNING",
                                  component="pipeline", exc_info=True, preset_path=self.preset_path)

    def restore(self, data=None):
        """Restore working edits independently of the portable preset they came from."""
        if data is None:
            data = self.state.read()
            self.restore_browser(data)
        status = self.load_data(data["pipeline"], persist=False)
        try:
            saved = data.get("preset")
            if saved is not None:
                if not isinstance(saved, str) or not Path(saved).is_absolute():
                    raise ValueError(f"Expected an absolute preset path in {self.autosave}")
                path = Path(saved)
                self._saved_definition = _name_untitled_pipeline(parse_pipeline(read_json(path), self.registry), path)
                self.preset_path = path
                self.status = replace(status, definition=_name_untitled_pipeline(status.definition, path))
        except (OSError, ValueError, RetouchingError) as exc:
            self._saved_definition = None
            self.preset_notice = f"Restored the working pipeline. Its saved preset could not be read: {exc}"
            self.diagnostics.emit("PRESET_SELECTION_RESTORE_FAILED", self.preset_notice, level="WARNING",
                                  component="pipeline", exc_info=True, selection_path=self.autosave)
        return self.status

    def load_data(self, data, *, persist=True):
        checked = self._command(lambda: self._commit(_name_untitled_pipeline(parse_pipeline(data, self.registry)),
                                                     persist=persist))
        self._clear_history()
        return checked

    def save(self, path: Path):
        definition = _name_untitled_pipeline(self.status.definition, path)
        def write_preset():
            if self.autosave is not None and path.resolve() == self.autosave.resolve():
                raise RetouchingError("PIPELINE_WRITE_FAILED", "Choose a preset filename separate from the desktop state file.")
            self._write(path, definition)
        self._command(write_preset, preset_path=path)
        renamed = definition != self.status.definition
        if renamed:
            self.status = replace(self.status, definition=definition)
        self.preset_path, self._saved_definition = path, definition
        self._remember_preset()

    @staticmethod
    def _write(path, definition):
        try:
            atomic_json(path, definition.to_json())
        except OSError as exc:
            raise RetouchingError("PIPELINE_WRITE_FAILED", f"Cannot save pipeline to {path}; check permissions/free space: {exc}") from exc

    def recheck(self, *, write_unchanged=True):
        return self._command(lambda: self._commit(self.status.definition, write_unchanged=write_unchanged))

    def refresh_availability(self):
        # StageSession independently verifies all model files when a stage actually runs.
        return self._command(lambda: self._commit(self.status.definition, edit=True, write_unchanged=False))

    def preflight(self, *, write_unchanged=True):
        status = self.recheck(write_unchanged=write_unchanged)
        if not status.executable:
            error = RetouchingError("PIPELINE_CONTEXT_BLOCKED", "Enabled operations have unresolved context; fix their analysis dependencies or turn them off")
            self.diagnostics.emit(error.code, str(error), component="pipeline", level="ERROR")
            raise error
        # Frozen tuple definitions can be held by jobs independently of later edits.
        return status.definition

    def resolve_scaling(self, definition):
        defaults = self.scaling
        stages = tuple(replace(stage, parameters=tuple(
            (name, getattr(defaults, name) if value == "inherit" else value)
            for name, value in stage.parameters)) for stage in definition.stages)
        return replace(definition, stages=stages)

    def _edit(self, stage_id, transform, *, image_id=None):
        def action():
            if not any(s.id == stage_id for s in self.status.definition.stages):
                raise RetouchingError("STAGE_UNKNOWN", f"No stage instance {stage_id}")
            data = self.status.definition.to_json()
            data["stages"] = [transform(s) if s["id"] == stage_id else s for s in data["stages"]]
            return self._apply_edit(parse_pipeline(data, self.registry))
        return self._command(action, stage_instance_id=stage_id, image_id=image_id)

    def set_enabled(self, stage_id, enabled):
        def change(stage):
            if type(enabled) is not bool:
                raise RetouchingError("STAGE_ENABLE_INVALID", "Enabled must be boolean")
            return {**stage, "enabled": enabled}
        status = self._edit(stage_id, change)
        if enabled:
            item = next(item for item in status.stages if item.stage.id == stage_id)
            if item.issues:
                error = RetouchingError("STAGE_UNAVAILABLE", "; ".join(i.message for i in item.issues))
                self.diagnostics.emit(error.code, str(error), component="pipeline", level="ERROR", stage_instance_id=stage_id)
                raise error
            self._forced_off.discard(stage_id)
        return status

    def set_parameters(self, stage_id, parameters, *, image_id=None):
        return self._edit(stage_id, lambda stage: {**stage, "parameters": parameters}, image_id=image_id)

    def set_parameter(self, stage_id, name, value):
        return self._edit(stage_id, lambda stage: {**stage, "parameters": {**stage["parameters"], name: value}})

    def add_operation(self, operation, version, *, model_ref=None, before=None, after=None, prerequisites=()):
        """Insert exactly the approved choices as one validated, undoable edit."""
        key = operation, version, model_ref
        prerequisites = tuple(prerequisites)

        def action():
            index = self.insertion_index(before=before, after=after)
            if isinstance(operation, str) and type(version) is int and self.registry.is_retired(operation, version):
                raise RetouchingError("OPERATION_UNKNOWN", "This operation has been retired. Choose another operation.")
            if prerequisites:
                entries = operation_entries(self.registry.descriptors())
                entry = next((item for item in entries if item.key == key), None)
                plan = insertion_plan(entry, entries, self.status.stages, self.registry, index) if entry else None
                if plan is None or tuple(item.key for item in plan.prerequisites) != prerequisites:
                    raise RetouchingError("STAGE_INPUTS_CHANGED", "Required inputs changed. Review the operations again.")
            data = self.status.definition.to_json()
            data["stages"][index:index] = [
                {"id": uuid4().hex, "operation": name, "operation_version": number, "enabled": True,
                 "parameters": {}, **({"model_ref": model} if model is not None else {})}
                for name, number, model in (*prerequisites, key)
            ]
            definition = parse_pipeline(data, self.registry)
            updated = self.browser.with_recent(key)
            status = self._apply_edit(definition, operation_browser=updated.to_json())
            self.browser = updated
            return status
        return self._command(action, operation=operation, operation_version=version, model_ref=model_ref,
                             stage_instance_id=before or after)

    def add(self, stage_data):
        def action():
            data = self.status.definition.to_json()
            data["stages"].append(stage_data)
            return self._apply_edit(parse_pipeline(data, self.registry))
        return self._command(action)

    def duplicate(self, stage_id):
        def action():
            data = self.status.definition.to_json()
            for index, stage in enumerate(data["stages"]):
                if stage["id"] == stage_id:
                    data["stages"].insert(index + 1, {**stage, "id": uuid4().hex})
                    return self._apply_edit(parse_pipeline(data, self.registry))
            raise RetouchingError("STAGE_UNKNOWN", f"No stage instance {stage_id}")
        return self._command(action, stage_instance_id=stage_id)

    def reset_parameters(self, stage_id):
        return self.set_parameters(stage_id, {})

    def remove(self, stage_id):
        def action():
            if stage_id not in {s.id for s in self.status.definition.stages}:
                raise RetouchingError("STAGE_UNKNOWN", f"No stage instance {stage_id}")
            return self._apply_edit(replace(self.status.definition, stages=tuple(s for s in self.status.definition.stages if s.id != stage_id)))
        return self._command(action)

    def reorder(self, stage_ids):
        def action():
            stages = {s.id: s for s in self.status.definition.stages}
            if len(stage_ids) != len(stages) or set(stage_ids) != set(stages):
                raise RetouchingError("STAGE_ORDER_INVALID", "Reorder must contain every stage id exactly once")
            return self._apply_edit(replace(self.status.definition, stages=tuple(stages[key] for key in stage_ids)))
        return self._command(action)
