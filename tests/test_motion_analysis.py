"""Known translations, conservative non-detection and Wiener context across photos."""

from dataclasses import replace
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from retouching_tool.application.service import ApplicationService
from retouching_tool.application.pipeline_service import PipelineService
from retouching_tool.cli import LaunchOptions
from retouching_tool.config import load_config
from retouching_tool.diagnostics.service import Diagnostics
from retouching_tool.errors import RetouchingError
from retouching_tool.imaging.transfer import encode_srgb_strip
from retouching_tool.operations.deconvolution import WIENER
from retouching_tool.operations.motion_analysis import AUTO_MOTION, DESCRIPTOR, estimate_motion
from retouching_tool.pipeline.definition import StageDefinition, parse_pipeline
from retouching_tool.pipeline.executor import StageRuntime, StageSession
from retouching_tool.pipeline.image_state import MOTION_BLUR, ImageState, MotionEstimate, SourceMetadata
from retouching_tool.storage.artifact_codec import decode_context, encode_context


def translated(pixels, dy, dx, radius=3):
    return np.mean([np.roll(pixels, (dy * i, dx * i), axis=(0, 1)) for i in range(-radius, radius+1)], axis=0)


class MotionAnalysisTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.log = Mock()
        self.editor = PipelineService(self.root, "directml", self.log, pytorch_backend="cpu")
        self.pixels = np.random.default_rng(42).random((192, 240, 3), dtype=np.float32)

    def session(self, descriptor, **settings):
        stage = StageDefinition("step", descriptor.operation, 1, True, tuple(settings.items()))
        device = descriptor.execution_backend("directml", "cpu")
        runtime = StageRuntime(self.log, device, self.root, "job", stage)
        return StageSession(self.editor.registry, self.editor.catalog, runtime)

    def test_native_clockwise_direction_and_length(self):
        for dy, dx, degrees in ((0, 1, 0), (1, 0, 90), (1, 1, 45), (1, -1, 135)):
            with self.subTest(angle=degrees):
                value, signal = estimate_motion(translated(self.pixels, dy, dx))
                self.assertGreater(signal, 0)
                self.assertAlmostEqual(value.angle_degrees, degrees, delta=1)
                self.assertAlmostEqual(value.length_px, 7 * np.hypot(dy, dx), delta=.25)

    def test_small_patches_include_both_sides_of_the_last_trough(self):
        for size in (96, 97, 114, 115):
            with self.subTest(height=size):
                estimate, _ = estimate_motion(translated(self.pixels[:size], 0, 1))
                self.assertEqual(estimate.angle_degrees, 0)
                self.assertAlmostEqual(estimate.length_px, 7, delta=.25)

    def test_long_streak_uses_first_minimum_instead_of_shorter_harmonic(self):
        for radius in (6, 8, 9):
            estimate, _ = estimate_motion(translated(self.pixels, 0, 1, radius))
            self.assertEqual(estimate.angle_degrees, 0)
            self.assertAlmostEqual(estimate.length_px, radius * 2 + 1, delta=.35)

    def test_ambiguous_insufficient_and_out_of_range_never_produce_a_kernel(self):
        mixed = np.concatenate([translated(self.pixels, 0, 1), translated(self.pixels, 1, 0)])
        checks = [self.pixels, self.pixels[:1], np.full_like(self.pixels, .3), mixed,
                  translated(self.pixels, 0, 1, radius=12)]
        for pixels in checks:
            with self.subTest(size=pixels.shape):
                value, score = estimate_motion(pixels)
                self.assertTrue(value.reason)
                self.assertEqual((score, value.length_px, value.angle_degrees), (0, None, None))

    def test_measurement_provenance_replacement_and_strict_codec(self):
        meta = SourceMetadata("src", exif=b"capture")
        state = ImageState.from_pixels(translated(self.pixels, 1, 1), meta, pixel_revision=3, geometry_revision=2)
        with self.session(DESCRIPTOR) as analysis:
            measured = analysis.process(state, image_id="photo")
            entry, = measured.context
            self.assertEqual((entry.spec, entry.source_id, entry.pixel_revision, entry.geometry_revision),
                             (MOTION_BLUR, "src", 3, 2))
            self.assertEqual(entry.producer_settings_hash, analysis.runtime.stage.identity)
            self.assertIs(measured.pixels, state.pixels)
            self.assertIs(measured.metadata, meta)
            flat = ImageState.from_pixels(np.zeros_like(self.pixels), meta, pixel_revision=4,
                                          geometry_revision=2, context=measured.context)
            new, = analysis.process(flat, image_id="photo").context
            self.assertEqual(new.value.reason, "insufficient detail")
        for item in (entry, new):
            self.assertEqual(decode_context(encode_context(item)), item)
        for change in (dict(length_px=0), dict(angle_degrees=180), dict(angle_degrees=float("nan")),
                       dict(patches=True), dict(reason="ambiguous motion"), dict(extra=True)):
            malformed = encode_context(entry)
            malformed["value"]["data"].update(change)
            with self.assertRaises(ValueError):
                decode_context(malformed)
        with self.assertRaises(ValueError):
            replace(entry, value=(7., 45.))
        with self.assertRaises(ValueError):
            replace(entry, producer_settings_hash="")
        with self.assertRaises(ValueError):
            replace(entry, spec=replace(MOTION_BLUR, version=2))
        with self.assertRaises(ValueError):
            MotionEstimate(None, None, 4)

    def test_auto_requires_enabled_upstream_producer_and_preserves_manual_parameters(self):
        editor = self.editor
        stage, = editor.add_operation(WIENER.operation, 1).stages
        key = stage.stage.id
        editor.set_parameters(key, dict(blur_type="Motion", length=12, angle=80))
        self.assertTrue(editor.status.executable)
        self.assertFalse(editor.set_parameter(key, "blur_type", AUTO_MOTION).executable)
        self.assertIn(DESCRIPTOR.title, editor.guidance(key).fix)
        producer = editor.add_operation(DESCRIPTOR.operation, 1).stages[-1].stage.id
        self.assertFalse(editor.status.executable)
        self.assertTrue(editor.reorder([producer, key]).executable)
        definition = editor.status.definition
        self.assertEqual(parse_pipeline(definition.to_json(), editor.registry), definition)
        self.assertFalse(editor.set_enabled(producer, False).executable)
        self.assertTrue(editor.set_parameter(key, "blur_type", "Motion").executable)
        self.assertEqual(editor.status.stages[-1].stage.parameter("angle"), 80)
        self.assertEqual(editor.status.stages[-1].stage.parameter("length"), 12)

    def test_auto_matches_manual_each_time_and_does_not_reuse_previous_kernel(self):
        with self.session(DESCRIPTOR) as detect, self.session(WIENER, blur_type=AUTO_MOTION, blend=.6) as auto:
            for i, pixels in enumerate((translated(self.pixels, 0, 1), np.zeros_like(self.pixels),
                                        translated(self.pixels, 1, 0))):
                photo = str(i)
                original = ImageState.from_pixels(pixels, SourceMetadata(photo))
                measured = detect.process(original, image_id=photo)
                actual = auto.process(measured, image_id=photo)
                estimate = measured.entry(MOTION_BLUR.key).value
                if i == 1:
                    self.assertIs(actual.pixels, original.pixels)
                    self.assertEqual(actual.pixel_revision, 0)
                    warning = next(c for c in self.log.emit.call_args_list if c.args[0] == "WIENER_MOTION_SKIPPED")
                    self.assertEqual((warning.kwargs["level"], warning.kwargs["image_id"]), ("WARNING", photo))
                    continue
                with self.session(WIENER, blur_type="Motion", length=estimate.length_px,
                                  angle=estimate.angle_degrees, blend=.6) as manual:
                    expected = manual.process(original, image_id=photo)
                self.assertEqual(actual.pixel_revision, 1)
                np.testing.assert_array_equal(actual.pixels, expected.pixels)
                self.assertLess(np.mean((actual.pixels-self.pixels)**2), np.mean((pixels-self.pixels)**2))
                for stale in (original, replace(measured, metadata=SourceMetadata("other")),
                              replace(measured, geometry_revision=1)):
                    with self.assertRaises(RetouchingError) as caught:
                        auto.process(stale, image_id=photo)
                    self.assertEqual(caught.exception.code, "CONTEXT_REQUIRED")

    def test_analysis_failure_is_actionable_and_correlated(self):
        failure = MemoryError("Cannot allocate FFT buffer")
        with self.session(DESCRIPTOR) as session, patch("numpy.fft.fft2", side_effect=failure):
            with self.assertRaises(RetouchingError) as caught:
                session.process(ImageState.from_pixels(self.pixels, SourceMetadata("src")), image_id="photo")
            self.assertEqual(caught.exception.code, "MOTION_ANALYSIS_FAILED")
            self.assertIs(caught.exception.__cause__, failure)
            event = self.log.emit.call_args
            self.assertEqual(event.args[0], "STAGE_PROCESS_FAILED")
            self.assertTrue(event.kwargs["exc_info"])
            self.assertEqual((event.kwargs["job_id"], event.kwargs["stage_instance_id"], event.kwargs["image_id"]),
                             ("job", "step", "photo"))

    def test_preview_and_both_batch_modes_keep_distinct_measurements(self):
        diagnostics = Diagnostics(self.root/"logs", console=io.StringIO())
        self.addCleanup(diagnostics.close)
        app = ApplicationService(self.root, load_config(self.root), diagnostics)
        app.startup(LaunchOptions((), None, None), "directml", pytorch_backend="cpu")
        ed = app.pipeline_service
        ed.add_operation(DESCRIPTOR.operation, 1)
        stage = ed.add_operation(WIENER.operation, 1).stages[-1].stage
        ed.set_parameter(stage.id, "blur_type", AUTO_MOTION)
        folder = self.root/"input"
        folder.mkdir()
        pixels = .1 + .75 * self.pixels
        for i, source in enumerate((translated(pixels, 0, 1), np.full_like(pixels, .25),
                                    translated(pixels, 1, 0))):
            Image.fromarray(encode_srgb_strip(source)).save(folder/f"{i}.jpg", quality=97, subsampling=0)
        index = app.batch_service.index((folder,))
        for photo, expected in zip(index.images, (0, None, 90), strict=True):
            preview = app.preview_service.picture(index, photo.image_id, "preview", stage_id=stage.id,
                                                  through_stage=True)
            self.assertEqual(preview.context[0].value.angle_degrees, expected)
            self.assertEqual(preview.original.rgb == preview.result.rgb, expected is None)
            self.assertEqual(bool(preview.stage_warning), expected is None)
        with self.assertRaises(RetouchingError) as caught:
            app.preview_service.picture(index, index.images[0].image_id, "standalone", stage_id=stage.id)
        self.assertEqual(caught.exception.code, "PREVIEW_CONTEXT_REQUIRED")
        results = []
        for mode in ("sequential", "staged"):
            target = self.root/mode
            job = app.job_service.run(app.job_service.create(index, target, mode=mode))
            self.assertEqual(job.status, "completed")
            frames = []
            for photo in index.images:
                with Image.open(target/photo.path.name) as image:
                    frames.append(image.tobytes())
            results.append(frames)
        self.assertEqual(*results)
