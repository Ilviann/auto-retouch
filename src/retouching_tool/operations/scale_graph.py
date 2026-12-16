"""Weight-free ONNX resampling using the same sample locations and coefficients as NumPy."""

from ..config import ScalingSettings
from ..errors import RetouchingError
from ..imaging.scaling import filter_axis, filter_rows, resize_rgb, tap_count
from ..onnx_graph import FloatGraph
from .color_curves import encode_srgb
from .onnx_session import open_session


# Per gather, in RGB pixels. One float32 temporary is at most 96 MiB.
MAX_SAMPLES = 8 * 1024 * 1024
_BOTH = {"bicubic", "mitchell", "lanczos2", "lanczos3"}
_ANALYSIS = _BOTH | {"area", "gaussian"}
_RESTORE = _BOTH | {"bilinear", "bicubic_smoother", "catmull_rom"}
# The 256 × 256 segmentation input was also measured below 6 MP.
_MIN_PIXELS_256 = {"area": 1_500_000, "mitchell": 3_000_000}


def _graph(rows, width, indices, weights, encode):
    graph = FloatGraph()
    op = graph.op
    values = encode_srgb(graph, "rgb") if encode else "rgb"
    gathered = op("Gather", values, "columns", axis=1)
    result = op("ReduceSum", op("Mul", gathered, "weights"), "axis", keepdims=0)
    return graph.encode("image-scaling", {"rgb": [rows, width, 3]}, result, [rows, len(indices), 3],
                        tensors={"columns": indices, "weights": weights[:, :, None], "axis": [2]})


class OnnxResize:
    """ONNX filters columns and optionally encodes sRGB. NumPy combines contiguous scanlines."""

    def __init__(self, source, target, method, backend, *, encode=False, signed=False):
        self.target = width, height = target
        self.signed = signed
        # Model inputs are narrow. Carry their horizontal sums across strips
        # instead of transferring and re-encoding a wide halo of source pixels.
        self.reuse_rows = encode
        w, h = source
        xi, xw = filter_axis(w, width, method)
        self.yi, self.yw = filter_axis(h, height, method)
        self.span = min(h, MAX_SAMPLES // max(w, xi.size))
        if self.span < min(h, self.yi.shape[1]):
            raise ValueError("Resize filters exceed the ONNX strip budget")
        graph = _graph(self.span, w, xi, xw, encode)
        self.session = open_session(graph, backend)

    def __call__(self, pixels):
        import numpy as np

        width, height = self.target
        result = np.empty((height, width, 3), np.float32)
        row = 0
        overlap = None
        while row < height:
            # Anchor the last input strip at the bottom to keep a single compiled shape.
            first = self.yi[row, 0]
            start = first if overlap is None else first + len(overlap)
            top = min(start, len(pixels) - self.span)
            end = self.yi[:, -1].searchsorted(top + self.span)
            source = np.ascontiguousarray(pixels[top:top + self.span])
            intermediate, = self.session.run(None, {"rgb": source})
            if top > first:
                # The last strip can already include part of the overlap.
                intermediate = np.concatenate((overlap[:top - first], intermediate))
                top = first
            block = slice(row, end)
            filter_rows(intermediate, top, self.yi[block], self.yw[block], result[block])
            row = end
            if self.reuse_rows and row < height:
                overlap = intermediate[self.yi[row, 0] - top:]
        if not self.signed:
            np.clip(result, 0, 1, out=result)
        return result


def use_onnx(backend, source, target, method, encode):
    """Only enable measured DirectML workloads. See docs/verification/scaling.md."""
    w, h = source
    width, height = target
    if backend != "directml" or min(width, height) < 1:
        return False
    # One complete vertical filter must fit in a strip. Encoded reductions
    # reuse filtered rows. Other resizes need room for overlapping strips.
    span = MAX_SAMPLES // max(w, width * tap_count(w / width, method))
    if span < tap_count(h / height, method) * (1 if encode else 1.75):
        return False
    if width < w and height < h:
        if encode:
            minimum = _MIN_PIXELS_256.get(method, 4_000_000) if width == height == 256 else 6_000_000
            return (w * h >= minimum and min(target) >= 85 and 128 <= max(target) <= 1024
                    and method in _ANALYSIS)
        return width * height >= 12_000_000 and (method == "bilinear" or method in _ANALYSIS)
    if width > w and height > h and not encode:
        # A small guide needs very few horizontal rows. Reusing them on the host
        # beat the device transfer on the tested correction maps.
        return w * h >= 12_000_000 and method in _RESTORE
    return False


class StageScaler:
    """Resolve the frozen methods once. Retain at most one plan per direction until release."""

    def __init__(self, stage):
        parameters = stage.portable_parameters()
        self.methods = ScalingSettings(**{k: parameters[k] for k in ("downscale", "upscale") if k in parameters})
        self.plans = {}

    def resize(self, runtime, pixels, size, *, encode_srgb=False, signed=False):
        source = pixels.shape[1], pixels.shape[0]
        direction = "downscale" if size[0] < source[0] else "upscale"
        method = getattr(self.methods, direction)
        backend = runtime.onnx_backend or runtime.backend
        if not use_onnx(backend, source, size, method, encode_srgb):
            return resize_rgb(pixels, size, self.methods, encode_srgb=encode_srgb, signed=signed)

        key = (source, size, method, backend, encode_srgb, signed)
        try:
            if direction not in self.plans or self.plans[direction][0] != key:
                self.plans.pop(direction, None)
                plan = OnnxResize(source, size, method, backend, encode=encode_srgb, signed=signed)
                self.plans[direction] = key, plan
                runtime.emit("SCALING_SESSION_READY", "Opened the ONNX image scaling graph.",
                             scaling_backend=backend, method=method, input_size=source, output_size=size,
                             registered_providers=plan.session.get_providers(), precision="float32")
            return self.plans[direction][1](pixels)
        except Exception as exc:
            self.plans.pop(direction, None)
            raise RetouchingError("SCALING_FAILED", f"Could not resize {source} to {size} using {method} "
                                  f"on ONNX {backend}. Check available memory and the device error.") from exc

    def release(self):
        self.plans.clear()
