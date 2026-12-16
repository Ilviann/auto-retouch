"""Directional resampling contracts, stage overrides and prepared-device dispatch."""

from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import numpy as np

from retouching_tool.config import SCALING_METHODS, ScalingSettings, parse_config
from retouching_tool.errors import RetouchingError
from retouching_tool.imaging.scaling import filter_axis, resize_rgb
from retouching_tool.operations import scale_graph
from retouching_tool.operations.alibaba_inference import _sample
from retouching_tool.operations.alibaba_skin import BLEMISH, SMOOTHING
from retouching_tool.operations.person_foreground import DESCRIPTOR, MODEL
from retouching_tool.pipeline.definition import PipelineDefinition, StageDefinition, parse_pipeline
from retouching_tool.pipeline.executor import StageRuntime
from retouching_tool.pipeline.registry import application_registry


def rgb(values):
    return np.repeat(np.asarray(values, np.float32)[:, :, None], 3, axis=2)


class FilterTests(unittest.TestCase):
    def test_directional_config_stage_override_and_legacy_identities(self):
        registry = application_registry()
        stage = StageDefinition("subject", DESCRIPTOR.operation, 1, True, (), MODEL.ref)
        common = {"bilinear", "nearest", "bicubic", "mitchell", "lanczos2", "lanczos3"}
        for direction, extra in (("downscale", {"area", "gaussian"}), ("upscale", {"catmull_rom", "bicubic_smoother"})):
            self.assertEqual(set(SCALING_METHODS[direction]), common | extra)
            data = PipelineDefinition("scale", (stage,)).to_json()
            for method in SCALING_METHODS[direction]:
                settings = {direction: method}
                config = parse_config(Path.cwd() / "config.json", {"schema_version": 1, "scaling": settings})
                self.assertEqual(getattr(config.scaling, direction), method)
                data["stages"][0]["parameters"] = settings
                self.assertEqual(parse_pipeline(data, registry).to_json(), data)
            for invalid in ("area" if direction == "upscale" else "catmull_rom", None, [], "unknown"):
                settings = {direction: invalid}
                with self.assertRaisesRegex(RetouchingError, direction):
                    parse_config(Path.cwd() / "config.json", {"schema_version": 1, "scaling": settings})
                data["stages"][0]["parameters"] = settings
                with self.assertRaisesRegex(RetouchingError, direction):
                    parse_pipeline(data, registry, frozen=True)
        for desc in (SMOOTHING, BLEMISH):
            legacy = StageDefinition("retouch", desc.operation, 1, True,
                                     (("strength", 1.0), ("use_face_rects", True)), desc.model_refs[0])
            data = PipelineDefinition("old", (legacy,)).to_json()
            restored, = parse_pipeline(data, registry, frozen=True).stages
            self.assertFalse(restored.parameter("preserve_detail"))
            self.assertEqual(restored.identity, legacy.identity)
            data["stages"][0]["parameters"]["preserve_detail"] = True
            modified = parse_pipeline(data, registry)
            self.assertNotEqual(modified.stages[0].identity, legacy.identity)
            self.assertEqual(modified.to_json(), data)

    def test_area_uses_fractional_coverage_and_encodes_before_filtering(self):
        source = rgb([[0, .25, 1]])
        methods = ScalingSettings("area")
        np.testing.assert_allclose(resize_rgb(source, (2, 1), methods), rgb([[1/12, 3/4]]), atol=1e-7)
        encoded = 1.055 * .25**(1/2.4) - .055
        np.testing.assert_allclose(resize_rgb(source, (2, 1), methods, encode_srgb=True),
                                   rgb([[encoded / 3, (encoded + 2) / 3]]), atol=1e-7)
        cropped = resize_rgb(source, (2, 1), methods, box=(-.5, 0, 3.5, 1))
        np.testing.assert_allclose(cropped, rgb([[.0625, .8125]]))

    def test_row_reuse_keeps_legacy_point_samples_exact(self):
        source = np.random.default_rng(16).random((53, 38, 3), dtype=np.float32) - .5
        for method in ("bilinear", "nearest"):
            settings = ScalingSettings(method, method)
            for size in ((23, 35), (45, 59), (231, 356)):
                # The equivalent boxed request uses the original sparse sampler.
                reference = resize_rgb(source, size, settings, box=(0, 0, 38, 53), signed=True)
                np.testing.assert_array_equal(resize_rgb(source, size, settings, signed=True), reference)

    def test_cubic_coefficients_and_lanczos_support(self):
        for method, outer in (("bicubic", -3/32), ("catmull_rom", -1/16),
                              ("mitchell", -5/144), ("bicubic_smoother", 1/48)):
            indices, weights = filter_axis(4, 5, method)
            np.testing.assert_array_equal(indices[2], [0, 1, 2, 3])
            np.testing.assert_allclose(weights[2], [outer, .5-outer, .5-outer, outer], atol=2e-7)
        for radius in (2, 3):
            _, weights = filter_axis(8, 9, f"lanczos{radius}")
            x = np.arange(2 * radius) - radius + .5
            kernel = np.sin(np.pi*x) * np.sin(np.pi*x / radius) / x**2
            np.testing.assert_allclose(weights[4], kernel / kernel.sum(), atol=1e-7)
        _, weights = filter_axis(24, 8, "gaussian")
        self.assertAlmostEqual(float(weights[3, 6] / weights[3, 5]), np.exp(-2/9), places=6)

    def test_reductions_suppress_aliases_while_identity_preserves_exact_samples(self):
        pixels = rgb((np.indices((75, 120)).sum(axis=0) % 2).astype(np.float32))
        pixels.flags.writeable = False
        for method in SCALING_METHODS["downscale"][2:]:
            settings = ScalingSettings(method, "mitchell")
            reduced = resize_rgb(pixels, (24, 15), settings)
            np.testing.assert_allclose(reduced[3:-3, 3:-3], .5, atol=.021, err_msg=method)
            np.testing.assert_array_equal(resize_rgb(pixels, (120, 75), settings), pixels)
            self.assertEqual(reduced.dtype, np.float32)
            self.assertTrue(reduced.flags.c_contiguous)

    def test_mixed_axes_padded_fractional_crop_and_signed_corrections(self):
        pixels = rgb([[0, 0, 1, 1], [.25, .25, .75, .75]])
        methods = ScalingSettings("area", "catmull_rom")
        result = resize_rgb(pixels, (2, 7), methods, box=(-.5, -.5, 4.5, 2.5))
        expected = resize_rgb(pixels[:, ::2], (2, 7), methods, box=(0, -.5, 2, 2.5))
        np.testing.assert_allclose(result, expected, atol=1e-7)
        np.testing.assert_allclose(result.swapaxes(0, 1),
                                   resize_rgb(pixels.swapaxes(0, 1), (7, 2), methods, box=(-.5, -.5, 2.5, 4.5)))
        sharp = rgb([[0, 0, 1, 1]])
        delta = resize_rgb(sharp, (31, 1), methods, signed=True)
        self.assertLess(delta.min(), 0)
        self.assertGreater(delta.max(), 1)
        np.testing.assert_array_equal(resize_rgb(sharp, (31, 1), methods), delta.clip(0, 1))
        np.testing.assert_allclose(resize_rgb(-sharp, (31, 1), methods, signed=True), -delta)

    def test_tensor_resizes_match_float_rgb_on_down_up_and_mixed_axes(self):
        import torch
        source = np.random.default_rng(42).random((11, 23, 3), dtype=np.float32) - .5
        tensor = torch.from_numpy(source).permute(2, 0, 1)[None]
        for down, up in zip(SCALING_METHODS["downscale"], SCALING_METHODS["upscale"], strict=True):
            methods = ScalingSettings(down, up)
            for target in ((7, 5), (53, 29), (5, 21), (23, 11)):
                with self.subTest(methods=methods, target=target):
                    expected = resize_rgb(source, target, methods, signed=True)
                    sampled = _sample(tensor, target[::-1], methods)
                    self.assertEqual(sampled.device, tensor.device)
                    np.testing.assert_allclose(sampled[0].permute(1, 2, 0).numpy(), expected, atol=2e-6)


