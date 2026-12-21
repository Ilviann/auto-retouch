# Automatic radius measurement for missed focus

[U95](../requirements.md) adds a separate measurement step to both conventional
[deblurring stages](../stages.md#detect-missed-focus). Analysis uses NumPy on
CPU. The local checks used Windows, Python 3.14.7 and PyTorch 2.15.0+cpu.
The optional face measurement used the local YuNet March 2023 checkpoint
with ONNX Runtime 1.24.4 DirectML. Neither the radius detector nor the two
deconvolution filters require a checkpoint. CUDA validation remains pending.

## Portrait review

The oriented 3648 × 5472 portrait had no clear whole-image radius. In that
mode both filters preserved their inputs. With **Measure** set to **Detected
faces**, one YuNet face rectangle gave a 1.1 px Gaussian radius. A separate
384 × 384 crop around the eyes also gave 1.1 px. The displayed eye regions
from both full-size results matched their corresponding crop previews at
8-bit sRGB precision. Source bytes were unchanged.

At full blending, five iterations of Richardson–Lucy sharpened the eyes with
less visible grain than Wiener at its default 30% noise control. Wiener
produced rings around the catchlights. This comparison has no sharp capture
for ground truth. Other distances and already sharp areas should be checked
before applying one radius to a batch. All portrait data remains local and
outside source control.

Additional checks used copies of the same crop with simulated blur. The
PSNR changes compare the center 344 × 344 linear RGB pixels against the
already soft crop before adding blur. Each filter ran independently.

| Added blur | Estimated Gaussian radius | Wiener gain | Richardson–Lucy gain |
| --- | --- | --- | --- |
| Gaussian, 1.5 px standard deviation | 1.36 px | 2.99 dB | 2.45 dB |
| Uniform disk, 3 px physical radius | 1.50 px | 1.74 dB | 1.75 dB |
| Horizontal motion, 7 px | Directional motion | Unchanged | Unchanged |

A disk of radius R has variance R²/4 along either image axis. Its equivalent
Gaussian has standard deviation R/2. Their transfer functions differ and
fine detail can still show halos. JPEG compression can obscure the spectrum,
and edge widths also depend on texture and noise. The single-radius model
cannot reconstruct a depth map or prove that focus was missed.

## Functional checks

- Twenty-nine focused tests cover the detector, both consumers, the shared
  motion sampler, pipeline parsing and guidance, the offscreen Qt cards,
  preview behavior, typed artifacts and correlated failure diagnostics.
  A staged job paused after the analysis pass and resumed from the saved
  measurements without rerunning the detector. Decoded pixels matched
  sequential output.
- Separate sequential and staged worker runs for each filter processed
  generated 240 × 192 JPEGs with 1 px Gaussian blur, a flat field and 2 px
  Gaussian blur. Preview measured 0.96 px and 1.82 px on the textured images.
  Both filters skipped the flat field with a warning. Both schedules completed
  without failures and retained the generated camera make. Outputs from the
  two schedules matched for each filter.
- A sweep of 81 even patch sizes from 96 through 256 px used one generated
  random texture per size and a 1.5 px Gaussian. All estimates were within
  0.2 px. This is a numerical boundary check. Broader photographic accuracy
  remains unvalidated.
