"""Separate full-resolution single-image deblurring stages sharing RGB tile handling."""

from ..errors import RetouchingError
from ..pipeline.assets import ModelFile, ModelManifest
from ..pipeline.definition import OperationDescriptor, Parameter
from ..pipeline.image_state import ImageState
from .base import TileCounter
from .onnx_session import open_session


def _restormer(task, filename, digest):
    return ModelManifest(
        f"restormer-{task}", "v1.0",
        (ModelFile(f"restormer/v1.0/{filename}", digest,
                   f"https://github.com/swz30/Restormer/releases/download/v1.0/{filename}", 104_700_429),),
        ("cpu", "cuda"), "https://github.com/swz30/Restormer/releases/tag/v1.0",
        "Use for personal photos only. The v1.0 license allows personal use. Commercial rights for these "
        "weights remain unconfirmed after the code license changed to MIT. "
        "https://github.com/swz30/Restormer/blob/v1.0/LICENSE.md",
        commercial_use_confirmed=False)


DEFOCUS_MODEL = _restormer("defocus", "single_image_defocus_deblurring.pth",
                           "7dce451f33f8f5e0faf7c4e3996e5dcc1bd425ecd1ada99b0f9750e490fd4c9e")
MOTION_MODEL = _restormer("motion", "motion_deblurring.pth",
                          "194e38fb5b607c9dc5a5b3e08e65b2e79ee2bf0ef5048e0612f6b2ff2f79da31")
NAFNET_MODEL = ModelManifest(
    "opencv-nafnet-reds", "2025may",
    (ModelFile("nafnet/deblurring_nafnet_2025may.onnx",
               "07263f416febecce10193dd648e950b22e397cf521eedab1a114ef77b2bc9587",
               "https://huggingface.co/opencv/deblurring_nafnet/resolve/"
               "f1f255116cdb628a311d2b5749871189a4639d84/deblurring_nafnet_2025may.onnx", 91_736_251),),
    ("cpu", "directml", "cuda"), "https://huggingface.co/opencv/deblurring_nafnet",
    "OpenCV licenses all files including its NAFNet REDS ONNX model under MIT. "
    "https://huggingface.co/opencv/deblurring_nafnet#license",
    commercial_use_confirmed=True)

RESTORMER_SPEED = "Slow on large photos. Full-resolution previews can take many minutes on CPU."

DEFOCUS = OperationDescriptor(
    "retouch.deblur_restormer_defocus", 1, "Deblur missed focus (Restormer)",
    changes_pixels=True, model_refs=(DEFOCUS_MODEL.ref,), backends=DEFOCUS_MODEL.backends,
    inference_runtime="pytorch", speed_note=RESTORMER_SPEED,
    description="Reduce missed focus in a single photo. Check eyes and intentionally soft backgrounds at 100%.")
MOTION = OperationDescriptor(
    "retouch.deblur_restormer_motion", 1, "Deblur motion (Restormer)",
    changes_pixels=True, model_refs=(MOTION_MODEL.ref,), backends=MOTION_MODEL.backends,
    inference_runtime="pytorch", speed_note=RESTORMER_SPEED,
    description="Reduce streaks from camera shake or moving subjects. Check fine edges at 100%.")
NAFNET = OperationDescriptor(
    "retouch.deblur_nafnet_reds", 1, "Deblur motion (NAFNet REDS)",
    parameters=(Parameter("guide_sigma", "Guide smoothing (px)", .8, 0, 1.5),),
    changes_pixels=True, model_refs=(NAFNET_MODEL.ref,), backends=NAFNET_MODEL.backends,
    speed_note="Slow on large photos. The model processes overlapping tiles at full resolution.",
    description="Reduce motion blur. Guide smoothing limits sensitivity to noise while preserving the original "
                "detail underneath the correction. Set it to zero for direct model output.")

# The OpenCV graph's local pooling needs a large enough field even for small photos.
# 384 is divisible by both networks' strides and keeps DirectML shapes fixed.
SIDE = 384
OVERLAP = 96


