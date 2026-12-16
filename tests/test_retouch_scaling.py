import unittest

import numpy as np

from retouching_tool.config import ScalingSettings
from retouching_tool.errors import RetouchingError
from retouching_tool.imaging.scaling import resize_rgb
from retouching_tool.operations.alibaba_skin import FaceCrop, retouch_regions


class RetouchScalingTests(unittest.TestCase):
    def setUp(self):
        self.sizes = []
        self.events = []

    def process(self, pixels, crops=None, approved=False):
        def infer(region):
            self.sizes.append(region.shape[:2])
            return 1 - region

        return retouch_regions(pixels, crops, methods=ScalingSettings(), resize_approved=approved,
                               infer=infer, emit=lambda code, message, **fields: self.events.append((code, fields)))

    def test_limit_applies_after_crop_and_restores_exact_dimensions(self):
        self.assertEqual(FaceCrop(0, 0, 7200, 4800).processing_size, (5000, 3333))
        self.assertEqual(FaceCrop(0, 0, 5000, 3).processing_size, (5000, 3))
        pixels = np.zeros((4, 7200, 3), np.float32)
        crops = (FaceCrop(20, 0, 25, 4), FaceCrop(1000, 0, 7200, 4))
        with self.assertRaises(RetouchingError) as caught:
            self.process(pixels, crops)
        self.assertEqual(caught.exception.code, "RETOUCH_RESIZE_APPROVAL_REQUIRED")
        self.assertEqual(self.sizes, [])
        result = self.process(pixels, crops, approved=True)
        self.assertEqual(self.sizes, [(4, 5), (3, 5000)])
        self.assertEqual(result.shape, pixels.shape)
        self.assertTrue((result[:, 1000:] == 1).all())
        self.assertTrue((result[:, 25:1000] == 0).all())
        self.assertFalse(pixels.any())
        self.assertEqual(self.events[-1][1]["input_size"], (6200, 4))
        with self.assertRaises(RetouchingError):
            self.process(pixels)
        self.process(pixels, approved=True)
        self.assertEqual(self.sizes[-1], (3, 5000))

    def test_masks_preserve_other_pixels_and_faces_use_the_original_input(self):
        pixels = np.full((10, 12, 3), .25, dtype=np.float32)
        mask = np.eye(10, 12, dtype=bool)
        crop = FaceCrop.from_mask(mask)
        self.assertEqual(crop.size, (10, 10))
        result = self.process(pixels, (crop, crop))
        np.testing.assert_array_equal(result[~mask], pixels[~mask])
        np.testing.assert_array_equal(result[mask], 1 - pixels[mask])
        self.assertIs(self.process(pixels, ()), pixels)
        with self.assertRaises(RetouchingError):
            self.process(pixels, (crop, FaceCrop(-1, 0, 2, 3)))
        self.assertEqual(self.sizes, [(10, 10), (10, 10)])

    def test_directional_filter_for_mixed_axis_resize(self):
        grid = np.repeat(np.arange(8, dtype=np.float32).reshape(2, 4, 1), 3, axis=2)
        result = resize_rgb(grid, (2, 4), ScalingSettings("nearest", "bilinear"))
        np.testing.assert_array_equal(result[:, :, 0], [[1, 3], [2, 4], [4, 6], [5, 7]])
        result = resize_rgb(grid, (2, 4), ScalingSettings("bilinear", "nearest"))
        np.testing.assert_array_equal(result[:, :, 0], [[.5, 2.5], [.5, 2.5], [4.5, 6.5], [4.5, 6.5]])

    def test_detail_mode_restores_signed_edits_without_resampling_native_texture(self):
        source = np.random.default_rng(42).uniform(.15, .85, (9, 6100, 3)).astype(np.float32)
        source.flags.writeable = False
        crop = FaceCrop(25, 1, 6045, 8)
        delta = np.array([-.125, 0, .125], np.float32)
        for change in (np.zeros_like(delta), delta):
            output = retouch_regions(source, (crop,), methods=ScalingSettings("area", "lanczos3"),
                                     resize_approved=True, preserve_detail=True, infer=lambda pixels: pixels + change,
                                     emit=lambda code, message, **fields: self.events.append((code, fields)))
            expected = source.copy()
            expected[1:8, 25:6045] += change
            np.testing.assert_allclose(output, expected, atol=2e-7)
            np.testing.assert_array_equal(output[:, :, 1], source[:, :, 1])
            self.assertTrue(self.events[-1][1]["preserve_detail"])

    def test_detail_mode_still_requires_consent_and_respects_mask_and_sdr_limits(self):
        source = np.zeros((4, 6000, 3), dtype=np.float32)
        source[:, 1::2] = 1
        mask = np.ones(source.shape[:2], dtype=bool)
        mask[:, 200:1200] = False
        crop = FaceCrop.from_mask(mask)

        def apply(approved, infer):
            return retouch_regions(source, (crop,), methods=ScalingSettings("area", "lanczos3"),
                                   resize_approved=approved, preserve_detail=True, infer=infer,
                                   emit=lambda code, message, **fields: self.events.append((code, fields)))

        with self.assertRaises(RetouchingError) as caught:
            apply(False, lambda _: self.fail("Inference must wait for resize approval"))
        self.assertEqual(caught.exception.code, "RETOUCH_RESIZE_APPROVAL_REQUIRED")
        for infer in (np.zeros_like, np.ones_like):
            result = apply(True, infer)
            self.assertTrue((result[mask] != source[mask]).any())
            np.testing.assert_array_equal(result[~mask], source[~mask])
            self.assertGreaterEqual(result.min(), 0)
            self.assertLessEqual(result.max(), 1)
