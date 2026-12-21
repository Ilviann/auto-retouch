"""Native-resolution deconvolution with reflected borders and bounded FFT work areas."""

from math import ceil

from ..errors import RetouchingError
from ..pipeline.definition import ContextChoiceParameter, IntegerParameter, OperationDescriptor, Parameter, RangeParameter
from ..pipeline.image_state import DEFOCUS_BLUR, MOTION_BLUR, ImageState
from .defocus_analysis import AUTO_DEFOCUS
from .motion_analysis import AUTO_MOTION


_RADIUS = Parameter("radius", "Blur radius (px)", 1.0, .5, 5, active_choice=("blur_type", "Gaussian"))
_SHAPE = ContextChoiceParameter("blur_type", "Blur type", "Gaussian", ("Gaussian", "Motion", AUTO_MOTION, AUTO_DEFOCUS),
                                requirements=((AUTO_MOTION, MOTION_BLUR), (AUTO_DEFOCUS, DEFOCUS_BLUR)))
_FOCUS = ContextChoiceParameter("blur_type", "Blur type", "Gaussian", ("Gaussian", AUTO_DEFOCUS),
                                requirements=((AUTO_DEFOCUS, DEFOCUS_BLUR),))
_BLUR = (_SHAPE, _RADIUS,
         Parameter("length", "Motion length (px)", 5, 2, 20, active_choice=("blur_type", "Motion")),
         Parameter("angle", "Angle (° clockwise)", 0, 0, 180, active_choice=("blur_type", "Motion")))
WIENER = OperationDescriptor(
    "core.deblur_wiener", 1, "Deblur (Wiener)",
    parameters=(*_BLUR, RangeParameter("noise", "Noise control", .3, 0, 1)),
    changes_pixels=True, inference_runtime="pytorch", backends=("cpu", "cuda"),
    description="Reverse soft focus or straight motion. Auto defocus uses Detect missed focus. Auto motion uses "
                "Detect motion blur. Increase noise control to reduce ringing and grain.")
RICHARDSON_LUCY = OperationDescriptor(
    "core.deblur_richardson_lucy", 1, "Deblur (Richardson–Lucy)",
    parameters=(_FOCUS, _RADIUS, IntegerParameter("iterations", "Iterations", 5, 1, 15)),
    changes_pixels=True, inference_runtime="pytorch", backends=("cpu", "cuda"),
    description="Recover slightly defocused detail. Auto defocus uses Detect missed focus. "
                "Start with a small radius and increase iterations gradually.")