def _axis(length, *, fixed):
    """Tile positions and complementary smooth weights on the shared pixel grid."""
    import numpy as np

    size = SIDE if fixed else min(SIDE, (length + 7) // 8 * 8)
    stride = SIDE - OVERLAP
    fade = np.linspace(0, 1, OVERLAP, dtype=np.float32)
    fade = fade * fade * (3 - 2 * fade)
    start = 0
    while True:
        valid = min(length - start, size)
        weight = np.ones(valid, np.float32)
        if start:
            weight[:OVERLAP] = fade
        if start + valid < length:
            weight[-OVERLAP:] = 1 - fade
        yield start, size, weight
        if start + valid == length:
            break
        start += stride


def _guide(rgb, sigma):
    """Smooth only the model input. Small separable kernels keep the guide at native resolution."""
    import numpy as np

    if not sigma:
        return rgb
    radius = int(np.ceil(3 * sigma))
    taps = np.exp(-.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
    weights = (taps / taps.sum()).astype(np.float32)
    for _ in range(2):
        padded = np.pad(rgb, ((radius, radius), (0, 0), (0, 0)), mode="reflect")
        result = np.zeros_like(rgb)
        for i, weight in enumerate(weights):
            result += padded[i:i + len(rgb)] * weight
        rgb = result.swapaxes(0, 1)
    return rgb


def _tiles(pixels, infer, *, nafnet, guide_sigma=0, progress=None):
    import numpy as np

    rows = tuple(_axis(len(pixels), fixed=nafnet))
    columns = tuple(_axis(pixels.shape[1], fixed=nafnet))
    counter = TileCounter(len(rows) * len(columns), progress)
    output = np.zeros_like(pixels)
    for y, h, wy in rows:
        for x, w, wx in columns:
            region = (slice(y, y + len(wy)), slice(x, x + len(wx)))
            # Use real neighbors to fill the final tile. Only images smaller than the
            # model input need reflection. Keep the same overlap and discard extra context.
            top = max(0, y + len(wy) - h)
            left = max(0, x + len(wx) - w)
            source = pixels[top:top + h, left:left + w]
            rgb = np.where(source <= .0031308, source * 12.92, 1.055 * source ** (1 / 2.4) - .055)
            if rgb.shape[:2] != (h, w):
                rgb = np.pad(rgb, ((0, h - len(rgb)), (0, w - rgb.shape[1]), (0, 0)), mode="reflect")
            guide = _guide(rgb, guide_sigma)
            tensor = np.ascontiguousarray(guide.transpose(2, 0, 1)[None])
            result = infer(tensor)
            if (result.shape != tensor.shape or result.dtype != np.float32 or not np.isfinite(result).all()
                    or (not nafnet and (result.min() < -4 or result.max() > 5))):
                raise RetouchingError("AI_MODEL_CONTRACT_INVALID",
                                      f"Invalid deblur tile at ({x}, {y}). Check the model revision and device driver.")
            encoded = result[0].transpose(1, 2, 0)
            if nafnet:
                # The REDS graph can amplify high-frequency noise by orders of magnitude.
                # Refuse a corrupt tile before clipping could disguise it as valid RGB.
                delta = encoded - guide
                magnitude = np.abs(delta)
                if magnitude.max() > 1.25 or magnitude.mean() > .15:
                    raise RetouchingError("AI_MODEL_CONTRACT_INVALID",
                                          f"Unstable NAFNet correction at ({x}, {y}). Increase guide smoothing "
                                          "or disable this stage for this image.")
                if guide_sigma:
                    encoded = rgb + delta
            dy, dx = y - top, x - left
            encoded = encoded[dy:dy + len(wy), dx:dx + len(wx)].clip(0, 1)
            linear = np.where(encoded <= .04045, encoded / 12.92, ((encoded + .055) / 1.055) ** 2.4)
            output[region] += linear * (wy[:, None] * wx)[..., None]
            counter.advance()
    return output.clip(0, 1, out=output)


class NeuralDeblur:
    def __init__(self, stage, *, model):
        self.model = model
        self.guide_sigma = stage.parameter("guide_sigma") if model == NAFNET_MODEL else 0
        self.network = None

    def prepare(self, runtime):
        self.runtime = runtime
        path = runtime.checkpoints / self.model.files[0].relative_path
        providers = []
        if self.model == NAFNET_MODEL:
            # ORT reports hundreds of unused initializers for this pinned graph.
            # Keep native errors and avoid overflowing the worker's stderr tail.
            self.network = open_session(path, runtime.backend, log_severity=3,
                                        free_dimensions={"batch_size": 1, "height": SIDE, "width": SIDE})
            inputs, outputs = self.network.get_inputs(), self.network.get_outputs()
            if (len(inputs) != 1 or len(outputs) != 1 or inputs[0].name != "lq" or outputs[0].name != "output"
                    or inputs[0].shape != [1, 3, SIDE, SIDE]
                    or any(value.type != "tensor(float)" for value in (*inputs, *outputs))):
                raise RetouchingError("AI_MODEL_CONTRACT_INVALID",
                                      "Expected the OpenCV NAFNet REDS float32 RGB input and output. Check the revision.")
            providers = self.network.get_providers()
        else:
            try:
                from .restormer import load_network
                self.network = load_network(path, runtime.backend)
            except Exception as exc:
                raise RetouchingError("AI_SESSION_FAILED",
                    f"Cannot load {self.model.ref} on PyTorch {runtime.backend}. Check the v1.0 file and device.") from exc
        runtime.emit("AI_SESSION_READY", f"Loaded {self.model.ref} for deblurring.",
                     model_version=self.model.version, registered_providers=providers, tile_size=SIDE)

    def _infer(self, tensor):
        if self.model == NAFNET_MODEL:
            return self.network.run(["output"], {"lq": tensor})[0]
        import torch

        with torch.inference_mode():
            inputs = torch.from_numpy(tensor).to(device=self.runtime.backend, memory_format=torch.channels_last)
            return self.network(inputs).cpu().numpy()

    def process(self, state):
        try:
            pixels = _tiles(state.pixels, self._infer, nafnet=self.model == NAFNET_MODEL, guide_sigma=self.guide_sigma,
                            progress=self.runtime.on_tile_progress)
        except RetouchingError:
            raise
        except Exception as exc:
            raise RetouchingError("AI_INFERENCE_FAILED", f"{self.model.ref} failed on {self.runtime.backend}. "
                                  "Check the driver, device memory and checkpoint version.") from exc
        result = ImageState.from_pixels(pixels, state.metadata, pixel_revision=state.pixel_revision + 1,
                                        geometry_revision=state.geometry_revision)
        self.runtime.emit("NEURAL_DEBLUR_APPLIED", "Deblurred the full image using overlapping RGB tiles.",
                          model_version=self.model.version, tile_size=SIDE, overlap=OVERLAP, guide_sigma=self.guide_sigma,
                          image_size=(state.width, state.height))
        return result

    def release(self):
        release_cuda = self.network is not None and self.model != NAFNET_MODEL and self.runtime.backend == "cuda"
        self.runtime = self.network = None
        if release_cuda:
            import torch
            torch.cuda.empty_cache()
