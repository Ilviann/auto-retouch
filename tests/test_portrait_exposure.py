"""Tone-curve, portrait metering, mask and preset contracts on local fixtures."""

from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import numpy as np

from retouching_tool.application.pipeline_service import PipelineService
from retouching_tool.errors import RetouchingError
from retouching_tool.operations.portrait_exposure import DESCRIPTOR as AUTO
from retouching_tool.operations.tone_mapping import DESCRIPTOR as MANUAL
from retouching_tool.pipeline.assets import ModelCatalog
from retouching_tool.pipeline.definition import StageDefinition, parse_pipeline
from retouching_tool.pipeline.executor import StageRuntime, StageSession
from retouching_tool.pipeline.image_state import (
    EXPOSED_SKIN, FACE_REGIONS, PERSON_FOREGROUND, ContextEntry, ExposedSkinMask, FaceRegion,
    FaceRegions, ImageState, PersonForegroundMask, SourceMetadata,
)
from retouching_tool.pipeline.registry import application_registry


PRESET = Path(__file__).resolve().parents[1] / "pipelines" / "Portrait Exposure Test.json"


def portrait(value=.12, background=.65, *, other=None):
    pixels = np.full((41, 79, 3), background, np.float32)
    pixels[:, :40] = .025
    pixels[5:25, 4:24] = value
    skin = np.zeros(pixels.shape[:2], np.uint8)
    skin[5:25, 4:24] = 2
    skin[28:34, 4:24] = 1
    people = np.zeros_like(skin)
    people[:, :40] = 1
    boxes = [FaceRegion(2, 3, 26, 26)]
    if other is not None:
        pixels[5:21, 48:64] = other
        skin[5:21, 48:64] = 2
        people[:, 44:70] = 1
        boxes.append(FaceRegion(48, 5, 64, 21))
    context = tuple(ContextEntry(spec, spec.key, "fixture", 1, 0, 3, 79, 41, data,
                                 source_id="photo", producer_settings_hash="a" * 64, model_ref="fixture")
                    for spec, data in ((FACE_REGIONS, FaceRegions(tuple(boxes))),
                                       (PERSON_FOREGROUND, PersonForegroundMask(79, 41, people.tobytes())),
                                       (EXPOSED_SKIN, ExposedSkinMask(79, 41, skin.tobytes()))))
    return ImageState.from_pixels(pixels, SourceMetadata("photo", exif=b"capture"), context=context,
                                  geometry_revision=3)


