"""Native deconvolution and synthetic checkpoint contracts, without downloading models."""

from dataclasses import replace
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from retouching_tool.application.batch import BatchService
from retouching_tool.application.pipeline_service import PipelineService
from retouching_tool.application.preview import PreviewProgress, PreviewService, StagePreviewMode
from retouching_tool.errors import PreviewCancelled, RetouchingError
from retouching_tool.jobs.snapshot import model_manifests
from retouching_tool.operations.deconvolution import RICHARDSON_LUCY, WIENER
from retouching_tool.operations.neural_deblur import (
    DEFOCUS, DEFOCUS_MODEL, MOTION, MOTION_MODEL, NAFNET, NAFNET_MODEL, SIDE, _tiles,
)
from retouching_tool.operations.reference import STATISTICS
from retouching_tool.pipeline.assets import ModelCatalog, ModelManifest
from retouching_tool.pipeline.definition import StageDefinition, parse_pipeline
from retouching_tool.pipeline.executor import StageRuntime, StageSession
from retouching_tool.pipeline.image_state import ImageState, SourceMetadata


class DeblurTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.log = Mock()
        self.editor = PipelineService(self.root, "directml", self.log, pytorch_backend="cpu")
        self.metadata = SourceMetadata("photo", exif=b"capture")

    def session(self, descriptor, **parameters):
        ref = next(iter(descriptor.model_refs), None)
        stage = StageDefinition("filter", descriptor.operation, 1, True, tuple(parameters.items()), model_ref=ref)
        runtime = StageRuntime(self.log, descriptor.execution_backend("directml", "cpu"), self.root, "job", stage)
        return StageSession(self.editor.registry, self.editor.catalog, runtime)

    def install(self, model):
        item, = model.files
        path = self.root / item.relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        data = item.relative_path.encode()
        path.write_bytes(data)
        fixture = replace(item, sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
        self.editor.catalog = ModelCatalog((replace(model, files=(fixture,)),))
        return path

    def test_gaussian_step_restoration_across_tiles_preserves_alignment_and_metadata(self):
        # Both algorithms must sharpen a known blur even where a tile ends.
        for descriptor, boundary in ((WIENER, 768), (RICHARDSON_LUCY, 964)):
            with self.subTest(operation=descriptor.operation):
                target = np.where(np.arange(1080) >= boundary, .7, .3)
                taps = np.exp(-.5 * np.arange(-3, 4)**2)
                blurred = np.convolve(np.pad(target, 3, mode="reflect"), taps / taps.sum(), mode="valid")
                pixels = np.tile(blurred.astype(np.float32)[None, :, None], (3, 1, 3))
                state = ImageState.from_pixels(pixels, self.metadata, geometry_revision=2)
                with self.session(STATISTICS) as stats:
                    state = stats.process(state, image_id="photo")
                with self.session(descriptor) as stage:
                    out = stage.process(state, image_id="photo")
                row = out.pixels[1, :, 0]
                self.assertLess(np.linalg.norm(row - target), np.linalg.norm(blurred - target))
                np.testing.assert_allclose(row[[0, -1]], [.3, .7], atol=1e-6)
                np.testing.assert_array_equal(state.pixels, pixels)
                self.assertEqual((out.pixel_revision, out.geometry_revision, out.context), (1, 2, state.context))
                self.assertIs(out.metadata, self.metadata)

    def test_wiener_motion_direction_and_blend(self):
        pixels = np.full((17, 25, 3), .2, np.float32)
        pixels[:, 10:15] = .45
        state = ImageState.from_pixels(pixels, self.metadata)
        with self.session(WIENER, blur_type="Motion", angle=90) as vertical:
            np.testing.assert_allclose(vertical.process(state, image_id="photo").pixels, pixels, atol=1e-6)
        with self.session(WIENER, blur_type="Motion", angle=0) as horizontal:
            sharpened = horizontal.process(state, image_id="photo").pixels
            self.assertGreater(sharpened[8, 12, 0], .45)
        with self.session(WIENER, blur_type="Motion", angle=0, blend=.35) as partial:
            actual = partial.process(state, image_id="photo").pixels
            np.testing.assert_allclose(actual, pixels + .35 * (sharpened - pixels), atol=1e-6)

    def test_flat_single_pixel_and_invalid_parameters(self):
        color = np.array([[[0, .45, 1]]], dtype=np.float32)
        for descriptor in (WIENER, RICHARDSON_LUCY):
            with self.session(descriptor) as stage:
                result = stage.process(ImageState.from_pixels(color, self.metadata), image_id="photo")
                np.testing.assert_allclose(result.pixels, color, atol=1e-7)
        for descriptor, settings in ((WIENER, dict(angle=190)), (RICHARDSON_LUCY, dict(iterations=0)),
                                     (NAFNET, dict(guide_sigma=-.1))):
            with self.assertRaises(RetouchingError) as caught:
                self.session(descriptor, **settings)
            self.assertEqual(caught.exception.code, "PARAMETER_INVALID")

    def test_license_is_conservative_independent_of_availability_and_portable_json(self):
        unknown = ModelManifest("unknown", "1", MOTION_MODEL.files, ("cpu",), MOTION_MODEL.publisher_url,
                                "Personal use. Commercial terms unknown.")
        self.assertTrue(unknown.license_warning)
        self.assertTrue(self.editor.catalog.license_warning("unknown"))
        for desc, model in ((DEFOCUS, DEFOCUS_MODEL), (MOTION, MOTION_MODEL), (NAFNET, NAFNET_MODEL)):
            self.assertEqual(desc.backends, model.backends)
            item = self.editor.add_operation(desc.operation, 1, model_ref=model.ref).stages[-1]
            self.assertFalse(item.stage.enabled)
            self.assertEqual(item.issues[0].path, self.root / model.files[0].relative_path)
            self.assertEqual(item.model_page, model.publisher_url)
            self.assertEqual(bool(item.license_warning), desc != NAFNET)
        definition = self.editor.status.definition
        self.assertEqual(parse_pipeline(definition.to_json(), self.editor.registry), definition)
        self.assertNotIn("commercial", str(definition.to_json()))

    def test_license_survives_recovery_and_does_not_change_frozen_model_identity(self):
        item, = self.editor.add_operation(MOTION.operation, 1, model_ref=MOTION_MODEL.ref).stages
        self.editor.set_parameter(item.stage.id, "blend", .4)
        path = self.install(MOTION_MODEL)
        status, = self.editor.recheck().stages
        self.assertEqual(status.state, "skipped")
        self.assertTrue(status.license_warning)
        status, = self.editor.set_enabled(item.stage.id, True).stages
        self.assertEqual(status.state, "ready")
        self.assertTrue(status.license_warning)
        model = self.editor.catalog.manifest(MOTION_MODEL.ref)
        definition = self.editor.status.definition
        manifests = model_manifests(definition, self.editor.catalog)
        self.assertNotIn("commercial_use_confirmed", manifests[0])
        alternate = ModelCatalog((replace(model, commercial_use_confirmed=True),))
        self.assertEqual(manifests, model_manifests(definition, alternate))
        path.write_bytes(b"bad")
        status, = self.editor.recheck().stages
        self.assertEqual(status.issues[0].code, "MODEL_CHECKSUM_INVALID")
        self.assertFalse(status.stage.enabled)
        self.assertEqual(status.stage.parameter("blend"), .4)

    def test_identity_across_overlaps_padding_and_smoothing(self):
        for shape in ((1, 1), (9, 17), (SIDE + 1, SIDE * 2 + 5)):
            pixels = np.random.default_rng(42).random((*shape, 3), dtype=np.float32)
            for fixed in (True, False):
                def identity(tensor):
                    self.assertTrue(tensor.flags.c_contiguous)
                    self.assertEqual(tensor.shape[:2], (1, 3))
                    self.assertTrue(all(n % 8 == 0 for n in tensor.shape[2:]))
                    if fixed:
                        self.assertEqual(tensor.shape[2:], (SIDE, SIDE))
                    return tensor
                result = _tiles(pixels, identity, nafnet=fixed, guide_sigma=.8 if fixed else 0)
                np.testing.assert_allclose(result, pixels, rtol=0, atol=5e-7)

    def test_restormer_tasks_use_distinct_paths_and_linear_blending(self):
        import torch
        source = np.full((7, 9, 3), .25, dtype=np.float32)
        state = ImageState.from_pixels(source, self.metadata)
        for desc, model in ((DEFOCUS, DEFOCUS_MODEL), (MOTION, MOTION_MODEL)):
            path = self.install(model)
            def network(tensor):
                self.assertEqual(tuple(tensor.shape), (1, 3, 8, 16))
                self.assertFalse(torch.is_grad_enabled())
                return torch.full_like(tensor, .5)
            with (patch("retouching_tool.operations.restormer.load_network", return_value=network) as load,
                  self.session(desc, blend=.5) as session):
                result = session.process(state, image_id="photo")
                load.assert_called_once_with(path, "cpu")
                np.testing.assert_allclose(result.pixels, .5 * (.25 + ((.5 + .055) / 1.055)**2.4), atol=1e-7)

    def test_preview_cancel_stops_between_tiles_releases_and_can_retry(self):
        self.install(DEFOCUS_MODEL)
        stage = self.editor.add_operation(DEFOCUS.operation, 1, model_ref=DEFOCUS_MODEL.ref).stages[0].stage
        after = self.editor.add_operation(STATISTICS.operation, 1).stages[-1].stage
        path = self.root / "source.jpg"
        Image.new("RGB", (700, 40), (96, 72, 48)).save(path)
        index = BatchService(self.root, self.log).index((path,))
        image_id = index.images[0].image_id
        service = PreviewService(self.root, self.editor, self.log)
        comparison = service.stage_comparison(index, image_id, stage.id, through_stage=False)
        upstream = service.stage_comparison(index, image_id, after.id, through_stage=True)

        def network(tensor):
            snapshots.append(progress.tiles)
            if cancel:
                progress.cancel()
            return tensor * .6

        with patch("retouching_tool.operations.restormer.load_network", return_value=network) as load:
            cancel = True
            for name, run in (("stage", lambda: comparison.render("stage", {}, progress=progress)),
                              ("upstream", lambda: upstream.render("upstream", {}, progress=progress)),
                              ("pipeline", lambda: service.picture(index, image_id, "pipeline", process=True,
                                                                   progress=progress))):
                with self.subTest(scope=name):
                    progress, snapshots = PreviewProgress(), []
                    with self.assertRaises(PreviewCancelled):
                        run()
                    self.assertEqual([(t.title, t.completed, t.total) for t in snapshots], [(DEFOCUS.title, 0, 3)])
                    events = [call for call in self.log.emit.call_args_list
                              if call.kwargs.get("preview_request_id") == name]
                    self.assertEqual([e.args[0] for e in events][-2:], ["STAGE_RELEASED", "PREVIEW_CANCELLED"])
                    self.assertFalse(any(e.kwargs.get("level") == "ERROR" for e in events))
                    self.assertEqual(events[-1].kwargs["stage_instance_id"], stage.id)
                    self.assertEqual(events[-1].kwargs["image_id"], image_id)
                    self.assertIsNone(comparison._blended)
                    self.assertIsNone(upstream._baseline)

            cancel = False
            progress, snapshots = PreviewProgress(), []
            preview = comparison.render("retry", {"blend": .15}, progress=progress)
            self.assertEqual([t.completed for t in snapshots], [0, 1, 2])
            self.assertNotEqual(preview.original, preview.result)
            events = [c.kwargs for c in self.log.emit.call_args_list if c.args[0] == "PREVIEW_TILE_PROGRESS"
                      and c.kwargs["preview_request_id"] == "retry"]
            self.assertEqual([e["completed_tiles"] for e in events], [0, 1, 3])
            self.assertTrue(all(e["total_tiles"] == 3 and e["backend"] == "cpu" for e in events))
            self.assertEqual(load.call_count, 4)
            self.assertIsNone(progress.tiles)

    def test_model_preview_reblends_without_new_inference_and_honors_cache_budget(self):
        self.install(MOTION_MODEL)
        stage = self.editor.add_operation(MOTION.operation, 1, model_ref=MOTION_MODEL.ref).stages[0].stage
        path = self.root / "source.jpg"
        Image.new("RGB", (16, 24), (96, 72, 48)).save(path)
        index = BatchService(self.root, self.log).index((path,))
        image_id = index.images[0].image_id
        service = PreviewService(self.root, self.editor, self.log)
        comparison = service.stage_comparison(index, image_id, stage.id, through_stage=True)
        settings = {"blend": .55, "blend_mode": "screen"}
        with patch("retouching_tool.operations.restormer.load_network", return_value=lambda t: t * .6) as load:
            first = comparison.render("initial", {"blend": .15})
            mixed = comparison.render("reblend", settings)
            diff = comparison.render("diff", settings, mode=StagePreviewMode.DIFFERENCE)
            self.assertNotEqual(first.result, mixed.result)
            self.assertNotEqual(diff.result, mixed.result)
            self.assertEqual(comparison.render("zero", {"blend": 0}).result, first.original)
            self.assertEqual(load.call_count, 1)
            expected = service.picture(index, image_id, "uncached", stage_id=stage.id, parameters=settings)
            self.assertEqual(mixed.result, expected.result)
            comparison.clear()
            with patch("retouching_tool.application.preview.COMPARISON_PIXEL_BUDGET", 1):
                comparison.render("large", {})
                self.assertEqual(comparison.render("large-edit", settings).result, expected.result)
                self.assertIsNone(comparison._blended)
            self.assertEqual(load.call_count, 4)

    def test_preparation_and_fft_errors_preserve_causes_and_stage_identity(self):
        self.install(DEFOCUS_MODEL)
        failure = RuntimeError("Device memory unavailable")
        for descriptor, target, code in (
                (DEFOCUS, "retouching_tool.operations.restormer.load_network", "AI_SESSION_FAILED"),
                (WIENER, "torch.fft.rfft2", "DEBLUR_PREPARE_FAILED")):
            with self.subTest(operation=descriptor.operation), patch(target, side_effect=failure):
                with self.assertRaises(RetouchingError) as caught, self.session(descriptor):
                    self.fail("Preparation should have failed")
                self.assertEqual(caught.exception.code, code)
                self.assertIs(caught.exception.__cause__, failure)
                event = next(c for c in reversed(self.log.emit.call_args_list) if c.args[0] == "STAGE_PREPARE_FAILED")
                self.assertTrue(event.kwargs["exc_info"])
                self.assertEqual((event.kwargs["operation"], event.kwargs["job_id"]), (descriptor.operation, "job"))
        with self.session(WIENER) as session, patch("torch.fft.rfft2", side_effect=failure):
            with self.assertRaises(RetouchingError) as caught:
                session.process(ImageState.from_pixels(np.zeros((1, 1, 3), np.float32), self.metadata), image_id="photo")
            self.assertEqual(caught.exception.code, "DEBLUR_FAILED")
            self.assertIs(caught.exception.__cause__, failure)
            self.assertEqual(self.log.emit.call_args.kwargs["image_id"], "photo")

    def test_nafnet_uses_prepared_device_and_rejects_bad_outputs_with_context(self):
        path = self.install(NAFNET_MODEL)
        shape = [1, 3, SIDE, SIDE]
        fake = Mock()
        fake.get_inputs.return_value = [SimpleNamespace(name="lq", type="tensor(float)", shape=shape)]
        fake.get_outputs.return_value = [SimpleNamespace(name="output", type="tensor(float)", shape=shape)]
        fake.get_providers.return_value = ["DmlExecutionProvider"]
        source = np.random.default_rng(23).random((23, 45, 3), dtype=np.float32)
        state = ImageState.from_pixels(source, self.metadata)
        with (patch("retouching_tool.operations.neural_deblur.open_session", return_value=fake) as open_model,
              self.session(NAFNET) as session):
            open_model.assert_called_once_with(path, "directml", log_severity=3,
                                               free_dimensions=dict(batch_size=1, height=SIDE, width=SIDE))
            fake.run.side_effect = lambda outputs, inputs: [inputs["lq"] + .01]
            out = session.process(state, image_id="photo").pixels
            self.assertEqual(fake.run.call_args.args[0], ["output"])
            self.assertTrue(np.all(out >= source))
            for bad in (np.full(shape, .1, np.float32), np.zeros((1, 3, 1, 1), np.float32),
                        np.full(shape, np.nan, np.float32), np.full(shape, 12, np.float32)):
                fake.run.side_effect = None
                fake.run.return_value = [bad]
                with self.assertRaises(RetouchingError) as caught:
                    session.process(state, image_id="photo")
                self.assertEqual(caught.exception.code, "AI_MODEL_CONTRACT_INVALID")
            failure = RuntimeError("Device failure")
            fake.run.side_effect = failure
            with self.assertRaises(RetouchingError) as caught:
                session.process(state, image_id="photo")
            self.assertIs(caught.exception.__cause__, failure)
            event = self.log.emit.call_args
            self.assertTrue(event.kwargs["exc_info"])
            self.assertEqual((event.kwargs["job_id"], event.kwargs["stage_instance_id"], event.kwargs["image_id"]),
                             ("job", "filter", "photo"))
