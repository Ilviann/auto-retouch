"""Estimate a shared Gaussian radius from native luminance detail and edge profiles."""

from dataclasses import replace

from ..errors import RetouchingError
from ..pipeline.definition import ContextChoiceParameter, OperationDescriptor
from ..pipeline.image_state import DEFOCUS_BLUR, FACE_REGIONS, ContextEntry, DefocusEstimate
from .blur_sampling import bilinear, luminance_patches
from .motion_analysis import estimate_motion


AUTO_DEFOCUS = "Auto defocus"
FACES = "Detected faces"
DESCRIPTOR = OperationDescriptor(
    "analysis.defocus_blur", 1, "Detect missed focus",
    parameters=(ContextChoiceParameter("area", "Measure", "Whole image", ("Whole image", FACES),
                                       requirements=((FACES, FACE_REGIONS),)),),
    provides=(DEFOCUS_BLUR,), inference_runtime="cpu", backends=("cpu",),
    description="Estimate one Gaussian blur radius for Auto defocus in Wiener or Richardson–Lucy. "
                "Measure the whole image or detected faces. Correction still applies to the whole image.")


def _spectral_radius(gray):
    """Fit log amplitude to a texture slope plus the quadratic decay of a Gaussian."""
    import numpy as np

    n = len(gray)
    window = np.hanning(n)
    window = window[:, None] * window
    centered = gray - (gray * window).sum() / window.sum()
    amplitude = np.abs(np.fft.fft2(centered * window))
    frequencies = np.fft.fftfreq(n)
    rings = np.rint(np.hypot(frequencies[:, None], frequencies) * n / 2).astype(int).ravel()
    profile = np.bincount(rings, weights=amplitude.ravel()) / np.bincount(rings)
    y = np.log(np.maximum(profile, 1e-8))
    f = np.arange(len(y)) * 2 / n

    # Ignore DC, the noise floor, and secondary lobes of a disk-shaped blur.
    start = max(2, round(n * .01))
    floor = np.median(y[(f >= .48) & (f <= .63)])
    low = np.minimum.accumulate(y[start:])
    # The first rings contain few samples. A fluctuation there can resemble
    # a secondary lobe before there has been any measurable attenuation.
    secondary = (low < y[start] - 1) & (y[start:] > low + .4)
    stop = (low < floor + .6) | (low < y[start] - 8) | (f[start:] > .47) | secondary
    end = start + np.flatnonzero(stop)[0]
    if end - start < 5:
        return None
    # For a uniform disk the first spectral null lies near 0.61 / R, and
    # matching the per-axis second moment gives Gaussian sigma R / 2.
    # Require a visible second lobe to distinguish it from Gaussian decay.
    trough = start + np.argmin(y[start:end+1])
    if .045 <= f[trough] <= .26 and y[start] - y[trough] > 2.3:
        trough += np.argmin(y[trough:round(1.15 * trough)+1])
        rebound = np.max(y[trough+1:round(1.5 * trough)+1]) - y[trough]
        if rebound > .65 and 2.25 < y[round(.5 * trough)] - y[trough] < 5.35:
            return float(.305 / f[trough])

    x, y = f[start:end], y[start:end]
    quadratic = -2 * np.pi**2 * x**2
    basis = np.column_stack((np.ones_like(x), -np.log(x), quadratic))
    gain, slope, variance = np.linalg.lstsq(basis, y, rcond=None)[0]
    if not 0 <= slope <= 2.2:
        slope = np.clip(slope, 0, 2.2)
        gain, variance = np.linalg.lstsq(basis[:, (0, 2)], y - slope * basis[:, 1], rcond=None)[0]
    residual = np.std(y - basis @ (gain, slope, variance))
    if residual > .23 or -variance * quadratic[-1] < 1.65:
        return None
    return float(np.sqrt(variance))


def _edge_widths(gray):
    """Fit a blurred step to strong edges. Sample one candidate per spatial block."""
    import numpy as np

    # Smooth only for locating edges. Measure on the original samples.
    smooth = gray
    for axis in (0, 1):
        smooth = (np.roll(smooth, 1, axis) + np.roll(smooth, -1, axis) + 2 * smooth) * .25
    dy, dx = np.gradient(smooth)
    magnitude = np.hypot(dy, dx)
    margin, step = 8, 10
    count = (len(gray) - 2 * margin) // step
    blocks = magnitude[margin:margin+count*step, margin:margin+count*step]
    blocks = blocks.reshape(count, step, count, step).transpose(0, 2, 1, 3)
    peak = blocks.reshape(-1, step * step).argmax(axis=1)
    y, x = np.divmod(np.arange(len(peak)), count)
    y = margin + y * step + peak // step
    x = margin + x * step + peak % step
    strength = magnitude[y, x]
    keep = strength > max(.004, strength.max() * .12)
    y, x, strength = y[keep], x[keep], strength[keep]
    nx, ny = dx[y, x] / strength, dy[y, x] / strength
    offsets = np.arange(-4, 5)
    samples = bilinear(gray, x[:, None] + nx[:, None] * offsets, y[:, None] + ny[:, None] * offsets)

    # Refine the center between pixels using the peak of the first derivative.
    d = np.diff(samples, axis=1)
    k = d[:, 2:6].argmax(axis=1) + 2
    rows = np.arange(len(k))
    left, top, right = d[rows, k-1], d[rows, k], d[rows, k+1]
    sub = .5 * (right - left) / np.maximum(2 * top - left - right, 1e-6)
    center = k - 3.5 + np.clip(sub, -.5, .5)

    # Include sharp edges and widths beyond the controls to detect unsupported cases.
    # A tanh approximation to the normal CDF models a Gaussian-smoothed step.
    widths = np.arange(3, 61) / 10
    z = (offsets - center[:, None]) / widths[:, None, None]
    model = .5 * np.tanh(.797885 * z * (1 + .044715 * z*z))
    model -= model.mean(axis=2, keepdims=True)
    observed = samples - samples.mean(axis=1, keepdims=True)
    contrast = (model * observed).sum(axis=2) / (model**2).sum(axis=2)
    error = ((observed - contrast[:, :, None] * model)**2).sum(axis=2)
    best = error.argmin(axis=0)
    good = ((contrast[best, rows] >= .05) & (error[best, rows] < .14**2 * (observed**2).sum(axis=1)))
    return widths[best[good]], np.arctan2(ny[good], nx[good])


