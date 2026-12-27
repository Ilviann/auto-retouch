"""Input geometry and compositing for the Alibaba skin-retouching adapter."""

from dataclasses import dataclass, replace
from functools import partial

from ..config import ScalingSettings
from ..errors import ResizeApprovalRequired, RetouchingError
from ..imaging.scaling import fit_longest_side, resize_rgb
from ..pipeline.assets import ModelFile, ModelManifest
from ..pipeline.definition import BooleanParameter, MaskTargetParameter, OperationDescriptor, Parameter, ResizeLimit, SCALING_PARAMETERS
from ..pipeline.image_state import EXPOSED_SKIN, FACE_REGIONS, FaceRegion, ImageState
from ..imaging.skin_matte import blend_skin
from .base import TileCounter
from .scale_graph import StageScaler

MAX_INPUT_SIDE = 5000
DOWNLOAD = ("https://www.modelscope.ai/models/iic/cv_unet_skin_retouching_torch/resolve/"
            "16c8351a01c90746eb702e6e6c1e6a28d0e5ff74")
MODEL = ModelManifest(
    "alibaba-skin-retouching", "16c8351a01c90746eb702e6e6c1e6a28d0e5ff74",
    (ModelFile("alibaba-skin-retouching/16c8351a/pytorch_model.pt",
               "760d0c0b95c4e0a692165677fe2b82dbdf8fbbd4a3780ca966599c627b082993",
               f"{DOWNLOAD}/pytorch_model.pt", 53_646_276),
     ModelFile("alibaba-skin-retouching/16c8351a/joint_20210926.pth",
               "c9e1388b19d9334c90db08308c86de208f535920ee381ae8a9cb63484a78351a",
               f"{DOWNLOAD}/joint_20210926.pth", 227_618_450)),
    ("cpu", "cuda"), "https://www.modelscope.ai/models/iic/cv_unet_skin_retouching_torch",
    "Publisher model repository license: Apache License 2.0. "
    "https://www.modelscope.ai/models/iic/cv_unet_skin_retouching_torch/resolve/master/README.md",
    commercial_use_confirmed=True)
DESCRIPTOR = OperationDescriptor("retouch.alibaba_skin", 1, "Alibaba skin retouching",
    parameters=(Parameter("strength", "Strength", 1, 0, 1),
                BooleanParameter("use_face_rects", "Use face rects from context", True, FACE_REGIONS.key),
                *SCALING_PARAMETERS),
    optional=(FACE_REGIONS,), changes_pixels=True,
    model_refs=(MODEL.ref,), backends=MODEL.backends, inference_runtime="pytorch",
    resize_limit=ResizeLimit(MAX_INPUT_SIDE, bypass_if_zero="strength"))

SMOOTHING_MODEL = replace(MODEL, ref="alibaba-skin-tone-smoothing", files=(MODEL.files[0],))
BLEMISH_MODEL = replace(MODEL, ref="alibaba-blemish-cleanup", files=(MODEL.files[1],))
PRESERVE_DETAIL = BooleanParameter(
    "preserve_detail", "Preserve fine detail when resizing", False,
    help_text=f"For inputs over {MAX_INPUT_SIDE:,} pixels on the longest side, enlarge only the correction. "
              "This keeps original texture but can also retain small blemishes.")
SMOOTHING = replace(DESCRIPTOR, operation="retouch.alibaba_skin_tone_smoothing",
                    parameters=(*DESCRIPTOR.parameters, PRESERVE_DETAIL, MaskTargetParameter(
                        "use_exposed_skin", "Target exposed skin", False, mask=EXPOSED_SKIN)),
                    title="Skin tone smoothing (Alibaba)", model_refs=(SMOOTHING_MODEL.ref,),
    description="Smooth variations in skin tone using face rectangles, the skin mask or the full image.")
BLEMISH = replace(DESCRIPTOR, operation="retouch.alibaba_blemish_cleanup",
                  parameters=(*DESCRIPTOR.parameters, PRESERVE_DETAIL),
                  title="Blemish cleanup (Alibaba)", model_refs=(BLEMISH_MODEL.ref,),
                  speed_note="Can be slow on CPU when cleaning the whole photo or many faces.",
    description="Clean up local blemishes on detected faces or the full image.")


