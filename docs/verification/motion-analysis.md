# Automatic motion analysis for Wiener

[U94](../requirements.md) adds a separate measurement step to the
[Wiener workflow](../stages.md#detect-motion-blur). The local tests used
Python 3.14.7 on Windows, NumPy on CPU for analysis and PyTorch 2.15.0+cpu
for Wiener. The configured ONNX Runtime DirectML backend was unchanged.
Neither operation needs a checkpoint. CUDA validation remains pending.

## Portrait review

The detector found no reliable global straight streak in the original
3648 × 5472 oriented portrait or its 384 × 384 face crop. Auto motion left
both inputs unchanged. This does not identify what caused the visible softness.

For a comparison with known settings, seven equally weighted translations
of the same face crop simulated straight motion in linear RGB. A separate
disk blur tested the response to missed focus. The manual Wiener reference
used the known streak length and angle. Both methods used the same noise
control and blend. The table reports PSNR gain in the center 344 × 344 pixels
relative to the crop before adding blur. That reference already has soft detail.

| Added blur | Detected streak | Auto gain | Manual gain |
| --- | --- | --- | --- |
| 7 px horizontal | 6.98 px at 0° | 5.29 dB | 5.29 dB |
| 9.90 px diagonal | 9.88 px at 45° | 5.22 dB | 5.22 dB |
| Circular, 3 px radius | Inconclusive, skipped | Unchanged | No correction |

The eye and eyebrow edges looked similar with automatic and manual settings.
Small highlights still showed streaks and halos. The portrait, crops and
comparison remain local and outside source control.

On the full portrait with added synthetic motion, the detector measured
6.97 px at 0° and 9.86 px at 135°. After JPEG encoding at quality 95, it
could only resolve the diagonal streak (9.94 px at 135°). If compression
obscures the streak pattern, inspect **Preview in pipeline** and use
**Motion** for a manual override.

## Generated inputs and integration

- In a local sweep of 18 textured 256 × 256 inputs with simulated subpixel
  motion from 3 to 20 px, all 18 produced estimates. The largest errors were
  0.51 px and 3°. JPEG quality 93 reduced detections to 16 of 18, losing
  the two shortest streaks. The unblurred controls and streaks at 25, 30 and
  35 px produced no estimate. These examples do not establish accuracy on
  real camera shake, subject motion or mixed blur.
- All 81 even patch sizes from 96 through 256 px were checked with a 7 px
  horizontal streak. Regression coverage includes the 114 px analysis window
  where the right side of the final spectral trough needs one extra bin.
- Seventeen focused tests passed across `test_motion_analysis`, `test_deblur`,
  `test_pipeline`, `test_preview` and `test_qt_integration`. Coverage includes
  producer order, enabled state, preserved manual settings, pipeline JSON,
  provenance, invalid and round-tripped artifacts, kernel replacement,
  correlated FFT failures, preview guidance, Qt controls and both batch modes.
- A separate worker run processed three generated 240 × 192 JPEGs in sequence.
  Preview measured 6.98 px at 0°, skipped the flat image with a warning and
  measured 7.03 px at 90°. Standalone Auto motion preview reported
  `PREVIEW_CONTEXT_REQUIRED`. Sequential and staged workers both completed
  with zero failures, matching decoded output pixels and retained camera make.
