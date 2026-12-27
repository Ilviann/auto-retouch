"""Local, toolkit-independent display reads and processing previews."""

from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import partial
from threading import Event
from time import monotonic

from ..errors import PreviewCancelled, ResizeApprovalRequired, RetouchingError
from ..imaging.jpeg import JpegRuntime, encode_rgb_samples, encode_srgb_strip
from ..imaging.source import decode_source, read_srgb_source
from ..jobs.execution import ImageDiagnostics
from ..jobs.journal import runner_lock
from ..pipeline.definition import BLEND, BLEND_MODE, parse_pipeline
from ..pipeline.executor import StageRuntime, StageSession, blend_stage_result
from ..pipeline.image_state import EXPOSED_SKIN, FACE_REGIONS, FACIAL_FEATURES, PERSON_FOREGROUND, ContextEntry
from ..imaging.skin_matte import matte_strips, paint_protection
from ..operations.white_balance import sample_neutral
from ..pipeline.validation import validate_pipeline
from ..storage.batch_paths import current_file_stamp
from .batch import IndexedImage, SourceIndex

THUMBNAIL_SIZE = 320
OVERVIEW_SIZE = 1600
# Input and one float32 RGB result. Larger images still render at native resolution.
COMPARISON_PIXEL_BUDGET = 768 * 1024 * 1024


@dataclass(frozen=True)
class TileProgress:
    title: str
    backend: str
    completed: int
    total: int
    elapsed: float


class PreviewProgress:
    """One render request. The worker replaces one snapshot and the UI can request a stop."""

    def __init__(self):
        self.tiles: TileProgress | None = None
        self.original: DisplayImage | None = None
        self._cancelled = Event()

    def cancel(self):
        self._cancelled.set()

    @property
    def cancelled(self):
        return self._cancelled.is_set()

    def check_cancelled(self):
        if self.cancelled:
            raise PreviewCancelled()

    def tile_reporter(self, runtime, title):
        started = last_log = monotonic()

        def report(completed, total):
            nonlocal started, last_log
            now = monotonic()
            if not completed:
                started = now
            self.tiles = TileProgress(title, runtime.backend, completed, total, now - started)
            self.check_cancelled()
            if completed in (0, 1, total) or now - last_log >= 30:
                last_log = now
                runtime.emit("PREVIEW_TILE_PROGRESS",
                             f"{title} on {runtime.backend.upper()} · {completed}/{total} tiles complete.",
                             completed_tiles=completed, total_tiles=total, duration_ms=(now - started) * 1000)

        return report


class StagePreviewMode(StrEnum):
    RESULT = "Stage result"
    AFFECTED = "Show affected pixels"
    DIFFERENCE = "Pixel difference"


@dataclass(frozen=True)
class DisplayImage:
    width: int
    height: int
    rgb: bytes
    overview: DisplayImage | None = None
    # Three consecutive 256-bin sRGB histograms, independent of display equality.
    histogram: tuple[int, ...] = field(default=(), compare=False, repr=False)


@dataclass(frozen=True)
class PicturePreview:
    request_id: str
    title: str
    original: DisplayImage
    result: DisplayImage | None = None
    context: tuple[ContextEntry, ...] = ()
    result_caption: str | None = None
    stage_warning: str | None = None
    pipeline_warnings: tuple[tuple[str, str, str], ...] = ()


class _PreviewDiagnostics(ImageDiagnostics):
    def __init__(self, diagnostics, stage_id):
        super().__init__(diagnostics)
        self.stage_id = stage_id
        self.active_stage = None
        self.stage_warning = None
        self.result_caption = None
        self.stage_messages = {}

    def emit(self, code, message, **details):
        producer = details.get("stage_instance_id")
        if producer and producer == self.stage_id and "result_caption" in details:
            self.result_caption = details["result_caption"]
        if producer and details.get("level") == "WARNING":
            self.stage_messages[producer, message] = None
            if producer == self.stage_id:
                self.stage_warning = message
        super().emit(code, message, **details)


