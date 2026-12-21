"""Known blur kernels, conditional analysis inputs and per-photo deconvolution."""

from dataclasses import replace
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from retouching_tool.application.job_service import JobControl
from retouching_tool.application.pipeline_service import PipelineService
from retouching_tool.application.service import ApplicationService
from retouching_tool.cli import LaunchOptions
from retouching_tool.config import load_config
from retouching_tool.diagnostics.service import Diagnostics
from retouching_tool.errors import RetouchingError
from retouching_tool.imaging.transfer import encode_srgb_strip
from retouching_tool.jobs.journal import JobJournal
from retouching_tool.operations.deconvolution import RICHARDSON_LUCY, WIENER
from retouching_tool.operations.defocus_analysis import AUTO_DEFOCUS, DESCRIPTOR, FACES, estimate_defocus
from retouching_tool.operations.motion_analysis import AUTO_MOTION
from retouching_tool.pipeline.definition import StageDefinition, parse_pipeline
from retouching_tool.pipeline.executor import StageRuntime, StageSession
from retouching_tool.pipeline.image_state import (
    DEFOCUS_BLUR, FACE_REGIONS, ContextEntry, DefocusEstimate, FaceRegion, FaceRegions, ImageState, SourceMetadata,
)
from retouching_tool.storage.artifact_codec import decode_context, encode_context


def gaussian(pixels, radius):
    extent = int(np.ceil(3 * radius))
    offsets = np.arange(-extent, extent + 1)
    weights = np.exp(-.5 * (offsets / radius)**2)
    for axis in (0, 1):
        pixels = sum(float(w) * np.roll(pixels, offset, axis)
                     for offset, w in zip(offsets, weights / weights.sum(), strict=True))
    return pixels


class DefocusAnalysisTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.log = Mock()
        self.editor = PipelineService(self.root, "directml", self.log, pytorch_backend="cpu")
        self.pixels = np.random.default_rng(42).random((256, 256, 3), dtype=np.float32)
        self.meta = SourceMetadata("src", exif=b"capture")

    def session(self, descriptor, **settings):
        stage = StageDefinition("step", descriptor.operation, 1, True, tuple(settings.items()))
        device = descriptor.execution_backend("directml", "cpu")
        runtime = StageRuntime(self.log, device, self.root, "job", stage)
        return StageSession(self.editor.registry, self.editor.catalog, runtime)

    def test_gaussian_texture_and_isolated_edges_at_native_scale(self):
        blocks = self.pixels[:12, :12].repeat(20, axis=0).repeat(20, axis=1)
        for source in (self.pixels, blocks):
            for radius in (1, 1.5, 2, 3, 4, 5):
                with self.subTest(size=len(source), radius=radius):
                    result, signal = estimate_defocus(gaussian(source, radius))
                    self.assertGreater(signal, 0)
                    self.assertAlmostEqual(result.radius_px, radius, delta=.25)

    def test_initial_spectral_fluctuations_do_not_hide_a_gaussian_falloff(self):
        for size in (96, 132, 234):
            with self.subTest(size=size):
                source = np.random.default_rng(size).random((size, size, 3), dtype=np.float32)
                estimate, _ = estimate_defocus(gaussian(source, 1.5))
                self.assertAlmostEqual(estimate.radius_px, 1.5, delta=.2)

    def test_circular_blur_is_converted_to_equivalent_gaussian_sigma(self):
        for radius in (3, 4, 6):
            with self.subTest(radius=radius):
                blurred = np.mean([np.roll(self.pixels, (x, y), axis=(0, 1))
                                   for x in range(-radius, radius+1) for y in range(-radius, radius+1)
                                   if x*x + y*y <= radius*radius], axis=0)
                estimate, _ = estimate_defocus(blurred)
                self.assertAlmostEqual(estimate.radius_px, radius/2, delta=.2)

    def test_flat_sharp_motion_mixed_and_unsupported_are_inconclusive(self):
        motion = np.mean([np.roll(self.pixels, x, axis=1) for x in range(7)], axis=0)
        mixed = np.concatenate([self.pixels, gaussian(self.pixels, 2.)])
        for pixels in (self.pixels, self.pixels[:95], np.zeros_like(self.pixels), mixed,
                       motion, gaussian(self.pixels, 6.)):
            result, signal = estimate_defocus(pixels)
            self.assertTrue(result.reason)
            self.assertEqual((result.radius_px, signal), (None, 0))
        self.assertEqual(estimate_defocus(motion)[0].reason, "directional motion")

    def test_face_measurement_respects_boxes_empty_input_and_disagreement(self):
        scene = np.concatenate([gaussian(self.pixels, 1.), gaussian(self.pixels, 3.)], axis=1)
        state = ImageState.from_pixels(scene, self.meta)
        first = FaceRegion(0, 0, 256, 256)
        second = FaceRegion(256, 0, 512, 256)
        with self.session(DESCRIPTOR, area=FACES) as session:
            with self.assertRaises(RetouchingError) as caught:
                session.process(state, image_id="photo")
            self.assertEqual(caught.exception.code, "CONTEXT_REQUIRED")
            for regions, expected in (((first,), 1.), ((second,), 3.), ((), "no detected faces"),
                                      ((first, second), "inconsistent blur")):
                faces = ContextEntry(FACE_REGIONS, "faces", "analysis.face_detection", 1, 0, 0, 512, 256,
                                     FaceRegions(regions), source_id="src", producer_settings_hash="a"*64)
                result = session.process(replace(state, context=(faces,)), image_id="photo")
                self.assertEqual(result.entry(FACE_REGIONS.key), faces)
                value = result.entry(DEFOCUS_BLUR.key).value
                if isinstance(expected, str):
                    self.assertEqual(value.reason, expected)
                else:
                    self.assertAlmostEqual(value.radius_px, expected, delta=.15)

    def test_measurement_provenance_replacement_and_strict_codec(self):
        original = ImageState.from_pixels(gaussian(self.pixels, 2.), self.meta, pixel_revision=3, geometry_revision=2)
        with self.session(DESCRIPTOR) as session:
            measured = session.process(original, image_id="photo")
            self.assertIs(measured.pixels, original.pixels)
            self.assertIs(measured.metadata, self.meta)
            entry, = measured.context
            self.assertEqual((entry.spec, entry.source_id, entry.pixel_revision, entry.geometry_revision),
                             (DEFOCUS_BLUR, "src", 3, 2))
            self.assertEqual(entry.producer_settings_hash, session.runtime.stage.identity)
            flat = ImageState.from_pixels(np.zeros_like(self.pixels), self.meta, pixel_revision=4,
                                          geometry_revision=2, context=measured.context)
            new, = session.process(flat, image_id="photo").context
            self.assertEqual(new.value.reason, "insufficient detail")
        for value in (entry, new):
            self.assertEqual(decode_context(encode_context(value)), value)
        for change in (dict(radius_px=0), dict(radius_px=6), dict(radius_px=True), dict(radius_px=float("nan")),
                       dict(reason="no clear defocus"), dict(extra=True)):
            malformed = encode_context(entry)
            malformed["value"]["data"].update(change)
            with self.assertRaises(ValueError):
                decode_context(malformed)
        for change in (dict(value=(1.,)), dict(producer_settings_hash=""), dict(confidence=0),
                       dict(spec=replace(DEFOCUS_BLUR, version=2))):
            with self.assertRaises(ValueError):
                replace(entry, **change)
        with self.assertRaises(ValueError):
            DefocusEstimate(None)

    def test_choice_dependencies_and_legacy_settings_round_trip(self):
        editor = self.editor
        first = editor.add_operation(WIENER.operation, 1).stages[-1].stage.id
        second = editor.add_operation(RICHARDSON_LUCY.operation, 1).stages[-1].stage.id
        original = editor.status.definition.to_json()
        self.assertNotIn("blur_type", original["stages"][1]["parameters"])
        self.assertEqual(parse_pipeline(original, editor.registry, frozen=True).to_json(), original)
        for key in (first, second):
            editor.set_parameter(key, "radius", 2.6)
            self.assertFalse(editor.set_parameter(key, "blur_type", AUTO_DEFOCUS).executable)
            self.assertIn(DESCRIPTOR.title, editor.guidance(key).fix)
        producer = editor.add_operation(DESCRIPTOR.operation, 1).stages[-1].stage.id
        self.assertFalse(editor.status.executable)
        self.assertTrue(editor.reorder([producer, first, second]).executable)
        definition = editor.status.definition
        self.assertEqual(parse_pipeline(definition.to_json(), editor.registry), definition)
        self.assertFalse(editor.set_parameter(producer, "area", FACES).executable)
        self.assertIn("Face detection", editor.guidance(producer).fix)
        self.assertTrue(editor.set_parameter(producer, "area", "Whole image").executable)
        self.assertFalse(editor.set_parameter(first, "blur_type", AUTO_MOTION).executable)
        self.assertTrue(editor.set_parameter(first, "blur_type", AUTO_DEFOCUS).executable)
        self.assertFalse(editor.set_enabled(producer, False).executable)
        for key in (first, second):
            editor.set_parameter(key, "blur_type", "Gaussian")
        self.assertTrue(editor.status.executable)
        self.assertEqual([s.stage.parameter("radius") for s in editor.status.stages[1:]], [2.6, 2.6])

    def test_each_consumer_matches_manual_and_forgets_the_previous_radius(self):
        for descriptor, options in ((WIENER, dict(noise=.4)), (RICHARDSON_LUCY, dict(iterations=2))):
            with self.session(DESCRIPTOR) as detect, self.session(
                    descriptor, blur_type=AUTO_DEFOCUS, radius=4., blend=.7, **options) as auto:
                for i, radius in enumerate((1., None, 2.)):
                    pixels = gaussian(self.pixels, radius) if radius else np.zeros_like(self.pixels)
                    original = ImageState.from_pixels(pixels, SourceMetadata(str(i)))
                    measured = detect.process(original, image_id=str(i))
                    actual = auto.process(measured, image_id=str(i))
                    self.assertIs(actual.metadata, original.metadata)
                    self.assertEqual(actual.context, measured.context)
                    if radius is None:
                        self.assertIs(actual.pixels, original.pixels)
                        self.assertEqual(actual.pixel_revision, 0)
                        warning = [c for c in self.log.emit.call_args_list if c.args[0] == "DEFOCUS_SKIPPED"][-1]
                        self.assertEqual((warning.kwargs["level"], warning.kwargs["image_id"]), ("WARNING", str(i)))
                        continue
                    value = measured.entry(DEFOCUS_BLUR.key).value
                    with self.session(descriptor, radius=value.radius_px, blend=.7, **options) as manual:
                        expected = manual.process(original, image_id=str(i))
                    np.testing.assert_array_equal(actual.pixels, expected.pixels)
                    self.assertEqual(actual.pixel_revision, 1)
                    self.assertLess(np.mean((actual.pixels-self.pixels)**2), np.mean((pixels-self.pixels)**2))
                    for invalid in (original, replace(measured, metadata=self.meta), replace(measured, geometry_revision=1)):
                        with self.assertRaises(RetouchingError) as caught:
                            auto.process(invalid, image_id=str(i))
                        self.assertEqual(caught.exception.code, "CONTEXT_REQUIRED")

    def test_failure_retains_correlated_cause(self):
        failure = MemoryError("Cannot allocate FFT buffer")
        with self.session(DESCRIPTOR) as session, patch("numpy.fft.fft2", side_effect=failure):
            with self.assertRaises(RetouchingError) as caught:
                session.process(ImageState.from_pixels(self.pixels, self.meta), image_id="photo")
            self.assertEqual(caught.exception.code, "DEFOCUS_ANALYSIS_FAILED")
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
        ed.set_parameter(stage.id, "blur_type", AUTO_DEFOCUS)
        folder = self.root/"input"
        folder.mkdir()
        pixels = .1 + .75 * self.pixels
        for i, source in enumerate((gaussian(pixels, 1.), np.full_like(pixels, .25),
                                    gaussian(pixels, 2.))):
            Image.fromarray(encode_srgb_strip(source)).save(folder/f"{i}.jpg", quality=97, subsampling=0)
        index = app.batch_service.index((folder,))
        for photo, expected in zip(index.images, (1., None, 2.), strict=True):
            preview = app.preview_service.picture(index, photo.image_id, "preview", stage_id=stage.id,
                                                  through_stage=True)
            radius = preview.context[0].value.radius_px
            if expected is None:
                self.assertIsNone(radius)
            else:
                self.assertAlmostEqual(radius, expected, delta=.35)
            self.assertEqual(preview.original.rgb == preview.result.rgb, expected is None)
            self.assertEqual(bool(preview.stage_warning), expected is None)
        with self.assertRaises(RetouchingError) as caught:
            app.preview_service.picture(index, index.images[0].image_id, "standalone", stage_id=stage.id)
        self.assertEqual(caught.exception.code, "PREVIEW_CONTEXT_REQUIRED")
        results = []
        for mode in ("sequential", "staged"):
            target = self.root/mode
            job_id = app.job_service.create(index, target, mode=mode)
            if mode == "staged":
                control = JobControl()
                commit = JobJournal.commit_stage

                def pause_after_analysis(journal, image_id, stage, ref, warnings):
                    commit(journal, image_id, stage, ref, warnings)
                    if image_id == index.images[-1].image_id and stage == 0:
                        control.pause.set()

                with patch.object(JobJournal, "commit_stage", pause_after_analysis):
                    paused = app.job_service.run(job_id, control=control)
                self.assertEqual(paused.status, "paused")
                with patch("retouching_tool.operations.defocus_analysis.estimate_defocus") as recompute:
                    job = app.job_service.run(job_id)
                    recompute.assert_not_called()
            else:
                job = app.job_service.run(job_id)
            self.assertEqual(job.status, "completed")
            frames = []
            for photo in index.images:
                with Image.open(target/photo.path.name) as image:
                    frames.append(image.tobytes())
            results.append(frames)
        self.assertEqual(*results)
