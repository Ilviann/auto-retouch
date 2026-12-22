# Retouching preset verification

## Preset review, 2026-12-22

The [preset guide](../pipeline.md#portrait-presets) describes 19 editable
pipelines. Natural and Portrait Exposure Test kept their existing settings.
Beauty now enlarges only the smoothing correction on approved oversized
inputs. Face ReTouch previously ran both Alibaba stages at full strength
and followed them with a face and body edit. It now uses 50% cleanup and
25% smoothing in detected face rectangles, with a 16 px margin and detail
preservation enabled. The other 15 files are new.

The checks used the installed Windows environment with Python 3.14.7,
NumPy 2.5.5, Pillow 13.0.0, ONNX Runtime DirectML 1.24.4 and PyTorch
2.15.0+cpu. Model checks used the local catalog and installed files. The
presets inherit the app's scaling settings, which were bicubic in both
directions during these runs.

- An isolated PySide6 Essentials 6.12.0 picker opened Studio Headshot via
  the launch override, then selected each of the 19 files. All 76 stage
  cards were enabled and ready. Only the two Restormer presets had a
  non-commercial badge. Their names and filenames carry the same warning.
- Full-resolution previews used the seven 4,000 × 6,000 studio JPEGs and
  two 3,648 × 5,472 [exposure study photos](portrait-exposure.md). All
  17 presets without a license warning ran on at least one original.
  Motion Blur Repair skipped the unmodified study photo with an ambiguous
  motion warning. Soft Focus Repair estimated a 1.1 px radius on that photo.
- Backlit Portrait measured +0.60 EV on the dim subject. Overexposed Portrait
  measured −0.51 EV on the bright subject and warned of existing clipping.
  The opposite preset left each photo unchanged. Neither changed any 8-bit
  preview pixel outside the feathered person mask.
- On a full-size studio shot, Flash Shine left pixels outside the protected
  skin matte unchanged, Uneven Skin Tone stayed inside the skin mask and
  Face ReTouch stayed inside the face rectangles. The revised Group Portrait
  ran on all seven studio photos. In one case uncertain landmarks protected
  the whole face from shine reduction. A separate side-by-side fixture
  combined two studio shots and yielded two detections.
- Beauty, Bridal Portrait, Face ReTouch, Group Portrait, Backlit Portrait
  and Overexposed Portrait each processed one full-size JPEG through both
  worker schedules. All 12 outputs passed receipt verification and kept
  the oriented dimensions. Each pair matched at decoded RGB precision.
  The nine source hashes and the desktop state file were unchanged.
- Across all 19 presets, 27 smaller test cases produced 54 lossless PNG
  exports through the sequential and staged workers. Decoded RGB matched
  each corresponding preview exactly. Camera make, photographer, software
  marker and dimensions were checked. Each preset edited at least one test
  image. Flat controls passed through Face ReTouch and both measured blur
  repairs without pixel changes.
- The two personal presets ran with the installed Restormer v1.0 files on
  a 384 × 384 native portrait crop and a 448 × 200 generated chart. The
  motion input used a seven-pixel horizontal streak. The focus input used
  a 1.45 px Gaussian blur. Both chart results showed slightly more distinct
  strokes. Tiny text and fine rings remained blurred or distorted.
- A separate blend comparison used the same two simulated blurs on eight
  native 256 × 256 study crops. The reference was the crop before adding
  blur. At 20% blending, Restormer motion reduced mean squared error in
  linear RGB on six crops, compared with four at 35%. For defocus, a 15%
  blend followed by a 20% High Pass overlay improved seven crops slightly.
  One worsened substantially, losing 4.48 dB of peak signal-to-noise ratio.
  These comparisons exclude a 24 px border. They support conservative
  starting values and individual review, especially for soft focus.
- Visual checks on generated color patches and grayscale ramps showed a
  raised black point and warmer midtones with Warm Film, deeper contrast
  with Editorial Color and a lift on the dimmed chart with Low Light.
  Event Proofs expanded the range on a low-contrast, tinted chart. Some
  of the cast remained.

Nine focused tests passed. They cover discovery, portability, usable analysis inputs,
license labels, model recovery, directional limits and blur dependencies.
Run them from the application folder.

```bat
.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_portrait_presets.py -v
.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_portrait_exposure.py -k preset -v
```

These are functional checks. The photographer still needs to judge appearance
on representative sets, including overlapping people, intentional makeup and
varied complexions. CUDA and 500-photo acceptance remain untested here.

## Original Natural and Beauty checks

On 2026-11-19 both shipped JSON files loaded through the production editor on
Windows 11 with Python 3.14.7, NumPy 2.5.5, ONNX Runtime DirectML 1.24.4 on
the Radeon 780M and PyTorch CPU 2.15.0 on the Ryzen 7 7840HS. Both used the
installed SelfieMulticlass float32 v1 opset 17 model. Beauty also used the
Alibaba smoothing checkpoint from revision `16c8351a`.

- A launch override opened Natural. Selecting Beauty and switching back in the
  Qt preset picker displayed six and four ready stages respectively.
- Each preset rendered a native-scale 1,536 × 1,536 face-centered crop from each
  of the seven authorized studio JPEGs. Both edited all seven crops. The paired
  display pixels differed on every crop. Natural also rendered one 4,000 × 6,000
  original. Beauty preflight requested resize approval for that original.
- One crop ran through sequential and staged export for each preset. All four
  jobs completed. Decoded JPEG pixels matched between schedules for each preset.
  All seven original file hashes matched after verification.
- The combined local model check took 64.78 seconds and reached a peak process
  working set of 1,609 MiB, including crop selection, previews and batch runs.
  GPU memory, CUDA and the 500-photo workload were not measured.
- Three focused tests cover discovery, parsing, required mask dependencies,
  missing-checkpoint disable and explicit recovery, editing, saving a separate
  copy, and restoration of working changes.

These checks establish functional behavior. Acceptance of skin texture,
permanent features, makeup, varied complexions and overlapping subjects remains
pending photographer review.

```bat
.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_portrait_presets.py -v
```