class StageComparison:
    """Render one photo serially. Derive displays from the most recent validated result."""

    def __init__(self, render):
        self._render = render
        self._baseline = None
        self._blended = None

    def render(self, request_id, parameters, *, resize_approvals=(), mode=StagePreviewMode.RESULT,
               show_affected_areas=False, progress=None):
        try:
            return self._render(request_id=request_id, parameters=parameters, _comparison=self,
                                resize_approvals=resize_approvals, mode=mode, show_affected_areas=show_affected_areas,
                                progress=progress)
        except RetouchingError as exc:
            # Only completed inputs and validated model outputs reach the cache. Keep them for retry.
            if not isinstance(exc, PreviewCancelled):
                self.clear()
            raise

    def clear(self):
        self._baseline = None
        self._blended = None

    @staticmethod
    def model_output(stage, descriptor):
        """A pixel-only model can reuse a full-opacity result across blend edits."""
        if (not stage.model_ref or not descriptor.changes_pixels or descriptor.changes_geometry
                or descriptor.provides):
            return None
        settings = dict(stage.parameters)
        settings.update({BLEND.name: BLEND.default, BLEND_MODE.name: BLEND_MODE.default})
        return replace(stage, parameters=tuple(settings.items()))

    def neutral_settings(self, x, y):
        if self._baseline is None:
            raise RetouchingError("PREVIEW_INPUT_REQUIRED", "Render the stage preview before picking a neutral.")
        return sample_neutral(self._baseline[1], x, y)


def _display(rgb, limit, *, histogram=False):
    from PIL.Image import Resampling

    rgb.thumbnail((limit, limit), Resampling.LANCZOS)
    return DisplayImage(rgb.width, rgb.height, rgb.tobytes(),
                        histogram=tuple(rgb.histogram()) if histogram else ())


def _full_display(rgb, *, histogram=False):
    full = DisplayImage(rgb.width, rgb.height, rgb.tobytes(),
                        histogram=tuple(rgb.histogram()) if histogram else ())
    if max(rgb.size) <= OVERVIEW_SIZE:
        return full
    return replace(full, overview=_display(rgb, OVERVIEW_SIZE))


def _foreground_overlay(display, foreground):
    from PIL import Image

    size = (display.width, display.height)
    opacity = foreground.labels.replace(b"\x01", b"\x70")
    with (Image.frombytes("RGB", size, display.rgb) as image,
          Image.frombytes("L", (foreground.width, foreground.height), opacity) as labels,
          labels.resize(size, Image.Resampling.NEAREST) as matte):
        image.paste((0, 224, 160), mask=matte)
        return _full_display(image)


def _check_source(image):
    if image.header is None:
        raise RetouchingError("INPUT_HEADER_INVALID", image.issue or "Re-index a readable photo.")
    try:
        if current_file_stamp(image.path) == image.stamp:
            return
    except OSError as exc:
        raise RetouchingError("SOURCE_CHANGED", "Cannot reopen the indexed photo. Scan the sources again.") from exc
    raise RetouchingError("SOURCE_CHANGED", "The indexed photo changed. Scan the sources again.")


def _skin_overlay(display, mask):
    from PIL import Image

    with Image.frombytes("RGB", (display.width, display.height), display.rgb) as image:
        for label, color in ((1, (0, 224, 160)), (2, (232, 100, 255))):
            for start, stop, strip in matte_strips(mask, image.size, (label,)):
                with strip.point(lambda x: round(x * .48)) as opacity:
                    image.paste(color, (0, start, image.width, stop), opacity)
        return _full_display(image)


def _affected_overlay(display, before, after):
    import numpy as np
    from PIL import Image

    if before is after:
        return display
    with Image.frombytes("RGB", (display.width, display.height), display.rgb) as image:
        for top in range(0, display.height, 64):
            bottom = min(top + 64, display.height)
            changed = np.any(before[top:bottom] != after[top:bottom], axis=2)
            with Image.fromarray(changed.astype(np.uint8) * 144) as opacity:
                image.paste((255, 64, 144), (0, top, display.width, bottom), opacity)
        return _full_display(image)


