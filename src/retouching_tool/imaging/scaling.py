"""Pixel-center image sampling with bounded working buffers."""

from math import ceil

from ..config import SCALING_METHODS, ScalingSettings


def fit_longest_side(size, limit):
    longest = max(size)
    if longest <= limit:
        return size
    return tuple(max(1, (side * limit + longest // 2) // longest) for side in size)


def _point_axis(source, target, method, start, length):
    import numpy as np

    centers = start + (np.arange(target, dtype=np.float32) + .5) * (length / target) - .5
    centers = np.clip(centers, 0, source - 1)
    if method == "nearest" or length == target and start == int(start):
        return (centers + .5).astype(np.intp), None, None
    low = centers.astype(np.intp)
    return low, np.minimum(low + 1, source - 1), centers - low.astype(np.float32)


_POINT = ("nearest", "bilinear")
# Mitchell–Netravali family (B, C). Smoother is the cubic B-spline.
_CUBICS = {"bicubic": (0, .75), "bicubic_smoother": (1, 0),
           "catmull_rom": (0, .5), "mitchell": (1 / 3, 1 / 3)}


def _kernel(method, x):
    import numpy as np

    if method in _CUBICS:
        b, c = _CUBICS[method]
        inner = ((12 - 9*b - 6*c) * x + (-18 + 12*b + 6*c)) * x*x + (6 - 2*b)
        outer = (((-b - 6*c) * x + (6*b + 30*c)) * x + (-12*b - 48*c)) * x + (8*b + 24*c)
        return np.where(x < 1, inner, outer) / 6
    if method == "gaussian":
        return np.exp(-2 * x*x)
    if method in ("lanczos2", "lanczos3"):
        return np.sinc(x) * np.sinc(x / int(method[-1]))
    raise ValueError(f"Unsupported resize method: {method}")


def tap_count(scale, method):
    """Width of an axis filter, including fractional edge samples."""
    if method == "nearest":
        return 1
    if method == "bilinear":
        return 2
    if method == "area":
        return ceil(scale) + 1
    return ceil((6 if method == "lanczos3" else 4) * max(1., scale))


def filter_axis(source, target, method, *, start=0, length=None):
    """Source indices and normalized weights per output sample, shared with tensor resizing."""
    import numpy as np

    length = source if length is None else length
    if method in _POINT or length == target and start == int(start):
        low, high, weight = _point_axis(source, target, method, start, length)
        if high is None:
            return low[:, None], np.ones((target, 1), np.float32)
        return np.column_stack((low, high)), np.column_stack((1 - weight, weight))

    scale = length / target
    left = start + np.arange(target, dtype=np.float64) * scale
    offsets = np.arange(tap_count(scale, method))
    if method == "area":
        # Fractional overlap, including both partially covered edge pixels.
        index = np.floor(left).astype(np.intp)[:, None] + offsets
        weights = np.maximum(0, np.minimum(left[:, None] + scale, index + 1) - np.maximum(left[:, None], index))
    else:
        # Stretch the filter when reducing so high frequencies are attenuated before decimation.
        stretch = max(1., scale)
        radius = (3 if method == "lanczos3" else 2) * stretch
        centers = left + (scale - 1) / 2
        first = np.floor(centers - radius).astype(np.intp) + 1
        index = first[:, None] + offsets
        distance = np.abs(index - centers[:, None])
        weights = _kernel(method, distance / stretch)
        weights[distance >= radius] = 0
    weights /= weights.sum(axis=1, keepdims=True)
    return index.clip(0, source - 1), weights.astype(np.float32)


def _encode(values):
    import numpy as np

    return np.where(values <= .0031308, 12.92 * values, 1.055 * values ** (1 / 2.4) - .055)


def resize_rgb(pixels, size, methods: ScalingSettings, *, encode_srgb=False, box=None, signed=False):
    """Resize float32 RGB. Convert to sRGB before sampling model inputs. Keep signed corrections unclipped."""
    import numpy as np

    width, height = size
    if width < 1 or height < 1:
        raise ValueError("Resize dimensions must be positive")
    left, top, right, bottom = box if box is not None else (0, 0, pixels.shape[1], pixels.shape[0])
    if right <= left or bottom <= top:
        raise ValueError("Resize box must have positive dimensions")

    def method(target, length, start):
        if length == target and start == int(start):
            return "nearest"
        direction = "downscale" if target < length else "upscale"
        value = getattr(methods, direction)
        if value not in SCALING_METHODS[direction]:
            raise ValueError(f"Unsupported {direction} method: {value}")
        return value

    x = method(width, right - left, left)
    y = method(height, bottom - top, top)
    # Reuse filtered rows for large correction maps and near-native bilinear sampling.
    # Sparse model inputs still benefit from reading only their point samples.
    reuse_rows = not encode_srgb and box is None and (
        (x == y == "bilinear" and width * 2 >= right and height * 2 >= bottom) or
        (x == y == "nearest" and width >= 3 * right and height >= 3 * bottom))
    if x in _POINT and y in _POINT and not reuse_rows:
        xs = _point_axis(pixels.shape[1], width, x, left, right - left)
        ys = _point_axis(pixels.shape[0], height, y, top, bottom - top)
        return _point_resize(pixels, xs, ys, encode_srgb)
    xs = filter_axis(pixels.shape[1], width, x, start=left, length=right - left)
    ys = filter_axis(pixels.shape[0], height, y, start=top, length=bottom - top)
    result = np.empty((height, width, 3), dtype=np.float32)
    # Reduce before enlarging on a mixed-axis resize.
    if width > right - left and height < bottom - top:
        _separable(pixels.swapaxes(0, 1), ys, xs, encode_srgb, result.swapaxes(0, 1))
    else:
        _separable(pixels, xs, ys, encode_srgb, result)
    if not signed and (x not in _POINT or y not in _POINT):
        np.clip(result, 0, 1, out=result)
    return result


def _separable(pixels, xs, ys, encode_srgb, result):
    """Process consecutive output strips, reading the filter halos from the original."""
    import numpy as np

    xi, xw = xs
    yi, yw = ys
    left, right = xi[0, 0], xi[-1, -1] + 1
    xi = xi - left
    # Limit both the horizontal gather and the vertical working strip.
    batch = max(1, 524288 // max(xi.size, right - left))
    span = max(yi.shape[1], 524288 // len(xi))
    row = 0
    while row < len(yi):
        end = yi[:, -1].searchsorted(yi[row, 0] + span)
        block = slice(row, end)
        indices = yi[block]
        top, bottom = indices[0, 0], indices[-1, -1] + 1
        intermediate = np.empty((bottom - top, len(xi), 3), np.float32)
        for start in range(top, bottom, batch):
            source = pixels[start:min(start + batch, bottom), left:right]
            if encode_srgb:
                source = _encode(source)
            # Keep the samples belonging to each source column together.
            columns = np.ascontiguousarray(source.swapaxes(0, 1))
            filtered = np.einsum("xt,xtyc->xyc", xw, columns[xi])
            intermediate[start - top:start - top + batch] = filtered.swapaxes(0, 1)
        filter_rows(intermediate, top, indices, yw[block], result[block])
        row = end


def filter_rows(source, top, indices, weights, output):
    """Reduce along contiguous rows, indexing repeated edge samples only at the boundaries."""
    import numpy as np

    for row, taps in enumerate(indices):
        first, last = taps[0] - top, taps[-1] - top + 1
        coefficients = weights[row]
        if last - first != len(taps):
            # Merge repeats instead of materializing many copies of the first/last row.
            coefficients = np.bincount(taps - taps[0], coefficients).astype(np.float32)
        np.einsum("t,txc->xc", coefficients, source[first:last], out=output[row])


def _point_resize(pixels, xs, ys, encode_srgb):
    import numpy as np

    x0, x1, fx = xs
    y0, y1, fy = ys
    width, height = len(x0), len(y0)

    def samples(rows, cols):
        values = pixels[rows[:, None], cols[None, :]]
        return _encode(values) if encode_srgb else values

    def sample_rows(rows):
        left = samples(rows, x0)
        if x1 is None:
            return left
        weight = fx[None, :, None]
        return left * (1 - weight) + samples(rows, x1) * weight

    result = np.empty((height, width, 3), dtype=np.float32)
    block_rows = max(1, 65536 // width)
    for start in range(0, height, block_rows):
        block = slice(start, start + block_rows)
        top = sample_rows(y0[block])
        if y1 is not None:
            weight = fy[block, None, None]
            top = top * (1 - weight) + sample_rows(y1[block]) * weight
        result[block] = top
    return result