class ScalingGraphTests(unittest.TestCase):
    def test_device_direction_and_memory_limits_gate_acceleration(self):
        for backend in ("cpu", "cuda", "directml"):
            self.assertEqual(scale_graph.use_onnx(backend, (4000, 6000), (192, 192), "lanczos3", True),
                             backend == "directml")
        for source, target, method, encode, accelerated in (
            ((1000, 1499), (256, 256), "area", True, False),
            ((1000, 1500), (256, 256), "area", True, True),
            ((1000, 1500), (192, 192), "area", True, False),
            ((1500, 2000), (256, 256), "mitchell", True, True),
            ((1500, 2000), (256, 256), "gaussian", True, False),
            ((1600, 2500), (256, 256), "lanczos3", True, True),
            ((2000, 3000), (683, 1024), "lanczos3", True, True),
            ((4000, 6000), (85, 128), "lanczos3", True, True),
            ((4000, 6000), (64, 128), "lanczos3", True, False),
            ((4000, 6000), (256, 256), "bilinear", True, False),
            ((4000, 6000), (3333, 5000), "area", False, True),
            ((3333, 5000), (4000, 6000), "bicubic_smoother", False, True),
            ((3333, 5000), (4000, 6000), "nearest", False, False),
            ((3333, 5000), (4000, 6000), "bilinear", False, True),
            ((341, 512), (4000, 6000), "bilinear", False, False),
            ((384, 512), (3000, 4000), "nearest", False, False),
            ((768, 1024), (3000, 4000), "nearest", False, False),
            ((768, 1024), (3000, 4000), "bilinear", False, False),
            ((384, 512), (2000, 3000), "bilinear", False, False),
            ((341, 512), (4000, 6000), "mitchell", False, False),
            ((8000, 10000), (192, 192), "lanczos3", True, False),
            ((4000, 6000), (4100, 5000), "mitchell", False, False),
        ):
            self.assertEqual(scale_graph.use_onnx("directml", source, target, method, encode), accelerated)

    def test_onnx_tiles_and_edges_agree_with_numpy(self):
        from retouching_tool.environment import read_ready_backends
        backend, _ = read_ready_backends(Path(__file__).resolve().parents[1])
        rng = np.random.default_rng(55)
        # Force many strips, including a partial final one, and non-contiguous source views.
        with patch.object(scale_graph, "MAX_SAMPLES", 6500):
            for source, target, down, up, encode, signed in (
                ((73, 101), (37, 51), "area", "bilinear", True, False),
                ((73, 101), (37, 51), "lanczos3", "bilinear", True, False),
                ((37, 51), (73, 101), "bilinear", "catmull_rom", False, True),
                ((37, 51), (73, 101), "bilinear", "bilinear", False, True),
            ):
                pixels = rng.random((source[1], source[0]*2, 3), dtype=np.float32)[:, ::2]
                if signed:
                    pixels -= .5
                expected = resize_rgb(pixels, target, ScalingSettings(down, up), encode_srgb=encode, signed=signed)
                plan = scale_graph.OnnxResize(source, target, down if encode else up, backend,
                                              encode=encode, signed=signed)
                with patch.object(plan.session, "run", wraps=plan.session.run) as run:
                    np.testing.assert_allclose(plan(pixels), expected, atol=1e-5)
                    if encode:
                        self.assertEqual(run.call_count, (source[1] + plan.span - 1) // plan.span)
                del plan

    def test_session_reuse_shape_changes_and_failure_context(self):
        stage = StageDefinition("mask", DESCRIPTOR.operation, 1, True, (("downscale", "area"),), MODEL.ref)
        log = Mock()
        runtime = StageRuntime(log, "cpu", Path("."), "job", stage, image_id="one", onnx_backend="directml")
        scaler = scale_graph.StageScaler(stage)
        pixels = rgb([[0, .5, 1], [1, 0, .5]])
        with (patch.object(scale_graph, "use_onnx", return_value=True),
              patch.object(scale_graph, "OnnxResize") as create):
            for size in ((2, 1), (2, 1), (1, 1)):
                scaler.resize(runtime, pixels, size, encode_srgb=True)
            self.assertEqual(create.call_count, 2)
            self.assertEqual(create.call_args.args[-1], "directml")
            self.assertEqual(log.emit.call_args.kwargs["image_id"], "one")
            error = RuntimeError("device error")
            create.return_value.side_effect = error
            with self.assertRaisesRegex(RetouchingError, "area") as caught:
                scaler.resize(runtime, pixels, (1, 1), encode_srgb=True)
            self.assertEqual(caught.exception.code, "SCALING_FAILED")
            self.assertIs(caught.exception.__cause__, error)
            self.assertFalse(scaler.plans)
            create.return_value.side_effect = None
            scaler.resize(runtime, pixels, (2, 1), encode_srgb=True)
            scaler.release()
            self.assertFalse(scaler.plans)
