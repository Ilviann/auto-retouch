# Portrait exposure and manual tone controls

The [stage catalog](../stages.md#automatic-portrait-exposure) describes the two v1
operations. The following checks used the local Python 3.14 environment, ONNX
Runtime DirectML and PyTorch CPU. No preparation, backend change or model
download was needed.

## Focused regression checks

The generated fixtures exercise tone controls, blending, exposure limits,
mask boundaries, a packed face mask, local detail, clipped colors, multiple
people, empty and stale context, repeated measurements, session release and a
simulated device error. The editor checks cover preset validation, disabled
producers, invalid edits, card controls, preview refresh and draft application.

~~~bat
.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_portrait_exposure.py -v
.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_desktop_batch.py -k portrait_exposure -k percentage_entry -k compact_workspace -v
.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_qt_integration.py -k pipeline_editor_actions -v
.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_pipeline.py -k guidance -v
.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_foundation.py -k import_boundary -v
~~~

All 15 focused tests passed. Offscreen checks of the expanded stage cards showed
aligned sliders and visible controls. Synthetic gray ramps, warm color ramps
and textured patches on contrasting backgrounds were inspected side by side.
No reversals appeared on the sampled grayscale ramps. The maximum absolute
difference between CPU and DirectML across the four generated chart comparisons
was below 0.0000002 in normalized linear RGB.

## Local photo evaluation

The **Portrait Exposure Test** preset loaded with all nine stages ready. It
runs automatic white balance at 35% blending, YuNet with 32 px expansion,
person foreground and exposed skin analysis. Automatic Portrait Exposure uses
its defaults except for 100% background protection. Shadows and Highlights
uses +7 shadows and −6 highlights. Face-crop blemish cleanup at 50% and
smoothing at 30% precede local tone evening on exposed skin at 35%.

Two 3648 × 5472 oriented study JPEGs ran in memory. Brightness below is the
median linear luminance inside the same detected face-skin grid for each
comparison, converted to a 0–255 sRGB gray value and rounded. These measurements
check direction and magnitude only.

| Study case | Input | Automatic stage | Base shift | Full preset |
| --- | ---: | ---: | ---: | ---: |
| Dim subject against bright background | 121 | 145 | +0.60 EV | 145 |
| Bright subject against white background | 218 | 184 | −0.55 EV | 182 |

The white balance stage warned about insufficient consistent neutrals and left
both photos unchanged. The bright case also triggered the facial clipping
warning. With the test preset's background protection, every fully white
source pixel in the bright case remained white immediately after the automatic
stage. Two other study photos, including one with two detected faces, received
zero automatic correction in a separate check.

Sequential and staged workers each completed both photos. All four JPEGs
passed export verification, retaining the oriented dimensions. Corresponding
decoded RGB samples were identical and the original file hashes were unchanged.
No face crop triggered resizing. In a separate six-stage run the staged job
paused after skin analysis and again after automatic exposure. It resumed
without rerunning either stage and matched the sequential export even after
the editor's exposure settings were changed. Temporary test outputs were
discarded.

## Photographer review

The photographer tested both cases and found the results visually acceptable
for the dim subject in `IMG_5161` and the bright subject in `IMG_5173`.

Broader review at fit and 100% remains open for skin appearance, high-ISO
shadow noise, hair edges, different complexions, group lighting and intentional
low-key scenes. CUDA hardware and a representative 500-photo batch remain
untested for these stages.