class PortraitExposureTests(unittest.TestCase):
    def setUp(self):
        self.log = Mock()
        self.registry = application_registry()

    def session(self, descriptor, backend="cpu", **settings):
        stage = StageDefinition("tone", descriptor.operation, 1, True, tuple(settings.items()))
        runtime = StageRuntime(self.log, backend, Path("models"), "job", stage)
        return StageSession(self.registry, ModelCatalog(), runtime)

    def process(self, state, descriptor=AUTO, **settings):
        with self.session(descriptor, **settings) as session:
            return session.process(state, image_id="photo")

    def event(self, code):
        return [call.kwargs for call in self.log.emit.call_args_list if call.args[0] == code][-1]

    def test_manual_ranges_neutral_input_and_blending(self):
        zones = np.array([0, 2**-8, 2**-5, .18, .5, 1], np.float32)
        pixels = np.broadcast_to(np.repeat(zones, 15)[None, :, None], (1, 90, 3))
        state = ImageState.from_pixels(pixels, SourceMetadata("ramp"))
        self.assertIs(self.process(state, MANUAL).pixels, state.pixels)
        for name, index in (("blacks", 1), ("shadows", 2), ("highlights", 4), ("whites", 5)):
            with self.subTest(name=name):
                output = self.process(state, MANUAL, **{name: -80}).pixels[0, 7::15, 0]
                self.assertLess(output[index], zones[index])
                self.assertEqual(output[5 if index < 4 else 1], zones[5 if index < 4 else 1])
        contrast = self.process(state, MANUAL, contrast=60).pixels[0, 7::15, 0]
        self.assertLess(contrast[2], zones[2])
        self.assertGreater(contrast[4], zones[4])
        half = self.process(state, MANUAL, exposure=-1, blend=.5)
        np.testing.assert_allclose(half.pixels, pixels * .75, atol=1e-6)
        single = ImageState.from_pixels(np.array([[[.4, .2, .15]]], np.float32), state.metadata)
        bright = self.process(single, MANUAL, exposure=3)
        self.assertGreater(bright.pixels.min(), .15)
        self.assertLess(bright.pixels.max(), 1)
        np.testing.assert_allclose(bright.pixels / single.pixels, bright.pixels[0, 0, 0] / .4, rtol=2e-6)

    def test_direction_limits_foreground_and_retained_context(self):
        for value, background, sign in ((.12, .65, 1), ((1, .77, .57), 1, -1)):
            with self.subTest(value=value):
                state = portrait(value, background)
                result = self.process(state, max_darken=.5, max_brighten=.5, background_protection=1)
                self.assertIs(state.metadata, result.metadata)
                self.assertEqual((result.context, result.geometry_revision, result.pixel_revision), (state.context, 3, 1))
                self.assertFalse(result.pixels.flags.writeable)
                np.testing.assert_array_equal(result.pixels[:, 40:], state.pixels[:, 40:])
                ratio = result.pixels[15, 14] / state.pixels[15, 14]
                self.assertTrue(((ratio - 1) * sign > 0).all())
                np.testing.assert_allclose(ratio, ratio[0], atol=1e-6)
                self.assertLessEqual(np.abs(np.log2(result.pixels / state.pixels)).max(), .40001)
                event = self.event("PORTRAIT_EXPOSURE_APPLIED")
                self.assertEqual((event["applied_ev"], event["image_id"], event["stage_instance_id"]),
                                 (sign * .4, "photo", "tone"))
                self.assertIn(f"{sign * .4:+.2f}", event["result_caption"])
                if sign < 0:
                    self.assertEqual(self.event("PORTRAIT_EXPOSURE_CLIPPED")["level"], "WARNING")
                unprotected = self.process(state, background_protection=0)
                self.assertNotEqual(unprotected.pixels[10, 70, 0], state.pixels[10, 70, 0])

    def test_remeasure_in_staged_pass_and_no_op_for_balanced_or_mixed_faces(self):
        with self.session(AUTO) as session:
            engine = session.operation
            for value, direction in ((.10, 1), (.31, 0), (.76, -1)):
                state = portrait(value)
                output = session.process(state, image_id=str(value))
                self.assertEqual(np.sign(output.pixels[12, 12, 0] - state.pixels[12, 12, 0]), direction)
                if direction == 0:
                    self.assertIs(output.pixels, state.pixels)
            self.assertEqual(sum(call.args[0] == "TONE_SESSION_READY" for call in self.log.emit.call_args_list), 1)
        self.assertIsNone(engine.session)
        group = portrait(.09, other=.73)
        self.assertIs(self.process(group).pixels, group.pixels)
        self.assertEqual(self.event("PORTRAIT_EXPOSURE_MIXED")["level"], "WARNING")
        for kwargs in ({"strength": 0}, {"max_brighten": 0}, {"blend": 0}):
            state = portrait()
            self.assertIs(self.process(state, **kwargs).pixels, state.pixels)

    def test_missing_stale_empty_and_excluded_face_samples(self):
        state = portrait()
        for invalid in (replace(state, geometry_revision=4), replace(state, metadata=SourceMetadata("other")),
                        *(replace(state, context=tuple(e for e in state.context if e is not omitted))
                          for omitted in state.context)):
            with self.assertRaises(RetouchingError) as error:
                self.process(invalid)
            self.assertEqual(error.exception.code, "CONTEXT_REQUIRED")
        for index, value in ((0, FaceRegions(())), (1, PersonForegroundMask(1, 1, b"\0")),
                             (2, ExposedSkinMask(1, 1, b"\1")),
                             (0, FaceRegions((FaceRegion(0, 0, 79, 41, 2, 1, b"\x40"),)))):
            entries = list(state.context)
            entries[index] = replace(entries[index], value=value)
            result = self.process(replace(state, context=tuple(entries)))
            self.assertIs(result.pixels, state.pixels)
            self.assertEqual(self.event("PORTRAIT_EXPOSURE_NO_SAMPLE")["level"], "WARNING")
        for value in (0., 1.):
            clipped = portrait(value)
            self.assertIs(self.process(clipped).pixels, clipped.pixels)

    def test_tile_edges_and_white_fringe_protection(self):
        state = portrait(.72, 1)
        # Overextended foreground mask with a white strip inside its boundary.
        entry = replace(state.context[1], value=PersonForegroundMask(4, 1, b"\1\1\1\0"))
        state = replace(state, context=(state.context[0], entry, state.context[2]))
        for descriptor, options in ((AUTO, dict(background_protection=1)),
                                    (MANUAL, dict(shadows=65, highlights=-70, contrast=10))):
            original = self.process(state, descriptor, **options)
            with patch("retouching_tool.operations.tone_mapping.TILE_SIZE", 13):
                tiled = self.process(state, descriptor, **options)
            np.testing.assert_allclose(tiled.pixels, original.pixels, rtol=0, atol=2e-6)
            if descriptor == AUTO:
                np.testing.assert_array_equal(tiled.pixels[:, 40:], state.pixels[:, 40:])

    def test_texture_clipping_options_and_shadow_highlight_weights(self):
        state = portrait()
        rgb = state.pixels.copy()
        rgb[6:23:2, 5:23] *= .8
        rgb[10, 9] = [.98, .5, .4]
        state = ImageState.from_pixels(rgb, state.metadata, context=state.context, geometry_revision=3)
        normal = self.process(state).pixels
        unprotected = self.process(state, protect_clipping=False, preserve_detail=False).pixels
        self.assertLess(normal[10, 9, 0], 1)
        self.assertEqual(unprotected[10, 9, 0], 1)
        self.assertGreater(normal[30, 12, 0], self.process(state, shadow_recovery=0).pixels[30, 12, 0])
        self.assertFalse(np.array_equal(normal[11:19], self.process(state, preserve_detail=False).pixels[11:19]))
        bright = portrait(.75)
        self.assertLess(self.process(bright).pixels[12, 12, 0],
                        self.process(bright, highlight_compression=0).pixels[12, 12, 0])

    def test_preset_portability_disabled_producers_and_invalid_edits(self):
        raw = json.loads(PRESET.read_text(encoding="utf-8"))
        pipeline = parse_pipeline(raw, self.registry)
        self.assertEqual(parse_pipeline(pipeline.to_json(), self.registry, frozen=True), pipeline)
        self.assertTrue(all(stage.enabled for stage in pipeline.stages))
        self.assertEqual([s.operation for s in pipeline.stages[4:6]], [AUTO.operation, MANUAL.operation])
        editor = PipelineService(Path("models"), "directml", self.log, pytorch_backend="cpu")
        with patch.object(editor.catalog, "check", return_value=()):
            self.assertTrue(editor.load_data(raw).executable)
            for producer in pipeline.stages[1:4]:
                status = editor.set_enabled(producer.id, False)
                self.assertEqual(status.stages[4].state, "blocked")
                self.assertTrue(editor.set_enabled(producer.id, True).executable)
            for stage, name, invalid in ((4, "max_darken", -1), (4, "protect_clipping", 0),
                                         (5, "highlights", -101), (5, "exposure", float("nan"))):
                with self.assertRaises(RetouchingError):
                    editor.set_parameter(pipeline.stages[stage].id, name, invalid)
                self.assertEqual(editor.status.definition, pipeline)

    def test_device_failure_is_correlated_and_never_retried_on_another_backend(self):
        with (patch("retouching_tool.operations.tone_mapping.open_session",
                    side_effect=RuntimeError("test device failed")) as opened,
              self.assertRaisesRegex(RuntimeError, "test device failed"),
              self.session(AUTO, backend="cuda") as session):
            session.process(portrait(), image_id="photo")
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(opened.call_args.args[1], "cuda")
        event = self.event("STAGE_PROCESS_FAILED")
        self.assertEqual((event["job_id"], event["image_id"], event["stage_instance_id"], event["exc_info"]),
                         ("job", "photo", "tone", True))
