"""Estimate a single straight motion kernel from repeated spectral minima."""

from dataclasses import replace

from ..errors import RetouchingError
from ..pipeline.definition import OperationDescriptor
from ..pipeline.image_state import MOTION_BLUR, ContextEntry, MotionEstimate
from .blur_sampling import bilinear, luminance_patches


AUTO_MOTION = "Auto motion"
DESCRIPTOR = OperationDescriptor(
    "analysis.motion_blur", 1, "Detect motion blur", provides=(MOTION_BLUR,),
    inference_runtime="cpu", backends=("cpu",),
    description="Measure one straight motion streak across the photo (3–20 px). "
                "Select Auto motion in a later Wiener stage. Uncertain estimates leave the photo unchanged.")


def _spectra(pixels):
    """Sample at native scale. Bound work independently of the size of the original."""
    import numpy as np

    h, w = pixels.shape[:2]
    n = min(256, w, h) // 2 * 2
    if n < 96:
        return
    window = np.hanning(n).astype(np.float32)
    window = window[:, None] * window
    freq = np.arange(-n // 2, n // 2)
    radius = np.rint(np.hypot(freq[:, None], freq)).astype(np.int32)
    counts = np.bincount(radius.ravel())
    for gray in luminance_patches(pixels):
        sample = window * (gray - (gray * window).sum() / window.sum())
        if np.std(sample) < .004:
            continue
        amp = np.abs(np.fft.fftshift(np.fft.fft2(sample)))
        # Isolated edges and repetitive stripes can imitate entire bands of missing detail.
        if np.mean(amp > amp.max() * 1e-4) < .12:
            continue
        log_amp = np.log(np.maximum(amp, amp.max() * 1e-6))
        background = np.bincount(radius.ravel(), weights=log_amp.ravel()) / counts
        yield (log_amp - background[radius]).astype(np.float32)


def estimate_motion(pixels):
    """Return a versioned measurement and heuristic signal strength, not a probability."""
    import numpy as np

    patches = list(_spectra(pixels))

    def uncertain(reason):
        return MotionEstimate(None, None, len(patches), reason), 0.

    if not patches:
        return uncertain("insufficient detail")

    # A line of length L suppresses frequencies at multiples of 1/L along its axis.
    # Average along lines normal to each trial axis. Image y increases downwards,
    # so these angles already follow Wiener's clockwise convention.
    image = np.mean(patches, axis=0)
    n = len(image)
    angles = np.deg2rad(np.arange(180))
    cos, sin = np.cos(angles)[:, None, None], np.sin(angles)[:, None, None]
    # Include the last bin for the right shoulder of a trough on small patches.
    r = np.arange(int(n * .41) + 1)[None, :, None]
    t = np.linspace(-n * .24, n * .24, 64)[None, None, :]
    profiles = bilinear(image, n/2 + r*cos - t*sin, n/2 + r*sin + t*cos).mean(axis=2)

    # Look beyond the usable range to avoid mistaking a long streak's second
    # minimum for a shorter, supported kernel.
    bins = np.arange(max(4, round(n / 40)), int(n * .36) + 1)
    gap = np.clip(np.rint(bins * .35).astype(int), 3, round(n * .04))

    def contrast(index, step):
        return (profiles[:, index-step] + profiles[:, index+step]) * .5 - profiles[:, index]

    primary = contrast(bins, gap)
    score = primary.copy()
    for harmonic, weight in ((2, .6), (3, .3)):
        indices = bins * harmonic
        valid = indices + gap < profiles.shape[1]
        score[:, valid] += weight * np.maximum(0, contrast(indices[valid], gap[valid]))

    angle, index = np.unravel_index(score.argmax(), score.shape)
    # A long stroke can have a deeper second minimum. Prefer the earlier
    # fundamental only when its harmonics explain the stronger response.
    while True:
        k = bins[index]
        peak = score[angle, index]
        depth = primary[angle, index]
        earlier = (bins < .75 * k) & (primary[angle] >= .55 * depth) & (score[angle] >= .50 * peak)
        if not np.any(earlier):
            break
        candidate = np.argmax(np.where(earlier, score[angle], 0))
        if (score[angle, candidate] < .70 * peak
                or not any(abs(m * bins[candidate] - k) <= 2 for m in (2, 3))):
            return uncertain("ambiguous motion")
        index = candidate
    distance = np.abs((np.arange(180) - angle + 90) % 180 - 90)
    separation = peak - score[distance > 12].max()
    # Broad minima or competing orientations are poor evidence of global motion.
    if depth < .42 or separation < max(.18, .24 * peak):
        return uncertain("ambiguous motion")
    # Verify both sides of the trough across individual patches. A strong
    # isolated edge or one moving object should not drive a whole-photo edit.
    u, v = np.cos(angles[angle]), np.sin(angles[angle])
    offsets = np.array([k - gap[index], k, k + gap[index]])[:, None]
    x = n/2 + offsets*u - t[0]*v
    y = n/2 + offsets*v + t[0]*u
    support = []
    for patch in patches:
        left, middle, right = bilinear(patch, x, y)
        delta = (left + right) * .5 - middle
        support.append(np.mean(delta) > .25 and np.mean(delta > 0) >= .64)
    agreement = float(np.mean(support))
    if agreement < .65:
        return uncertain("ambiguous motion")

    # Harmonics and compression can shift the highest contrast by a bin.
    # Fit the bottom of the actual first trough to refine the length.
    k += int(np.argmin(profiles[angle, k-1:k+2])) - 1
    left, middle, right = profiles[angle, k-1:k+2]
    if middle > min(left, right) or left + right <= 2 * middle:
        return uncertain("ambiguous motion")
    position = k + .5 * (left - right) / (left + right - 2 * middle)
    length = float(n / position)
    if not 2.95 <= length <= 20.5:
        return uncertain("outside supported range")
    confidence = round(float(min(1., depth / 1.25, 2 * separation / peak, agreement)), 2)
    return MotionEstimate(round(max(3., min(20., length)), 2), int(angle), len(patches)), confidence


class MotionAnalysis:
    def __init__(self, stage):
        self.stage = stage

    def prepare(self, runtime):
        self.runtime = runtime

    def process(self, state):
        try:
            value, confidence = estimate_motion(state.pixels)
        except Exception as exc:
            raise RetouchingError("MOTION_ANALYSIS_FAILED",
                                  "Cannot measure motion. Check available memory or use manual Wiener settings.") from exc
        stage = self.stage
        entry = ContextEntry(MOTION_BLUR, stage.id, stage.operation, stage.operation_version,
                             state.pixel_revision, state.geometry_revision, state.width, state.height, value,
                             source_id=state.metadata.source_id, producer_settings_hash=stage.identity,
                             confidence=confidence)
        message = (f"No reliable straight streak ({value.reason})." if value.reason else
                   f"Estimated {value.length_px:g} px at {value.angle_degrees:g}° clockwise from horizontal.")
        self.runtime.emit("MOTION_UNCERTAIN" if value.reason else "MOTION_ESTIMATED", message,
                          length_px=value.length_px, angle_degrees=value.angle_degrees, confidence=confidence,
                          sample_count=value.patches, reason=value.reason)
        return replace(state, context=tuple(e for e in state.context if e.spec.key != MOTION_BLUR.key) + (entry,))

    def release(self):
        self.runtime = None