@dataclass(frozen=True)
class FaceCrop:
    """Half-open bounds in the current oriented image, with optional crop-sized boolean mask."""

    left: int
    top: int
    right: int
    bottom: int
    mask: object | None = None
    mask_image_size: tuple[int, int] | None = None

    @classmethod
    def from_mask(cls, mask):
        """Find tight bounds for one upstream face mask in oriented-image coordinates."""
        import numpy as np

        if not isinstance(mask, np.ndarray) or mask.dtype != np.bool_ or mask.ndim != 2:
            raise RetouchingError("FACE_REGION_INVALID", "Expected a two-dimensional boolean face mask.")
        rows = np.flatnonzero(mask.any(axis=1))
        cols = np.flatnonzero(mask.any(axis=0))
        if not len(rows):
            raise RetouchingError("FACE_REGION_INVALID", "A per-face mask must contain face pixels.")
        left, right = int(cols[0]), int(cols[-1]) + 1
        top, bottom = int(rows[0]), int(rows[-1]) + 1
        return cls(left, top, right, bottom, mask[top:bottom, left:right], mask.shape[::-1])

    @property
    def size(self):
        return self.right - self.left, self.bottom - self.top

    @property
    def processing_size(self):
        return fit_longest_side(self.size, MAX_INPUT_SIDE)

    def validate(self, width, height):
        import numpy as np

        if (any(type(v) is not int for v in (self.left, self.top, self.right, self.bottom))
                or not 0 <= self.left < self.right <= width or not 0 <= self.top < self.bottom <= height):
            raise RetouchingError("FACE_REGION_INVALID", "Face bounds must fall inside the current oriented image.")
        if isinstance(self.mask, FaceRegion):
            if (self.left, self.top, self.right, self.bottom) != (
                    self.mask.left, self.mask.top, self.mask.right, self.mask.bottom):
                raise RetouchingError("FACE_REGION_INVALID", "Face mask belongs to a different rectangle.")
        elif self.mask is not None and (not isinstance(self.mask, np.ndarray) or self.mask.dtype != np.bool_
                                      or self.mask.shape != self.size[::-1]
                                      or self.mask_image_size is not None and self.mask_image_size != (width, height)):
            raise RetouchingError("FACE_REGION_INVALID", "Supply a boolean face mask aligned to its crop.")


def retouch_regions(pixels, face_crops, *, resize_approved, infer, emit, stage_id=None,
                   title=DESCRIPTOR.title, preserve_detail=False, methods=ScalingSettings(), resize=None):
    """Run a linear-RGB crop processor against full resolution or validated upstream regions.

    The caller owns the model and supplies the stage-scoped approval and diagnostic emitter.
    All regions are checked before inference, so retrying with approval repeats no partial edits.
    """
    import numpy as np

    if resize is None:
        resize = partial(resize_rgb, methods=methods)
    height, width = pixels.shape[:2]
    crops = (FaceCrop(0, 0, width, height),) if face_crops is None else tuple(face_crops)
    if not crops:
        emit("RETOUCH_NO_FACES", "The upstream stage found no faces.", level="WARNING")
        return pixels
    for crop in crops:
        crop.validate(width, height)
    for index, crop in enumerate(crops):
        if crop.processing_size != crop.size:
            details = dict(region_index=index, input_size=crop.size, processing_size=crop.processing_size,
                           preserve_detail=preserve_detail)
            message = (f"{title}: resize {crop.size[0]} × {crop.size[1]} to {crop.processing_size[0]} × "
                       f"{crop.processing_size[1]} for retouching and restore the original dimensions. "
                       "Fine detail may be lost.")
            if resize_approved is not True:
                emit("RETOUCH_RESIZE_APPROVAL_REQUIRED", message, level="WARNING", **details)
                raise ResizeApprovalRequired(stage_id, message)
            emit("RETOUCH_RESIZE_APPROVED", message, level="WARNING", **details)

    output = pixels.copy() if face_crops is not None else None
    for crop in crops:
        area = (slice(crop.top, crop.bottom), slice(crop.left, crop.right))
        source = pixels[area]
        reduced = crop.processing_size != crop.size
        model_input = resize(source, crop.processing_size) if reduced else source
        edited = infer(model_input)
        if not isinstance(edited, np.ndarray) or edited.shape != model_input.shape or edited.dtype != np.float32:
            raise RetouchingError("AI_MODEL_CONTRACT_INVALID", "Expected a float32 RGB result matching the input crop.")
        for row in range(0, edited.shape[0], 64):
            strip = edited[row:row + 64]
            if not np.isfinite(strip).all() or strip.min() < 0 or strip.max() > 1:
                raise RetouchingError("AI_MODEL_CONTRACT_INVALID", "Retouching returned invalid RGB samples.")
        if reduced:
            if preserve_detail:
                # The reduced input is owned by this crop. Reuse it for signed linear RGB changes.
                np.subtract(edited, model_input, out=model_input)
                edited = resize(model_input, crop.size, signed=True)
                np.add(edited, source, out=edited)
                np.clip(edited, 0, 1, out=edited)
            else:
                edited = resize(edited, crop.size)
        if output is None:
            return edited
        if crop.mask is None:
            output[area] = edited
        elif isinstance(crop.mask, FaceRegion):
            region = crop.mask
            mask = np.unpackbits(np.frombuffer(region.mask, dtype=np.uint8),
                                 count=region.mask_width * region.mask_height).reshape(region.mask_height, region.mask_width)
            width, height = crop.size
            xs = (2 * np.arange(width) + 1) * region.mask_width // (2 * width)
            for row in range(0, height, 64):
                rows = slice(row, min(row + 64, height))
                ys = (2 * np.arange(rows.start, rows.stop) + 1) * region.mask_height // (2 * height)
                np.copyto(output[area][rows], edited[rows], where=mask[ys[:, None], xs].astype(bool)[:, :, None])
        else:
            np.copyto(output[area], edited, where=crop.mask[:, :, None])
        del model_input, edited
    return output