def _pixel_difference(before, after):
    import numpy as np
    from PIL import Image

    height, width, _ = before.shape
    with Image.new("RGB", (width, height)) as image:
        if before is not after:
            for top in range(0, height, 64):
                rows = slice(top, top + 64)
                delta = np.abs(after[rows] - before[rows])
                with Image.fromarray(encode_srgb_strip(delta)) as strip:
                    image.paste(strip, (0, top))
        return _full_display(image)


def _face_overlay(display, regions):
    from PIL import Image, ImageDraw

    if not regions:
        return display
    with Image.frombytes("RGB", (display.width, display.height), display.rgb) as image:
        draw = ImageDraw.Draw(image)
        width = max(1, max(image.size) // 600)
        for region in regions:
            draw.rectangle((region.left, region.top, region.right - 1, region.bottom - 1),
                           outline=(0, 224, 160), width=width)
        return _full_display(image)


class PreviewService:
    def __init__(self, root, editor, diagnostics):
        self.root, self.editor, self.diagnostics = root, editor, diagnostics

    def _source_display(self, image, runtime, limit=None):
        _check_source(image)
        with read_srgb_source(image.path, source_id=image.image_id, runtime=runtime, draft_size=limit) as (
                rgb, _, _, _):
            display = _full_display(rgb) if limit is None else _display(rgb, limit, histogram=True)
        _check_source(image)
        return display

    def thumbnail(self, image: IndexedImage) -> DisplayImage:
        log = ImageDiagnostics(self.diagnostics)
        runtime = JpegRuntime(log, image.image_id)
        try:
            # One scan supplies every display size, including a later switch to Large.
            return self._source_display(image, runtime, THUMBNAIL_SIZE)
        except Exception as exc:
            runtime.emit("THUMBNAIL_FAILED", "Cannot display the source thumbnail. Inspect the photo or scan again.",
                         level="WARNING", exc_info=not log.traced_error, source_path=image.path)
            raise RetouchingError("THUMBNAIL_FAILED", "Cannot display this photo.") from exc

    def stage_comparison(self, index, image_id, stage_id, *, through_stage):
        return StageComparison(partial(self.picture, index, image_id, stage_id=stage_id,
                                       through_stage=through_stage))

    def exported_pair(self, job_id, item, output, receipt, request_id):
        """Compare decoded files against the frozen input and output hashes inside the open batch."""
        from PIL import Image

        log = ImageDiagnostics(self.diagnostics)
        runtime = JpegRuntime(log, item.image_id, job_id, preview_request_id=request_id)
        def display(path, stamp, expected):
            if current_file_stamp(path) != stamp:
                raise RetouchingError("PREVIEW_FILE_CHANGED", f"Cannot compare a changed file. Check {path}.")
            state = decode_source(path, source_id=item.image_id, runtime=runtime, expected_sha256=expected)
            if current_file_stamp(path) != stamp:
                raise RetouchingError("PREVIEW_FILE_CHANGED", f"File changed while reading {path}.")
            return _full_display(Image.fromarray(encode_rgb_samples(state)))
        try:
            original = display(item.path, item.stamp, item.sha256)
            result = display(output, receipt.stamp, receipt.sha256)
            return PicturePreview(request_id, f"Verified export · {output.name}", original, result,
                                  result_caption="Verified export")
        except Exception as exc:
            runtime.emit("EXPORT_COMPARISON_FAILED", "Could not compare the original and the verified export.",
                         level="ERROR", exc_info=not log.traced_error, output_path=output)
            if isinstance(exc, RetouchingError):
                raise
            raise RetouchingError("EXPORT_COMPARISON_FAILED", f"Cannot open {output}. Check access and diagnostics.") from exc

    def picture(self, index: SourceIndex, image_id, request_id, *, process=False, stage_id=None,
                through_stage=False, parameters=None, _comparison=None, resize_approvals=(),
                on_pipeline_progress=None, progress=None, mode=StagePreviewMode.RESULT,
                show_affected_areas=False) -> PicturePreview:
        """Display the original, run the enabled pipeline, or compare a selected stage in memory."""
        log = _PreviewDiagnostics(self.diagnostics, stage_id)
        runtime = JpegRuntime(log, image_id, preview_request_id=request_id)
        image = next((item for item in index.images if item.image_id == image_id), None)
        try:
            if image is None:
                raise RetouchingError("PREVIEW_SELECTION_INVALID", "Select a photo from the current index.")
            if mode not in StagePreviewMode:
                raise RetouchingError("PREVIEW_MODE_INVALID", "Choose a supported stage preview mode.")
            if show_affected_areas:
                if mode == StagePreviewMode.DIFFERENCE:
                    raise RetouchingError("PREVIEW_MODE_INVALID", "Choose a single stage preview mode.")
                mode = StagePreviewMode.AFFECTED
            if stage_id is None and (through_stage or parameters is not None or mode != StagePreviewMode.RESULT):
                raise RetouchingError("PREVIEW_STAGE_REQUIRED", "Select a stage to preview with these settings.")
            if not process and stage_id is None:
                original = self._source_display(image, runtime)
                return PicturePreview(request_id, f"Original · {image.path.name}", original)
            title, stages = self._stages(stage_id, through_stage, parameters)
            if mode != StagePreviewMode.RESULT and not self.editor.registry.descriptor(
                    stages[-1].operation, stages[-1].operation_version).changes_pixels:
                raise RetouchingError("PREVIEW_STAGE_REQUIRED", "Select a stage that changes pixels.")
            lock = runner_lock(self.root) if any(stage.model_ref is not None for stage in stages) else nullcontext()
            if progress is None:
                progress = PreviewProgress()
            progress.check_cancelled()
            with lock:
                result = self._render(image, stages, runtime, title, stage_id, through_stage, _comparison,
                                      resize_approvals, on_pipeline_progress if stage_id is None else None,
                                      mode, progress)
                progress.check_cancelled()
                return result
        except PreviewCancelled as exc:
            if log.active_stage is not None:
                log.active_stage.emit(exc.code, str(exc))
            else:
                runtime.emit(exc.code, str(exc), stage_instance_id=stage_id)
            raise
        except ResizeApprovalRequired:
            raise
        except Exception as exc:
            code = exc.code if isinstance(exc, RetouchingError) else "PREVIEW_FAILED"
            message = str(exc) if isinstance(exc, RetouchingError) else "Cannot produce the preview. Check local diagnostics."
            runtime.emit(code, message, level="ERROR", exc_info=not log.traced_error, index_id=index.index_id,
                         source_path=image.path if image else None, stage_instance_id=log.failed_stage or stage_id)
            if isinstance(exc, RetouchingError):
                raise
            raise RetouchingError(code, message) from exc
        finally:
            log.active_stage = None
            if progress is not None:
                progress.original = None

    def _render(self, image, stages, runtime, title, stage_id, through_stage, comparison, resize_approvals,
                on_pipeline_progress, mode, progress):
        from PIL import Image

        prefix, remaining = (stages[:-1], stages[-1:]) if through_stage else ((), stages)
        assets = tuple(self.editor.catalog.manifest(stage.model_ref) for stage in stages if stage.model_ref)
        baseline_key = (image.image_id, image.path, image.stamp, self.editor.backend, self.editor.pytorch_backend,
                        self.editor.checkpoints, prefix, assets, tuple(resize_approvals))
        _check_source(image)
        baseline = comparison._baseline if comparison is not None else None
        if baseline is not None and baseline[0] == baseline_key:
            _, state, original, messages = baseline
            runtime.diagnostics.stage_messages.update(dict.fromkeys(messages))
        else:
            if comparison is not None:
                comparison.clear()
                baseline = None
            if on_pipeline_progress:
                on_pipeline_progress("Loading photo…")
            state = decode_source(image.path, source_id=image.image_id, runtime=runtime)
            progress.check_cancelled()
            _check_source(image)
            for stage in prefix:
                state = self._process_stage(state, stage, runtime, resize_approvals, progress)
            histogram = stage_id is not None and self.editor.registry.descriptor(
                stages[-1].operation, stages[-1].operation_version).input_histogram
            original = _full_display(Image.fromarray(encode_rgb_samples(state)), histogram=histogram)
            if comparison is not None:
                comparison._baseline = (baseline_key, state, original, tuple(runtime.diagnostics.stage_messages))
        if comparison is not None:
            progress.original = original
        initial_revision = state.pixel_revision
        stage_input = state.pixels if mode != StagePreviewMode.RESULT else None
        log = runtime.diagnostics
        input_bytes = state.pixels.nbytes
        # For a pixel-only model keep its normal, full-strength output in the single
        # result slot. Live blend changes then need only the executor's strip arithmetic.
        reblend = None
        if comparison is not None and 2 * input_bytes <= COMPARISON_PIXEL_BUDGET:
            selected, = remaining
            descriptor = self.editor.registry.descriptor(selected.operation, selected.operation_version)
            model_output = comparison.model_output(selected, descriptor)
            if model_output is not None:
                reblend = selected
                remaining = (model_output,)
        result_key = baseline_key, remaining
        if comparison is not None and comparison._blended is not None and comparison._blended[0] == result_key:
            _, state, log.result_caption, log.stage_warning, messages = comparison._blended
            log.stage_messages.update(dict.fromkeys(messages))
        else:
            if comparison is not None:
                comparison._blended = None
            for number, stage in enumerate(remaining, 1):
                if on_pipeline_progress:
                    descriptor = self.editor.registry.descriptor(stage.operation, stage.operation_version)
                    on_pipeline_progress(f"Stage {number} of {len(remaining)} · {descriptor.title}")
                state = self._process_stage(state, stage, runtime, resize_approvals, progress)
            if comparison is not None and input_bytes + state.pixels.nbytes <= COMPARISON_PIXEL_BUDGET:
                comparison._blended = (result_key, state, log.result_caption, log.stage_warning,
                                       tuple(log.stage_messages))
        if reblend is not None:
            state = blend_stage_result(comparison._baseline[1], state, reblend, ())
        progress.check_cancelled()
        if on_pipeline_progress:
            on_pipeline_progress("Preparing comparison…")
        _check_source(image)
        caption = runtime.diagnostics.result_caption
        if mode == StagePreviewMode.DIFFERENCE:
            result = _pixel_difference(stage_input, state.pixels)
            caption = "Pixel difference · absolute change per RGB channel"
        elif mode == StagePreviewMode.AFFECTED:
            result = _affected_overlay(original, stage_input, state.pixels)
            caption = "Affected pixels · shown in pink"
        else:
            result = (original if state.pixel_revision == initial_revision else
                      _full_display(Image.fromarray(encode_rgb_samples(state))))
            skin = state.entry(EXPOSED_SKIN.key)
            if skin is not None and skin.producer_id == stage_id:
                result = _skin_overlay(result, skin.value)
                caption = "Exposed skin · body in green · face in magenta"
            foreground = state.entry(PERSON_FOREGROUND.key)
            if foreground is not None and foreground.producer_id == stage_id:
                result = _foreground_overlay(result, foreground.value)
                caption = "Detected person foreground"
            faces = state.entry(FACE_REGIONS.key)
            if faces is not None and faces.producer_id == stage_id:
                result = _face_overlay(result, faces.value.regions)
                caption = f"Detected faces · {len(faces.value.regions)}"
            protection = state.entry(FACIAL_FEATURES.key)
            if protection is not None and protection.producer_id == stage_id:
                with (Image.frombytes("RGB", (result.width, result.height), result.rgb) as overlay,
                      Image.new("L", overlay.size) as matte):
                    paint_protection(matte, protection.value, 144)
                    overlay.paste((255, 156, 0), mask=matte)
                    result = _full_display(overlay)
                caption = "Protected facial features · amber · uncertain faces shown as full boxes"
        titles = {stage.id: self.editor.registry.descriptor(stage.operation, stage.operation_version).title
                  for stage in stages}
        warnings = tuple((key, titles[key], message) for key, message in runtime.diagnostics.stage_messages if key in titles)
        return PicturePreview(runtime.preview_request_id, f"{title} · {image.path.name}", original, result,
                              state.context, caption, runtime.diagnostics.stage_warning, warnings)

    def _process_stage(self, state, stage, runtime, resize_approvals, progress):
        backend = self.editor.stage_backend(stage)
        title = self.editor.registry.descriptor(stage.operation, stage.operation_version).title
        stage_runtime = StageRuntime(runtime.diagnostics, backend, self.editor.checkpoints,
                                     None, stage, runtime.image_id, preview_request_id=runtime.preview_request_id,
                                     resize_approved=stage.id in resize_approvals, onnx_backend=self.editor.backend)
        runtime.diagnostics.active_stage = stage_runtime
        progress.check_cancelled()
        tracked = replace(stage_runtime, on_tile_progress=progress.tile_reporter(stage_runtime, title))
        try:
            with StageSession(self.editor.registry, self.editor.catalog, tracked) as session:
                progress.check_cancelled()
                result = session.process(state, image_id=runtime.image_id)
                progress.check_cancelled()
                return result
        finally:
            progress.tiles = None

    def _stages(self, stage_id, through_stage, parameters):
        editor = self.editor
        if stage_id is None:
            reviewed = editor.status.definition
            pipeline = editor.preflight(write_unchanged=False)
            if pipeline != reviewed:
                raise RetouchingError("PREVIEW_PIPELINE_CHANGED",
                                      "Operation availability changed. Review the pipeline cards and preview again.")
            return pipeline.name, tuple(stage for stage in editor.resolve_scaling(pipeline).stages if stage.enabled)

        reviewed = editor.status.definition
        status = editor.refresh_availability()
        position = next((i for i, item in enumerate(status.stages) if item.stage.id == stage_id), None)
        if position is None:
            raise RetouchingError("STAGE_UNKNOWN", "Select an operation in the current pipeline.")
        selected = status.stages[position]
        if selected.issues:
            raise RetouchingError("STAGE_UNAVAILABLE", "Resolve the model or backend error on the operation card.")
        prefix = status.definition.stages[:position] if through_stage else ()
        if through_stage and prefix != reviewed.stages[:position]:
            raise RetouchingError("PREVIEW_PIPELINE_CHANGED",
                                  "Upstream operation availability changed. Review the pipeline cards and preview again.")
        preview = replace(status.definition, stages=tuple(s for s in prefix if s.enabled)
                          + (replace(selected.stage, enabled=True),))
        if parameters is not None:
            data = preview.to_json()
            data["stages"][-1]["parameters"] = {**dict(selected.stage.parameters), **parameters}
            preview = parse_pipeline(data, editor.registry)
        checked = validate_pipeline(preview, editor.registry, editor.catalog, editor.checkpoints, editor.backend,
                                    editor.pytorch_backend, edit=True)
        unavailable = next((item for item in checked.stages if item.issues), None)
        if unavailable:
            raise RetouchingError("STAGE_UNAVAILABLE", f"Resolve the model or backend error for {unavailable.stage.id}.")
        if not checked.executable:
            dependency = next(item.dependency_errors[0] for item in checked.stages if item.dependency_errors)
            hint = "Enable or reorder the required producer." if through_stage else "Use Preview in pipeline with the required producer."
            raise RetouchingError("PREVIEW_CONTEXT_REQUIRED", f"{dependency.rstrip('.')}. {hint}")
        return selected.title, editor.resolve_scaling(checked.definition).stages
