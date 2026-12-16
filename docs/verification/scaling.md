# Image scaling verification

2026-12-16 · [U90](../requirements.md) · [Scaling settings](../pipeline.md#processing-scale-settings)

## Choice of execution path

The application uses ONNX for measured DirectML workloads that clear 1.2×
against the host implementation of the **same filter**. It decides by method,
direction and image dimensions. It never substitutes another filter. The
cutoffs reflect the available machine. They are neither a startup benchmark
nor a guarantee of the same speed on another GPU.

- For an sRGB model input, use DirectML on reductions from at least 6 MP with
  a short output side of at least 85 pixels and a long side of 128–1,024
  pixels. This applies to Area averaging, Gaussian, Bicubic,
  Mitchell–Netravali, Lanczos 2 or Lanczos 3. Bilinear and Nearest neighbor
  can read just the required samples on the CPU.
- At 256 × 256 specifically, the lowest measured inputs that met the
  threshold were 1.5 MP for Area averaging, 3 MP for Mitchell–Netravali
  and 4 MP for the other four new reduction filters.
- When resizing a large linear RGB region to or from the 5,000-pixel limit,
  use DirectML for every applicable method except Nearest neighbor if both
  images have at least 12 MP. Resizing the signed edit for detail preservation
  uses the same coefficients without clipping negative values.
- Keep small correction maps on the CPU. Reusing the horizontally filtered
  rows made the original Bilinear and Nearest neighbor samplers faster here.
  Against this baseline, the ONNX implementation no longer met 1.2×.
- Mixed directions, a single changing axis, fractional face boxes, extreme
  reductions that exceed the strip budget and unmeasured providers retain
  host sampling. Alibaba's internal tensors stay on the prepared PyTorch
  device. The tensor comparison includes the conversion back to host RGB.

The ONNX graph uses fixed column indices and float32 filter weights. It
encodes sRGB when requested, gathers the samples and reduces each horizontal
filter. NumPy combines the contiguous rows. Both paths use the same source
pixel centers, scale-dependent support and edge extension. Each
gather is limited to 8,388,608 RGB samples (96 MiB). Each stage retains at most
one graph per direction and clears both on release. No model files or additional
dependencies are needed for scaling.

The native ONNX cubic Resize experiment could not run here with provider
fallback disabled. The two-axis graph also cost more than combining rows
on the host. With the selected graph, ONNX Runtime profiles of the 24 MP
Lanczos 3 reductions to 341 × 512 and 192 × 192 and the Catmull–Rom
restoration to 4000 × 6000 showed only `DmlExecutionProvider` for graph
execution. There were 18, 18 and 10 calls respectively. Encoded reductions
carry forward the already filtered overlap between adjacent strips.
Host work is explicit. Errors invalidate the graph and propagate with the
original cause and image-stage context.

## Reproducing the benchmark

Run the full comparison and the longer cutoff checks in CMD from the repository
root with the prepared environment.

```bat
set PYTHONPATH=src
.venv\Scripts\python.exe -B tools\benchmark_scaling.py
.venv\Scripts\python.exe -B tools\benchmark_scaling.py --cases small three-mp four-mp --trials 7
```

Use `--cases analysis correction` to isolate the exposure resize pair. Use
`--methods bilinear nearest` or `--trials 5` to narrow the filters or increase
the number of paired trials. The script does not read photos, run setup or
change providers.

- Windows 11 x64, Ryzen 7 7840HS, integrated Radeon 780M,
  driver 32.0.32029.2010. Python 3.14.7, NumPy 2.5.5, ONNX Runtime
  DirectML 1.24.4, PyTorch 2.15.0+cpu with eight threads.
- Generated float32 RGB from NumPy seed 20261216. Signed tests subtract 0.5.
  ONNX IR 8, opset 13. No neural checkpoint is involved in the timing.
- The ratio is median baseline seconds divided by median ONNX seconds over
  three pairs with alternating execution order. To resolve cases near 1.2×,
  `small`, `three-mp` and `four-mp` use seven pairs in the final table.
  Each timed ONNX resize builds and releases a fresh session. Both timings
  include coefficient generation, requested color conversion, transfers
  and full output assembly. The initial driver warm-up, data generation,
  error checks, model inference, decoding and export are outside the timed
  section.
- The baseline is NumPy except for `tensor-input` and `tensor-gain`, which
  compare against the original tensor layout on PyTorch CPU. Bold ratios
  indicate a workload selected for ONNX. The table measures scaling alone.

### Results

Across 21 cases and 168 filter/case combinations, all 600 pairs completed
with zero failures. The largest absolute difference from the matching
baseline was 4.17e-7 on the float32 sample scale, below the 1e-5 limit.
The 92 selected DirectML cases ran 1.205× to 3.529× as fast as the baseline.
Peak process working sets were 2,277.3 MiB for the initial sweep,
1,306.1 MiB for the eight sRGB cases rerun after overlap reuse,
1,262.5 MiB for the additional sizes and 915.7 MiB for the seven-pair
repeat at the 256-pixel cutoff. These figures include reference
outputs held for comparison. The tables use the final implementation for
each case. For the 256 × 256 output, the shorter three-pair runs put
Area at 1.189× for 1.5 MP and Mitchell at 1.151× for 3 MP. The longer
seven-pair runs put both above the cutoff. Expect variation near the
threshold. All 168 decisions matched the final measured ratios.

`analysis` and the guide cases include sRGB conversion, as do the
segmentation, face detection and smaller input tests. The correction
cases enlarge signed edits. The reduce and restore pairs operate on
large linear RGB regions. Numbers below 1 indicate a slower ONNX path.

### Reductions

| Case | Size (width × height) | Bilinear | Nearest | Bicubic | Mitchell | Lanczos 2 | Lanczos 3 | Area | Gaussian |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `analysis` | 4000×6000 → 341×512 | 0.201× | 0.047× | **3.264×** | **3.445×** | **3.393×** | **2.567×** | **3.529×** | **3.529×** |
| `foreground` | 4000×6000 → 192×192 | 0.045× | 0.012× | **2.477×** | **2.461×** | **2.606×** | **2.123×** | **2.794×** | **2.554×** |
| `faces` | 6000×4000 → 640×427 | 0.248× | 0.059× | **2.397×** | **2.660×** | **2.812×** | **2.021×** | **3.130×** | **2.409×** |
| `skin` | 3000×4000 → 256×256 | 0.087× | 0.018× | **2.564×** | **2.465×** | **2.302×** | **1.662×** | **2.242×** | **2.251×** |
| `small-guide` | 2250×3000 → 96×128 | 0.026× | 0.011× | **1.454×** | **1.648×** | **1.636×** | **1.583×** | **1.782×** | **1.560×** |
| `portrait-guide` | 4000×6000 → 85×128 | 0.009× | 0.004× | **2.747×** | **2.743×** | **2.516×** | **1.898×** | **3.436×** | **2.607×** |
| `large-guide` | 2000×3000 → 683×1024 | 0.586× | 0.132× | **1.758×** | **1.553×** | **1.984×** | **1.482×** | **1.642×** | **2.338×** |
| `medium` | 2000×3000 → 256×256 | 0.090× | 0.019× | **1.416×** | **1.732×** | **1.861×** | **1.471×** | **1.664×** | **1.565×** |
| `four-mp` | 1600×2500 → 256×256 | 0.111× | 0.027× | **1.499×** | **1.440×** | **1.457×** | **1.397×** | **1.584×** | **1.502×** |
| `three-mp` | 1500×2000 → 256×256 | 0.137× | 0.032× | 1.070× | **1.205×** | 1.118× | 0.955× | **1.582×** | 1.141× |
| `small` | 1000×1500 → 256×256 | 0.201× | 0.043× | 0.744× | 0.730× | 0.772× | 0.645× | **1.496×** | 0.794× |
| `reduce` | 4000×6000 → 3333×5000 | **1.894×** | 0.554× | **2.136×** | **1.829×** | **2.023×** | **1.516×** | **2.212×** | **1.968×** |
| `wide-reduce` | 6000×2880 → 5000×2400 | **1.895×** | 0.449× | **2.050×** | **2.043×** | **2.012×** | **1.911×** | **2.066×** | **2.186×** |
| `tensor-input` | 3333×5000 → 512×512 | 0.036× | 0.015× | 0.291× | 0.286× | 0.270× | 0.233× | 0.181× | 0.256× |

### Enlargements

| Case | Size (width × height) | Bilinear | Nearest | Bicubic | Mitchell | Lanczos 2 | Lanczos 3 | Smoother | Catmull–Rom |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `correction` | 341×512 → 4000×6000 | 0.924× | 0.916× | 0.766× | 0.868× | 0.845× | 0.777× | 0.981× | 0.905× |
| `medium-correction` | 384×512 → 3000×4000 | 0.824× | 0.864× | 0.802× | 0.704× | 0.807× | 0.655× | 0.823× | 0.728× |
| `large-correction` | 768×1024 → 3000×4000 | 0.895× | 1.058× | 0.894× | 0.912× | 0.969× | 0.800× | 0.933× | 0.873× |
| `restore` | 3333×5000 → 4000×6000 | **2.285×** | 0.691× | **2.231×** | **1.864×** | **1.897×** | **1.626×** | **2.074×** | **2.241×** |
| `medium-restore` | 3333×5000 → 3600×5400 | **1.906×** | 0.584× | **2.153×** | **2.073×** | **1.968×** | **1.649×** | **2.218×** | **2.294×** |
| `wide-restore` | 5000×2400 → 6000×2880 | **2.205×** | 0.736× | **2.230×** | **2.370×** | **2.136×** | **1.643×** | **2.005×** | **2.131×** |
| `tensor-gain` | 512×512 → 3333×5000 | 0.411× | 0.116× | 0.577× | 0.531× | 0.619× | 0.746× | 0.656× | 0.573× |

### Median seconds for the 24 MP test pattern

Each cell gives baseline seconds followed by ONNX seconds. These timings use generated data with the aspect ratio of the two study photos.

| Filter | `analysis` | `reduce` |
| --- | ---: | ---: |
| Bilinear | 0.0714 / 0.3560 | 0.9763 / 0.5154 |
| Nearest | 0.0161 / 0.3409 | 0.2370 / 0.4279 |
| Bicubic | 1.7157 / 0.5257 | 1.3349 / 0.6250 |
| Mitchell | 1.7562 / 0.5098 | 1.2858 / 0.7029 |
| Lanczos 2 | 1.7468 / 0.5149 | 1.2286 / 0.6074 |
| Lanczos 3 | 1.6219 / 0.6319 | 1.5406 / 1.0165 |
| Area | 1.4540 / 0.4120 | 1.0940 / 0.4946 |
| Gaussian | 1.9189 / 0.5438 | 1.2966 / 0.6589 |

| Filter | `correction` | `restore` |
| --- | ---: | ---: |
| Bilinear | 0.1846 / 0.1998 | 1.0608 / 0.4642 |
| Nearest | 0.1694 / 0.1849 | 0.3395 / 0.4915 |
| Bicubic | 0.1903 / 0.2485 | 1.1765 / 0.5274 |
| Mitchell | 0.2030 / 0.2338 | 0.6844 / 0.3672 |
| Lanczos 2 | 0.1807 / 0.2138 | 0.6919 / 0.3648 |
| Lanczos 3 | 0.2339 / 0.3012 | 0.9054 / 0.5567 |
| Smoother | 0.2011 / 0.2051 | 0.8186 / 0.3948 |
| Catmull–Rom | 0.1899 / 0.2099 | 1.1376 / 0.5076 |

## Verification beyond timing

- 41 focused headless tests passed, including the static and fresh-process
  Qt import boundary checks. Five Qt integration tests passed at each of
  three display scales. No setup or backend changes were made.
- The filter tests cover exact area overlap, analytical kernel coefficients,
  antialiasing, identity, aspect changes, signed corrections, model color
  conversion, clipping, masks, consent, checkpoint identity, strip seams,
  noncontiguous views, tensor parity, plan reuse and release. A simulated
  provider failure retained the technical cause and logged the stage, job and
  image with traceback capture enabled.
- An independent dense weighted-sum calculation checked 35 seeded fractional
  and padded boxes across all 64 direction pairs, including one-pixel sides.
  The maximum absolute error in 2,240 comparisons was 2.88 × 10⁻⁷ or less.
  A visual check of generated frequency sweeps, fine lines and diagonal
  edges showed lower aliasing with the new reduction filters. Bicubic smoother
  softened fine lines on enlargement. Nearest neighbor showed visible steps.
- Offscreen Qt checks cover settings Save and Cancel, effective inherited
  methods, overrides, help and accessible descriptions, preview changes and
  Revert draft. The 345-pixel inspector wraps the label onto a separate row
  if the method name would be clipped. The stage card, settings panel,
  inspector and dropdown were inspected using Segoe UI. The five focused
  GUI tests were run at 100%, 125% and 150% display scaling.
- A generated 4000 × 6000 JPEG ran through a full preview and both real
  worker schedules with IAT and Alibaba tone smoothing. IAT inherited Area
  averaging and Bilinear. Smoothing overrode the settings with Mitchell and
  Lanczos 2 and enabled detail preservation. All three used the measured
  paths. The two lossless PNG exports matched the preview RGB byte for byte,
  kept the original dimensions and capture EXIF test field, and left the
  input hash unchanged. The staged recovery test also changed a stage override
  after the job was frozen.

### Local checkpoint exercise

Two authorized 4000 × 6000 study JPEGs ran through the seven operations
below. Photos 1 and 2 correspond to B and A in [the Levels checks](levels.md).
Times in seconds include preparing and releasing the stage per photo. The
first five models used the prepared ONNX DirectML environment. The two
Alibaba operations used PyTorch CPU for the networks. Both enabled detail
preservation. Smoothing used the whole image and cleanup used detected
face regions. All other parameters used stage defaults.

| Operation and model revision | Selected filters | Photo 1 | Photo 2 |
| --- | --- | ---: | ---: |
| PP-HumanSeg 2023mar-fp32 | Lanczos 2 | 2.328 | 0.995 |
| YuNet 2023mar-fp32 | Area averaging | 0.986 | 0.840 |
| Face Mesh V2 float16-bundle-v1-onnx-opset17 | Mitchell on fractional crops | 0.845 | 0.471 |
| Selfie Multiclass float32-v1-opset17 | Gaussian | 2.096 | 1.267 |
| IAT Exposure 6a2bfef | Bicubic / Bilinear | 2.681 | 1.980 |
| Alibaba tone smoothing 16c8351a | Lanczos 3 / Bicubic smoother | 7.141 | 4.634 |
| Alibaba blemish cleanup 16c8351a | Area averaging / Catmull–Rom | 1.691 | 1.669 |

All 14 stage calls succeeded. The peak process working set was 2,493 MiB.
Original file hashes, image dimensions and immutable source metadata survived.
The study checks establish functional execution only. Portrait appearance,
CUDA, dedicated GPU memory usage and a production-scale batch remain unverified.