class AlibabaSkin:
    def __init__(self, stage, descriptor=DESCRIPTOR, model=MODEL):
        self.descriptor = descriptor
        self.model = model
        self.strength = stage.parameter("strength")
        self.use_face_rects = stage.parameter("use_face_rects")
        self.mask_target = descriptor.selected_mask(stage)
        self.preserve_detail = stage.portable_parameters().get("preserve_detail", False)
        self.scaler = StageScaler(stage)
        self.networks = None

    def prepare(self, runtime):
        from .alibaba_inference import SkinNetworks
        self.runtime = runtime
        if self.strength:
            try:
                self.networks = SkinNetworks(
                    device=runtime.backend,
                    generator_file=runtime.checkpoints / SMOOTHING_MODEL.files[0].relative_path
                    if SMOOTHING_MODEL.files[0] in self.model.files else None,
                    joint_file=runtime.checkpoints / BLEMISH_MODEL.files[0].relative_path
                    if BLEMISH_MODEL.files[0] in self.model.files else None)
            except Exception as exc:
                raise RetouchingError("AI_SESSION_FAILED",
                                      f"Could not load {self.descriptor.title} on PyTorch {runtime.backend.upper()}. "
                                      "Check the model files, selected device and technical details.") from exc
            runtime.emit("AI_SESSION_READY", f"Loaded {self.descriptor.title} on PyTorch {runtime.backend.upper()}.",
                         model_version=self.model.version, precision="float32")

    def process(self, state):
        if not self.strength:
            return state
        mask = state.entry(self.mask_target.key).value if self.mask_target is not None else None
        if mask is not None and not any(mask.labels):
            self.runtime.emit("RETOUCH_NO_EXPOSED_SKIN", "Smoothing skipped because the exposed skin mask is empty.",
                              level="WARNING")
            return state
        entry = state.entry(FACE_REGIONS.key) if self.use_face_rects and mask is None else None
        crops = None if entry is None else tuple(
            FaceCrop(r.left, r.top, r.right, r.bottom, r if r.mask else None) for r in entry.value.regions)
        target = "exposed_skin" if mask is not None else "whole_image"
        self.runtime.emit("RETOUCH_TARGET_SELECTED", "Selected the input for skin retouching.",
                          target="face_regions" if crops is not None else target,
                          use_face_rects=self.use_face_rects and mask is None, region_count=1 if crops is None else len(crops))
        counter = None

        def infer(rgb):
            nonlocal counter
            # Start after crop validation and resize consent, before the first detector call.
            if counter is None and self.runtime.on_tile_progress and BLEMISH_MODEL.files[0] in self.model.files:
                from .alibaba_inference import repair_tile_count
                sizes = (crop.processing_size for crop in crops) if crops else (rgb.shape[1::-1],)
                counter = TileCounter(sum(repair_tile_count(*size) for size in sizes), self.runtime.on_tile_progress)
            return self.networks.apply(rgb, self.scaler.methods, self.strength, counter)

        try:
            pixels = retouch_regions(state.pixels, crops, resize=partial(self.scaler.resize, self.runtime),
                                     preserve_detail=self.preserve_detail,
                                     resize_approved=self.runtime.resize_approved,
                                     infer=infer,
                                     emit=self.runtime.emit, stage_id=self.runtime.stage.id, title=self.descriptor.title)
            if mask is not None:
                pixels = blend_skin(state.pixels, pixels, mask)
        except RetouchingError:
            raise
        except Exception as exc:
            raise RetouchingError("AI_INFERENCE_FAILED", f"{self.descriptor.title} failed on PyTorch {self.runtime.backend.upper()}. "
                                  "Inspect the stage diagnostics and available memory.") from exc
        if pixels is state.pixels:
            return state
        return ImageState.from_pixels(pixels, state.metadata, pixel_revision=state.pixel_revision + 1,
                                      geometry_revision=state.geometry_revision)

    def release(self):
        self.scaler.release()
        release_cuda = self.networks is not None and self.runtime.backend == "cuda"
        self.networks = None
        self.runtime = None
        if release_cuda:
            import torch
            # Hand unused VRAM back to other runtimes between stage passes.
            torch.cuda.empty_cache()
