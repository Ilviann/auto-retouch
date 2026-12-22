"""Describe the actual analysis inputs, independently of any desktop widgets."""

from dataclasses import dataclass

from .image_state import DEFOCUS_BLUR, EXPOSED_SKIN, FACE_REGIONS, FACIAL_FEATURES, MOTION_BLUR, PERSON_FOREGROUND


NAMES = {EXPOSED_SKIN: "Exposed skin", FACE_REGIONS: "Detected faces", MOTION_BLUR: "Motion estimate",
         DEFOCUS_BLUR: "Defocus radius",
         FACIAL_FEATURES: "Facial feature protection", PERSON_FOREGROUND: "Person foreground"}


@dataclass(frozen=True)
class Source:
    position: int
    title: str
    stage_id: str

    @property
    def label(self):
        return f"#{self.position} {self.title}"


@dataclass(frozen=True)
class Guidance:
    target: str
    warning: str = ""
    needs: str = ""
    fix: str = ""
    producer: Source | None = None
    suggestion: str = ""


def target_text(descriptor, stage, sources, *, standalone=False):
    """Sources contain only compatible outputs available at this stage's input."""
    active = descriptor.active_optional_inputs(stage)
    required = descriptor.active_required_inputs(stage)
    warning = ""
    parts = []
    for spec in required:
        name = NAMES.get(spec, spec.key)
        source = sources.get(spec)
        if source and len(required) > 1:
            parts.append(f"{name} #{source.position}")
        else:
            parts.append(f"{name} · {source.label}" if source else f"Needs {name.lower()}")
    if FACE_REGIONS in active:
        source = sources.get(FACE_REGIONS)
        if source:
            parts.append(f"Detected faces · {source.label}")
        else:
            parts.append("Whole image")
            warning = ("Standalone preview has no face regions." if standalone else
                       "No upstream face regions. This edit will affect the whole image.")
    if FACIAL_FEATURES in descriptor.optional:
        source = sources.get(FACIAL_FEATURES)
        if FACIAL_FEATURES not in active:
            parts.append("Feature protection off")
        elif source:
            parts.append(f"Protected by {source.label}")
        else:
            warning = "Optional feature protection is unavailable. To use it, add or enable Protect facial features first."
    return " · ".join(parts) or ("Whole image" if descriptor.changes_pixels else "Analysis"), warning


def inputs_for(statuses, registry):
    available = {}
    for number, item in enumerate(statuses, 1):
        if item.state != "ready":
            continue
        descriptor = registry.descriptor(item.stage.operation, item.stage.operation_version)
        if descriptor.changes_geometry:
            available.clear()
        source = Source(number, item.title, item.stage.id)
        for spec in descriptor.provides:
            for old in tuple(available):
                if old.key == spec.key:
                    del available[old]
            available[spec] = source
    return available


def find_producer(statuses, registry, spec, index, *, exclude_id=None):
    """Find a fixable instance when a required input is missing at index."""
    candidates = (Source(pos, other.title, other.stage.id) for pos, other in enumerate(statuses, 1)
                  if other.stage.id != exclude_id and spec in registry.descriptor(
                      other.stage.operation, other.stage.operation_version).provides)
    return min(candidates, key=lambda s: abs(index + 1 - s.position), default=None)


def producer_fix(source, statuses, index, target):
    producer = statuses[source.position - 1]
    later = source.position > index
    if producer.issues:
        return f"Resolve the error on {source.label}, then enable it before {target}."
    elif producer.state == "blocked":
        action = "Resolve the inputs for"
    elif not producer.stage.enabled:
        action = "Move and enable" if later else "Enable"
    else:
        # A ready producer in the prefix may have been invalidated by a later
        # geometry change or by a different version of the same context.
        return f"Move {source.label} immediately before {target}."
    return f"{action} {source.label} before {target}."


def guidance(statuses, registry, index, *, stage=None, standalone=False):
    item = statuses[index]
    stage = stage or item.stage
    descriptor = registry.descriptor(stage.operation, stage.operation_version)
    sources = inputs_for(statuses[:index], registry)
    target, warning = target_text(descriptor, stage, {} if standalone else sources, standalone=standalone)
    for spec in descriptor.active_required_inputs(stage):
        name = NAMES.get(spec, spec.key)
        if spec in sources:
            if standalone:
                source = sources[spec]
                return Guidance(target, warning, name, f"Preview in pipeline uses {source.label}.", source)
            continue
        source = find_producer(statuses, registry, spec, index, exclude_id=stage.id)
        if source:
            fix = producer_fix(source, statuses, index, f"#{index + 1} {item.title}")
            return Guidance(target, warning, name, fix, source)
        suggestion = next((d.title for d in registry.descriptors() if spec in d.provides), "")
        return Guidance(target, warning, name, f"Add {suggestion or name} before #{index + 1} {item.title}.",
                        suggestion=suggestion)
    if not standalone:
        for pos, other in enumerate(statuses[:index], 1):
            if other.state == "blocked":
                source = Source(pos, other.title, other.stage.id)
                return Guidance(target, warning, "earlier analysis", f"Resolve the inputs for {source.label}.", source)
    return Guidance(target, warning)
