"""Meter the incoming portrait using aligned face, skin and foreground context."""

from math import log2
from statistics import median

from ..pipeline.definition import BooleanParameter, OperationDescriptor, RangeParameter
from ..pipeline.image_state import EXPOSED_SKIN, FACE_REGIONS, PERSON_FOREGROUND
from .tone_mapping import ToneMapper


DESCRIPTOR = OperationDescriptor(
    "core.portrait_exposure", 1, "Automatic Portrait Exposure",
    parameters=(
        RangeParameter("strength", "Strength", .8, 0, 1, preview_on_change=True),
        RangeParameter("max_brighten", "Max brightening (EV)", 2, 0, 3, preview_on_change=True),
        RangeParameter("max_darken", "Max darkening (EV)", 2, 0, 3, preview_on_change=True),
        RangeParameter("shadow_recovery", "Shadow recovery", .6, 0, 1, preview_on_change=True),
        RangeParameter("highlight_compression", "Highlight compression", .7, 0, 1, preview_on_change=True),
        RangeParameter("background_protection", "Background protection", .9, 0, 1, preview_on_change=True),
        BooleanParameter("preserve_detail", "Preserve local contrast", True, preview_on_change=True,
                         help_text="Adjust broad lighting while retaining finer variations in brightness."),
        BooleanParameter("protect_clipping", "Protect against clipping", True, preview_on_change=True,
                         help_text="Ease brightening as the brightest color channel approaches white."),
    ),
    requires=(FACE_REGIONS, PERSON_FOREGROUND, EXPOSED_SKIN), changes_pixels=True,
    inference_runtime="onnxruntime", backends=("cpu", "directml", "cuda"),
    description="Meter facial skin and adjust people together, with separate control over the background.")


def _sample_axis(length):
    import numpy as np

    count = min(length, 768)
    return (2 * np.arange(count) + 1) * length // (2 * count)


def _measure(state, faces, person, skin):
    """Sample pixel centers on a bounded grid. Give each usable face one vote."""
    import numpy as np

    rows, cols = _sample_axis(state.height), _sample_axis(state.width)

    def labels(mask):
        data = np.frombuffer(mask.labels, np.uint8).reshape(mask.height, mask.width)
        y = (2 * rows + 1) * mask.height // (2 * state.height)
        x = (2 * cols + 1) * mask.width // (2 * state.width)
        return data[y[:, None], x]

    rgb = state.pixels[rows[:, None], cols]
    light = rgb @ np.array([.2126, .7152, .0722], np.float32)
    foreground = labels(person) == 1
    classes = labels(skin)
    face_skin = foreground & (classes == 2)
    readings = []
    for face in faces.regions:
        top, bottom = np.searchsorted(rows, [face.top, face.bottom])
        left, right = np.searchsorted(cols, [face.left, face.right])
        area = np.s_[top:bottom, left:right]
        selected = face_skin[area]
        if face.mask:
            packed = np.frombuffer(face.mask, np.uint8)
            mask = np.unpackbits(packed, count=face.mask_width * face.mask_height)
            y = (2 * (rows[top:bottom] - face.top) + 1) * face.mask_height // (2 * (face.bottom - face.top))
            x = (2 * (cols[left:right] - face.left) + 1) * face.mask_width // (2 * (face.right - face.left))
            selected = selected & mask.reshape(face.mask_height, face.mask_width)[y[:, None], x].astype(bool)
        values = light[area][selected]
        usable = values[(values > .003) & (values < .985)]
        if len(usable) < max(12, len(values) * .5):
            continue
        mid, upper = np.percentile(usable, [50, 85])
        clipped = np.mean(rgb[area][selected].max(axis=1) >= 1)
        readings.append((float(mid), float(upper), float(clipped)))

    def measure(region):
        samples = light[region]
        return float(np.median(samples)) if len(samples) >= 12 else None

    details = dict(detected_faces=len(faces.regions), metered_faces=len(readings),
                   body_luminance=measure(foreground & (classes == 1)),
                   person_luminance=measure(foreground), background_luminance=measure(~foreground))
    return readings, details