def _kernel(settings):
    """Sample a centered Gaussian or integrate a line over the neighboring pixel centers."""
    import numpy as np

    if settings.get("blur_type") == "Motion":
        length = settings["length"]
        angle = np.deg2rad(settings["angle"])
        radius = ceil(length / 2)
        samples = np.linspace(-length / 2, length / 2, 257)
        # Integrate at subpixel resolution to avoid gaps along a diagonal streak.
        targets = np.arange(-radius, radius + 1)[:, None]
        rows = np.maximum(0, 1 - np.abs(targets - samples * np.sin(angle)))
        cols = np.maximum(0, 1 - np.abs(targets - samples * np.cos(angle)))
        psf = rows @ cols.T
    else:
        sigma = settings["radius"]
        radius = ceil(3 * sigma)
        taps = np.exp(-.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
        psf = np.outer(taps, taps)
    return psf / psf.sum()


def _mirror(start, count, size):
    import numpy as np

    if size == 1:
        return np.zeros(count, dtype=int)
    period = 2 * (size - 1)
    indices = np.arange(start, start + count) % period
    return np.minimum(indices, period - indices)


class Deconvolution:
    def __init__(self, stage):
        self.settings = dict(stage.parameters)
        self.iterations = self.settings.get("iterations", 0)
        self.response = None

    def prepare(self, runtime):
        self.runtime = runtime
        if self.settings["blur_type"] not in (AUTO_MOTION, AUTO_DEFOCUS):
            self._prepare_kernel(self.settings)

    def _prepare_kernel(self, settings):
        import torch

        runtime = self.runtime
        psf = _kernel(settings)
        radius = len(psf) // 2
        # Each iteration uses two convolutions. Keep all wrapped samples outside the retained area.
        self.halo = 2 * radius * self.iterations if self.iterations else 128
        self.side = 1536 if self.halo > 256 else 1024
        try:
            kernel = torch.as_tensor(psf, dtype=torch.float64, device=runtime.backend)
            padded = torch.nn.functional.pad(kernel, (0, self.side - len(psf), 0, self.side - len(psf)))
            response = torch.fft.rfft2(padded.roll((-radius, -radius), (0, 1)))
            if not self.iterations:
                # Normalized Wiener inverse. Unity DC preserves the brightness of a flat field.
                noise = .005 + .245 * self.settings["noise"] ** 2
                inverse = response.conj() * (1 + noise) / (response.abs().square() + noise)
                # Taper the inverse kernel to a finite support, so opposite tile edges cannot interact.
                axis = torch.fft.fftfreq(self.side, device=runtime.backend, dtype=torch.float64).abs() * self.side
                window = torch.cos(((axis / self.halo - .75) * 4).clamp(0, 1) * (torch.pi / 2)).square()
                spatial = torch.fft.irfft2(inverse) * window[:, None] * window
                response = torch.fft.rfft2(spatial / spatial.sum())
            self.response = response
        except Exception as exc:
            raise RetouchingError("DEBLUR_PREPARE_FAILED", f"Could not prepare the blur kernel on PyTorch "
                                  f"{runtime.backend}. Check device availability and memory.") from exc

    def _restore(self, source):
        import torch

        def apply(values, response):
            return torch.fft.irfft2(torch.fft.rfft2(values) * response)

        if not self.iterations:
            return apply(source, self.response)
        estimate = source.clone()
        for _ in range(self.iterations):
            predicted = apply(estimate, self.response)
            ratio = source / predicted.clamp_min_(1e-10)
            estimate *= apply(ratio, self.response.conj()).clamp_min_(0)
        return estimate

    def process(self, state):
        import numpy as np
        import torch

        mode = self.settings["blur_type"]
        if mode in (AUTO_MOTION, AUTO_DEFOCUS):
            # A staged pass reuses this session across images. Never reuse
            # another photo's estimate, even when the new result is uncertain.
            self.response = None
            motion = mode == AUTO_MOTION
            entry = state.entry(MOTION_BLUR.key if motion else DEFOCUS_BLUR.key)
            estimate = entry.value
            if estimate.reason:
                name = "Richardson–Lucy" if self.iterations else "Wiener"
                hint = ("Choose Motion to set the length and angle manually." if motion else
                        "Choose Gaussian to set the radius manually.")
                self.runtime.emit("WIENER_MOTION_SKIPPED" if motion else "DEFOCUS_SKIPPED",
                                  f"{name} left this photo unchanged ({estimate.reason}). {hint}",
                                  level="WARNING", producer_id=entry.producer_id, reason=estimate.reason)
                return state
            if motion:
                self._prepare_kernel({"blur_type": "Motion", "length": estimate.length_px,
                                      "angle": estimate.angle_degrees})
                self.runtime.emit("WIENER_MOTION_SELECTED", "Using this photo's detected motion kernel.",
                                  length_px=estimate.length_px, angle_degrees=estimate.angle_degrees,
                                  confidence=entry.confidence, producer_id=entry.producer_id)
            else:
                self._prepare_kernel({"blur_type": "Gaussian", "radius": estimate.radius_px})
                self.runtime.emit("DEFOCUS_SELECTED", "Using this photo's estimated Gaussian radius.",
                                  radius_px=estimate.radius_px, confidence=entry.confidence, producer_id=entry.producer_id)

        output = np.empty_like(state.pixels)
        edge = self.halo
        step = self.side - 2 * edge
        try:
            for y in range(0, state.height, step):
                rows = _mirror(y - edge, self.side, state.height)
                for x in range(0, state.width, step):
                    cols = _mirror(x - edge, self.side, state.width)
                    dest = output[y:y + step, x:x + step]
                    source = state.pixels[rows[:, None], cols]
                    tile = torch.as_tensor(source, device=self.runtime.backend, dtype=torch.float64)
                    restored = self._restore(tile.permute(2, 0, 1).contiguous())
                    center = restored[:, edge:edge + len(dest), edge:edge + dest.shape[1]]
                    dest[:] = center.clamp(0, 1).permute(1, 2, 0).float().cpu().numpy()
        except Exception as exc:
            raise RetouchingError("DEBLUR_FAILED", f"Deconvolution failed on PyTorch {self.runtime.backend}. "
                                  "Check available device memory and blur settings.") from exc
        result = ImageState.from_pixels(output, state.metadata, pixel_revision=state.pixel_revision + 1,
                                        geometry_revision=state.geometry_revision)
        self.runtime.emit("DECONVOLUTION_APPLIED", "Deblurred the photo at native resolution.",
                          blur_type=mode, iterations=self.iterations,
                          tile_size=self.side, halo=self.halo)
        return result

    def release(self):
        self.response = self.runtime = None
