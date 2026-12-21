"""Manual tone controls and the tiled renderer shared with portrait exposure."""

from ..imaging.skin_matte import matte_strips
from ..pipeline.definition import OperationDescriptor, RangeParameter
from ..pipeline.image_state import ImageState
from .onnx_session import open_session
from .tone_graph import ZONES, tone_graph


DESCRIPTOR = OperationDescriptor(
    "core.shadows_highlights", 1, "Shadows and Highlights",
    parameters=(
        RangeParameter("exposure", "Exposure (EV)", 0, -3, 3, preview_on_change=True),
        *(RangeParameter(name, name.title(), 0, -100, 100, preview_on_change=True)
          for name in ("highlights", "shadows", "whites", "blacks", "contrast")),
    ),
    changes_pixels=True, inference_runtime="onnxruntime", backends=("cpu", "directml", "cuda"),
    description="Adjust exposure and individual tonal ranges across the photo while preserving local detail.")

TILE_SIZE = 512


def _limit_slopes(stops):
    # Limit the steepest compression to 0.2 output stops per input stop.
    # Preserve the range of the proposed gains, including both automatic caps.
    result = list(stops)
    for i in range(1, len(ZONES)):
        result[i] = max(result[i], result[i - 1] - .8 * (ZONES[i] - ZONES[i - 1]))
    return result


class ToneMapper:
    def __init__(self, stage):
        self.stage = stage
        self.session = self.signature = None

    def prepare(self, runtime):
        self.runtime = runtime

    def release(self):
        self.session = self.signature = self.runtime = None

    def render(self, state, stops, *, person=None, protection=0, white_background=0,
               preserve_detail=True, protect_clipping=True):
        import numpy as np

        height, width = min(state.height, TILE_SIZE), min(state.width, TILE_SIZE)
        radius = max(1, min(32, round(min(state.width, state.height) * .006)))
        signature = height, width, radius, person is not None, preserve_detail, protect_clipping
        if signature != self.signature:
            self.session = self.signature = None
            graph = tone_graph(height, width, radius, portrait=person is not None,
                               preserve_detail=preserve_detail, protect_clipping=protect_clipping)
            self.session = open_session(graph, self.runtime.backend)
            self.signature = signature
            self.runtime.emit("TONE_SESSION_READY", "Prepared the local tone curve and edge-aware filter.",
                              radius_px=radius, registered_providers=self.session.get_providers())

        feeds = {"curve": np.asarray(_limit_slopes(stops), np.float32).reshape(1, -1, 1, 1)}
        if person is not None:
            feeds["protection"] = np.asarray([protection], np.float32)
            feeds["white_background"] = np.asarray([white_background], np.float32)
            matte = np.empty((state.height, state.width), np.uint8)
            for top, bottom, strip in matte_strips(person, (state.width, state.height), (1,)):
                matte[top:bottom] = np.asarray(strip)

        halo = 2 * radius
        output = np.empty_like(state.pixels)
        for y in range(0, state.height, height):
            rows = np.arange(y - halo, y + height + halo).clip(0, state.height - 1)
            for x in range(0, state.width, width):
                cols = np.arange(x - halo, x + width + halo).clip(0, state.width - 1)
                indices = rows[:, None], cols
                tile = state.pixels[indices]
                feeds["rgb"] = np.ascontiguousarray(tile.transpose(2, 0, 1)[None])
                if person is not None:
                    feeds["person"] = matte[indices].astype(np.float32)[None, None] / 255
                result, = self.session.run(None, feeds)
                target = output[y:y + height, x:x + width]
                target[:] = result[0, :, :target.shape[0], :target.shape[1]].transpose(1, 2, 0)
        return ImageState.from_pixels(output, state.metadata, pixel_revision=state.pixel_revision + 1,
                                      geometry_revision=state.geometry_revision)


class ShadowsHighlights(ToneMapper):
    def process(self, state):
        settings = {p.name: self.stage.parameter(p.name) for p in DESCRIPTOR.parameters}
        if not any(settings.values()):
            self.runtime.emit("TONE_UNCHANGED", "All tone controls are neutral.")
            return state
        black, shadow, highlight, white, contrast = (
            settings[name] / 100 for name in ("blacks", "shadows", "highlights", "whites", "contrast"))
        # Five exposure offsets at the log-light anchors, from deep black to white.
        # Overlap the two inner ranges to avoid a fixed band through the midtones.
        offsets = (1.5 * black, 1.4 * shadow, .35 * shadow + .2 * highlight, .8 * highlight, .65 * white)
        stops = [settings["exposure"] + offset + .25 * contrast * (zone + 2.5)
                 for zone, offset in zip(ZONES, offsets, strict=True)]
        result = self.render(state, stops)
        self.runtime.emit("TONE_APPLIED", "Adjusted shadows, highlights and exposure.", **settings)
        return result
