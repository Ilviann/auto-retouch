# Deblurring and personal-use checkpoints

U92 permits free personal-use models with a visible warning about commercial
use. U93 calls for independent deblurring stages. These five choices are
available for evaluation. None is automatically inserted into a pipeline.
See the [stage controls](../stages.md#deblurring).

## Checkpoint decisions

The file-level decision applies only to the named release. Model weights stay
outside the application distribution. Use **AI models** or place the exact
publisher files under the configured model folder and recheck. Manual paths
below are relative to that folder.

| Publisher and file | SHA-256 | Use in Auto ReTouch |
| --- | --- | --- |
| [Restormer v1.0](https://github.com/swz30/Restormer/releases/tag/v1.0) · `restormer/v1.0/single_image_defocus_deblurring.pth` | `7dce451f33f8f5e0faf7c4e3996e5dcc1bd425ecd1ada99b0f9750e490fd4c9e` | Personal photos. Local file verified. |
| [Restormer v1.0](https://github.com/swz30/Restormer/releases/tag/v1.0) · `restormer/v1.0/motion_deblurring.pth` | `194e38fb5b607c9dc5a5b3e08e65b2e79ee2bf0ef5048e0612f6b2ff2f79da31` | Personal photos. Local file verified. |
| [OpenCV NAFNet May 2025](https://huggingface.co/opencv/deblurring_nafnet/tree/f1f255116cdb628a311d2b5749871189a4639d84) · `nafnet/deblurring_nafnet_2025may.onnx` | `07263f416febecce10193dd648e950b22e397cf521eedab1a114ef77b2bc9587` | MIT. Local file verified. |

- **Restormer.** The [license at the v1.0 tag](https://github.com/swz30/Restormer/blob/v1.0/LICENSE.md)
  permits personal use and restricts commercial use. The project
  [later changed its software license to MIT](https://github.com/swz30/Restormer/commit/68dc6ac472db26f16361150cb7a96a1bc87da93f).
  We have no separate confirmation that this grants commercial rights to
  the earlier downloadable weights. Both cards show **non-commercial**.
  Do not bundle these weights. The PyTorch adapter retains the current
  [software notice](https://github.com/swz30/Restormer/blob/main/LICENSE.md).
  The release lacks publisher checksums. Independent cross-checks for
  [defocus](https://huggingface.co/deepinv/Restormer/commit/aa2667c79d766b67da2c1489c7ce5f0423bae798)
  and [motion](https://github.com/kleinicke/fastforks/blob/main/src/fastforks/restoration/models/restormer/card.toml)
  supply digest references only. The publisher remains the download source.
- **NAFNet.** The [OpenCV model card](https://huggingface.co/opencv/deblurring_nafnet#license)
  explicitly applies MIT to all files, including its ONNX artifact. The source
  file it links matches the [authors' REDS width-64 model](https://github.com/megvii-research/NAFNet#results-and-pre-trained-models).
  Include the [copyright and license notice](https://huggingface.co/opencv/deblurring_nafnet/blob/main/LICENSE)
  if redistributing the model. This decision does not extend to other NAFNet
  variants or conversions.
- A new manifest defaults to unconfirmed commercial rights. The usage evidence
  is shown in the model details and in the warning tooltip. Confirm permission
  for personal use before registering a checkpoint. Free download alone is
  insufficient. Keep the descriptive badge independent of readiness, portable
  JSON, execution permissions and frozen checkpoint identity.

## Processing choices

Wiener provides an adjustable regularized inverse for a Gaussian or straight
motion kernel. Richardson–Lucy offers an iterative alternative for Gaussian
blur. Both use the selected PyTorch device for double-precision Fourier
transforms. A finite, tapered Wiener inverse with unity DC uses a 128 px
margin. Richardson–Lucy reserves two kernel radii per iteration. Reflected
tiles are 1,024 px square, increasing to 1,536 when the required margin exceeds
256 px. Only the valid centers are retained.

The Restormer adapter loads the two single-image architectures with strict
parameter keys and weights-only loading. Dual-pixel defocus requires additional
camera data and was excluded. The OpenCV graph uses an RGB float input with
a fixed batch of one and a 384 × 384 field for its local pooling. Restormer
uses up to 384 × 384, rounding short sides up to multiples of eight. Networks
see native-resolution sRGB. Tiles overlap by 96 pixels with complementary
smooth weights in linear light. Extra context on the last tile comes from
the photo wherever possible. Small images use reflected padding.

On the Radeon 780M the raw REDS graph produced extreme out-of-range values on
random noise and three of seven unblurred study crops. The cause remains
unconfirmed. The stage therefore computes the correction on a lightly
smoothed guide by default and adds the residual to the original RGB. This
is an Auto ReTouch processing choice. A guide sigma of zero bypasses smoothing.
The stage rejects invalid shapes, nonfinite output and extreme corrections
before clipping. Peak absolute correction over 1.25 or mean absolute correction
over 0.15 on a normalized tile triggers an error. These are evaluation limits.
No alternate model or device is selected automatically.

## Local verification

Windows, Python 3.14.7, Ryzen 7 7840HS, PyTorch 2.15.0+cpu, Radeon 780M and
ONNX Runtime DirectML 1.24.4. One 448 × 144 synthetic chart blurred by 1.35 px
was processed independently at each stage's defaults. Measurements include
session preparation and processing. The peak is the cumulative Windows process
working set through that row, in run order. It includes previously loaded
libraries and excludes a separate GPU memory measurement.

| Stage | Seconds | Peak MiB | Failures / runs |
| --- | ---: | ---: | ---: |
| Wiener | 0.051 | 457.9 | 0 / 1 |
| Richardson–Lucy | 0.224 | 523.1 | 0 / 1 |
| NAFNet REDS May 2025 | 4.703 | 1,422.1 | 0 / 1 |
| Restormer v1.0 defocus | 3.073 | 1,422.1 | 0 / 1 |

The chart showed clearer letters with all four stages, heavier strokes with
both neural options and softer closely spaced lines with NAFNet. The
DirectML profile recorded two tile executions and no CPU partitions. A
separate NAFNet run with the 0.8 px guide completed 35 native 384 × 384 crops
from seven local study images in 33.3 seconds including image loading, with
zero failures, a 1,416.6 MiB process peak and 35 DirectML executions. These
are functional checks. Full-image performance and portrait acceptance remain
open.

The application previewed each of the four stages available at the initial
check. With them combined at 55% blending, sequential and staged JPEG
exports matched pixel for pixel on 112 × 80 and 448 × 144 generated images.
Both sizes and the source camera field survived. The 448 × 144 comparison
also passed through the desktop worker in both modes with complete diagnostics.
The pinned NAFNet graph generated hundreds of native unused-initializer
warnings. Only that session uses ONNX Runtime's error-level native logging
to avoid truncating worker stderr. Stage diagnostics remain active.

NAFNet CPU inference, CUDA, 6 GB memory acceptance and the 500-photo run
remain pending.

Eighteen focused tests passed in `tests/test_deblur.py`, `tests/test_pipeline.py`,
`tests/test_models.py` and `tests/test_qt_integration.py`. They cover synthetic
detail recovery, tiling, device selection, error context, checkpoint recovery,
JSON, snapshot identity, lazy imports and label visibility. Offscreen desktop
review checked both collapsed and expanded cards.

## Restormer motion verification

The supplied v1.0 file matched the expected 104,700,429 bytes and SHA-256
above. Strict loading succeeded for the 26,126,644-parameter network on
PyTorch 2.15.0+cpu, Python 3.14.7 and the Ryzen 7 7840HS. An offscreen Qt
check started with an empty model folder and rechecked against the installed
file. The card became available, stayed off until manually enabled and kept
its **non-commercial** badge throughout. Five focused tests for the adapter,
tiling, licensing and card recovery also passed.

A 513 × 169 chart crossed the tile boundary and required padding. The test
averaged translated copies of a sharp reference in linear RGB with reflected
borders. Horizontal motion used nine positions from −4 to +4 px. Diagonal
motion used seven positions from (−3, −3) to (+3, +3). At full blending the
large letters became clearer. Small lettering remained damaged after horizontal
motion and fine concentric rings remained distorted in both results.

The photo check selected one detailed 256 × 256 native crop per local study
JPEG. It used the largest mean absolute adjacent pixel differences over a
5 × 6 grid in the upper center. Each crop was blurred in both directions
using seven positions. The table shows peak signal-to-noise ratio (PSNR)
against each original in normalized linear RGB. Higher values mean lower
squared error. Crop values are averages over the seven references. The 25%
column uses a linear mix of the blurred input and full stage output.

| Input and direction | Blurred (dB) | 25% (dB) | 100% (dB) | Improved at 100% |
| --- | ---: | ---: | ---: | ---: |
| Chart, horizontal | 15.26 | — | 17.28 | 1 of 1 |
| Chart, diagonal | 15.75 | — | 20.49 | 1 of 1 |
| Study crops, horizontal | 19.63 | 19.59 | 19.02 | 0 of 7 |
| Study crops, diagonal | 19.88 | 19.91 | 19.76 | 1 of 7 |

At 25% blending one horizontal and five diagonal crops improved. The average
changes were small. Check a representative photo at 100% zoom before batch
use. These are synthetic motion tests on selected textures. Actual camera
shake, full-frame portrait quality and acceptable strengths remain unverified.

The chart session loaded in 0.266 s and took 3.69–3.79 s per image with
zero failures in three runs and a 920.1 MiB process peak. A repeated horizontal
run returned identical pixels. The two seven-crop blend comparisons took
19.19 s horizontally and 20.09 s diagonally, including loading and crop
selection. Peak process working sets were 995.9 and 1,096.9 MiB respectively,
with zero execution failures in 14 cases.

With just this stage enabled, a JPEG of the horizontal chart gave identical
standalone and pipeline previews. Sequential and staged worker exports had
identical decoded pixels, retained the 513 × 169 dimensions and camera make,
and completed with no reported diagnostic loss. The input file was unchanged.