def _estimate(mid, upper, details):
    # The median and lit skin must agree. A dark side of a face alone is not
    # evidence of underexposure. Approach both edges of the neutral band smoothly.
    if mid < .27 and upper < .38:
        shift = min(log2(.27 / mid), log2(.38 / upper))
        body = details["body_luminance"]
        person = details["person_luminance"]
        background = details["background_luminance"]
        # Additional evidence for a backlit portrait. Avoid a strong lift based
        # on dark clothing alone, or a full correction in intentional low light.
        if background is not None and person is not None and background > max(mid, person) * 1.5:
            shift *= 1.5 if body is not None and body < .2 else 1.25
        elif background is not None and background < .08:
            shift *= .5
        return shift
    if mid > .43 and upper > .60:
        return -min(log2(mid / .43), 1.5 * log2(upper / .60))
    return 0.


class PortraitExposure(ToneMapper):
    def process(self, state):
        get = self.stage.parameter
        if not get("strength"):
            self.runtime.emit("PORTRAIT_EXPOSURE_UNCHANGED", "Portrait exposure strength is zero.")
            return state
        faces = state.entry(FACE_REGIONS.key).value
        person = state.entry(PERSON_FOREGROUND.key).value
        skin = state.entry(EXPOSED_SKIN.key).value
        readings, details = _measure(state, faces, person, skin)
        if not readings:
            self.runtime.emit("PORTRAIT_EXPOSURE_NO_SAMPLE",
                              "No reliable facial skin inside the detected people. Check the three analysis "
                              "previews or adjust Shadows and Highlights manually. Photo unchanged.",
                              level="WARNING", result_caption="No usable face · unchanged", **details)
            return state
        shifts = [_estimate(mid, upper, details) for mid, upper, _ in readings]
        details.update(face_luminance=median(m for m, _, _ in readings),
                       face_highlights=median(h for _, h, _ in readings),
                       clipped_fraction=max(c for _, _, c in readings))
        if min(shifts) < 0 < max(shifts):
            self.runtime.emit("PORTRAIT_EXPOSURE_MIXED",
                              "Faces need opposite corrections. Review the lighting. Photo unchanged.",
                              level="WARNING", result_caption="Mixed face lighting · unchanged", **details)
            return state
        requested = median(shifts)
        strength = get("strength")
        low, high = -get("max_darken"), get("max_brighten")
        ev = strength * min(high, max(low, requested))
        count = "1 face" if len(readings) == 1 else f"{len(readings)} faces"
        details.update(requested_ev=requested, applied_ev=ev,
                       result_caption=f"Portrait exposure · {ev:+.2f} EV · {count}")
        if not ev:
            self.runtime.emit("PORTRAIT_EXPOSURE_UNCHANGED",
                              "Facial lighting is within range or the correction limit is zero.", **details)
            return state
        if details["clipped_fraction"] >= .05:
            self.runtime.emit("PORTRAIT_EXPOSURE_CLIPPED",
                              "A facial color channel is already clipped. Check highlight detail at 100%.",
                              level="WARNING", clipped_fraction=details["clipped_fraction"])

        # Keep a single lighting adjustment for the group. Suppress the darkest
        # tones on a lift and protect dark clothing when bringing down highlights.
        shadows, highlights = get("shadow_recovery"), get("highlight_compression")
        if ev > 0:
            weights = (.35, .86 + .48 * shadows, 1, .53 * (1 - .5 * highlights), .05)
        else:
            weights = (.04, .18 * (1 - shadows), .62, .8 + .26 * highlights, .8 + .26 * highlights)
        stops = [min(high * strength, max(low * strength, ev * weight)) for weight in weights]
        background = details["background_luminance"] or 0
        result = self.render(state, stops, person=person, protection=get("background_protection"),
                             white_background=min(1., max(0., (background - .75) / .2)),
                             preserve_detail=get("preserve_detail"), protect_clipping=get("protect_clipping"))
        self.runtime.emit("PORTRAIT_EXPOSURE_APPLIED", "Adjusted exposure using the detected faces.", **details)
        return result