def _uncertain(reason):
    return DefocusEstimate(None, reason), 0.


def estimate_defocus(pixels):
    """Estimate a corrective sigma. Signal strength is a heuristic measure of support."""
    import numpy as np

    radii, edges = [], []
    patches = 0
    for gray in luminance_patches(pixels):
        if np.std(gray) < .008:
            continue
        patches += 1
        radius = _spectral_radius(gray)
        if radius is not None:
            radii.append(radius)
        widths, angles = _edge_widths(gray)
        if len(widths) >= 5:
            edges.append((widths, angles))
    if not patches:
        return _uncertain("insufficient detail")

    # A directional streak also broadens edges. Use the same evidence threshold
    # as Detect motion blur before accepting an isotropic correction.
    motion, _ = estimate_motion(pixels)
    if motion.length_px is not None:
        return _uncertain("directional motion")

    if len(radii) >= .6 * patches:
        radii = np.asarray(radii)
        radius = np.median(radii)
        support = np.count_nonzero(np.abs(radii - radius) <= .25 * radius) / patches
        if support < .6:
            return _uncertain("inconsistent blur")
    elif len(radii) >= .25 * patches:
        return _uncertain("inconsistent blur")
    elif edges:
        widths, angles = map(np.concatenate, zip(*edges))
        if len(widths) < 12 or abs(np.mean(np.exp(2j * angles))) > .85:
            return _uncertain("insufficient detail")
        # Prefer narrower transitions when some parts of the scene are softer.
        # This reduces the influence of naturally smooth contours and backgrounds.
        narrow, median = np.percentile(widths, (15, 50))
        if narrow < .7:
            return _uncertain("no clear defocus")
        if median > 2.25 * narrow:
            return _uncertain("inconsistent blur")
        radius = narrow if median > 1.35 * narrow else median
        support = np.mean(np.abs(widths - radius) <= .35 * radius)
        if support < .2:
            return _uncertain("inconsistent blur")
    else:
        return _uncertain("insufficient detail")
    if radius < .7:
        return _uncertain("no clear defocus")
    if radius > 5.1:
        return _uncertain("outside supported range")
    return DefocusEstimate(round(min(float(radius), 5.), 2)), round(float(support), 2)


def _face_estimate(pixels, faces):
    """Use one radius only when all measured faces support similar amounts of correction."""
    import numpy as np

    if not faces.regions:
        return _uncertain("no detected faces")
    radii, confidence = [], 1.
    for face in faces.regions:
        estimate, signal = estimate_defocus(pixels[face.top:face.bottom, face.left:face.right])
        if estimate.reason:
            return estimate, signal
        radii.append(estimate.radius_px)
        confidence = min(confidence, signal)
    if max(radii) - min(radii) > max(.35, min(radii) * .3):
        return _uncertain("inconsistent blur")
    return DefocusEstimate(round(float(np.median(radii)), 2)), confidence


class DefocusAnalysis:
    def __init__(self, stage):
        self.stage = stage

    def prepare(self, runtime):
        self.runtime = runtime

    def process(self, state):
        stage = self.stage
        area = stage.parameter("area")
        try:
            if area == FACES:
                value, confidence = _face_estimate(state.pixels, state.entry(FACE_REGIONS.key).value)
            else:
                value, confidence = estimate_defocus(state.pixels)
        except Exception as exc:
            raise RetouchingError("DEFOCUS_ANALYSIS_FAILED",
                                  "Cannot estimate defocus. Check available memory or set a Gaussian radius manually.") from exc
        entry = ContextEntry(DEFOCUS_BLUR, stage.id, stage.operation, stage.operation_version,
                             state.pixel_revision, state.geometry_revision, state.width, state.height, value,
                             source_id=state.metadata.source_id, producer_settings_hash=stage.identity,
                             confidence=confidence)
        message = (f"No reliable blur radius ({value.reason})." if value.reason else
                   f"Estimated Gaussian blur radius {value.radius_px:g} px.")
        self.runtime.emit("DEFOCUS_UNCERTAIN" if value.reason else "DEFOCUS_ESTIMATED", message,
                          area=area, radius_px=value.radius_px, confidence=confidence, reason=value.reason)
        return replace(state, context=tuple(e for e in state.context if e.spec.key != DEFOCUS_BLUR.key) + (entry,))

    def release(self):
        self.runtime = None
