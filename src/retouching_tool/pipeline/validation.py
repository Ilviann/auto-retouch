"""Readiness and dependency checks shared by editor and execution preflight."""

from dataclasses import dataclass, replace

from .assets import AssetIssue
from .definition import ContextSpec, PipelineDefinition, StageDefinition
from .guidance import guidance


@dataclass(frozen=True)
class StageStatus:
    stage: StageDefinition
    title: str
    state: str
    issues: tuple[AssetIssue, ...] = ()
    dependency_errors: tuple[str, ...] = ()
    model_page: str | None = None
    license_warning: str = ""
    missing_inputs: tuple[ContextSpec, ...] = ()


@dataclass(frozen=True)
class PipelineStatus:
    definition: PipelineDefinition
    stages: tuple[StageStatus, ...]

    @property
    def executable(self):
        return not any(s.stage.enabled and (s.issues or s.dependency_errors) for s in self.stages)


def validate_pipeline(definition, registry, catalog, checkpoints, backend, pytorch_backend=None, *, edit=False):
    available, statuses, stages = {}, [], []
    checked = {}
    seen = {}
    for original in definition.stages:
        desc = registry.descriptor(original.operation, original.operation_version)
        device = desc.execution_backend(backend, pytorch_backend)
        key = original.model_ref, device
        if key not in checked:
            checked[key] = catalog.check(original.model_ref, checkpoints, device, edit=edit, seen=seen)
        issues = checked[key]
        if device not in desc.backends:
            issues += (AssetIssue("OPERATION_BACKEND_UNSUPPORTED", f"{desc.title} does not support the prepared {desc.inference_runtime} device {device}"),)
        stage = replace(original, enabled=False) if issues else original
        missing = ()
        if stage.enabled:
            missing = tuple(spec for spec in desc.active_required_inputs(stage) if available.get(spec.key) != spec)
            if not missing:
                if desc.changes_geometry:
                    available.clear()
                available.update((spec.key, spec) for spec in desc.provides)
        errors = tuple(f"{spec.key} v{spec.version} is required before #{len(stages) + 1} {desc.title}."
                       for spec in missing)
        state = "unavailable" if issues else "blocked" if missing else "ready" if stage.enabled else "skipped"
        statuses.append(StageStatus(stage, desc.title, state, issues, errors, catalog.publisher_url(stage.model_ref),
                                    catalog.license_warning(stage.model_ref), missing))
        stages.append(stage)
    for index, item in enumerate(statuses):
        if item.dependency_errors:
            fix = guidance(statuses, registry, index).fix
            statuses[index] = replace(item, dependency_errors=(*item.dependency_errors, fix))
    return PipelineStatus(replace(definition, stages=tuple(stages)), tuple(statuses))
