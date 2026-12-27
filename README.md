# Auto ReTouch

Author: Neyrome.

A Windows desktop project for fully local batch retouching of studio portraits.
Stages can change pixels, produce reusable region/mask context, or do both.
Open still JPEG, AVIF, JPEG XL, PNG, TIFF, BMP and DNG photos from folders or individual files. Imports use the 8-bit SDR workflow and composite transparency onto white. DNG import develops the full-resolution sensor image locally using camera white balance when available. Source filenames must be unique across the scan, ignoring case and the final extension. If names conflict, rename or remove the listed files and rescan.
JPEG, JPEG XL, PNG and TIFF exports preserve supported capture EXIF and record processing by the tool. BMP exports omit photo metadata.
The initial GUI uses PySide6 with Qt Widgets, isolated behind toolkit-independent
application commands and events to keep a future GUI replacement localized.
The application targets Python 3.14, already installed system-wide, with all
application packages in a project-local virtual environment. Root CMD scripts
will prepare/check that environment and launch the app with source/pipeline
options. Configuration specifies checkpoint and temporary-artifact folders.
**Settings…** edits local folders, logging severity, size limits, and retention.
Setup asks separately for the ONNX Runtime backend (CUDA, DirectML, or CPU) and
the PyTorch backend (CUDA or CPU). Each stage uses its runtime's recorded device.
NVIDIA acceptance requires testing on actual NVIDIA hardware.
Open **Diagnostics…** to search retained local logs and copy technical details.
**Job diagnostics…** in the monitor opens the selected job's warnings and errors.
Use **Export report…** in either view to save a local ZIP with redacted
diagnostics and available settings for the session or job. Review the archive
before sharing it.

The reference workload is approximately 500 JPEG photos on a consumer NVIDIA RTX
20-series GPU with at least 6 GB VRAM. Natural and Beauty presets are required.
Minimum system RAM is 16 GB. Retouching covers all exposed skin and multiple people
per image. Models must permit commercial use for paid photography work.
Choose an output format under **Batch and export settings**.

| Format | Controls |
| --- | --- |
| JPEG | Quality, chroma subsampling, progressive encoding |
| JPEG XL | Quality or lossless mode, encoding effort |
| PNG | Lossless compression level |
| TIFF | Uncompressed or lossless Deflate |
| BMP | Print resolution in DPI, 24-bit RGB, no EXIF |

Unattended processing for a couple of hours is acceptable; visual quality takes
priority over a strict throughput deadline.

The interface uses an ordered list of configurable operations, saved as JSON and
restored at startup. Source scanning supports recursion; processing requires a
validated destination. Sequential mode completes one photo at a time, while staged
mode processes the batch one operation at a time using temporary artifacts and
releasing model resources between stages.

The runtime foundation (milestone 1a) and pipeline contracts/reference stages (3a)
are implemented. The Qt window shows startup settings and loaded stage cards with
on/off controls, numeric parameters, asset errors, and dependency status. Headless
services support add/remove/reorder, atomic JSON save/load, and last-used restore.

**Choose a retouching preset**

Use **Preset** above the stages. Start with **Natural** for light skin work or
**Beauty** for stronger evening and masked smoothing. If you already like the
color and exposure, try **Flash Shine**, **Uneven Skin Tone** or **Face ReTouch**
for a more specific edit. **Backlit Portrait** lifts a dim subject against a
bright background. **Low Light** lifts the whole scene.

Double-click a thumbnail and choose **Run pipeline**. Compare at **Fit** and
**100%** before running the batch. Use **Save JSON…** with a new filename to
keep your own settings. The [preset guide](docs/pipeline.md#portrait-presets)
covers all 19 choices, including four that need no model files. The two
Restormer presets ending in **(non-commercial)** are for personal photos only.

Add **Blemish cleanup (Alibaba)** for localized repairs
and **Skin tone smoothing (Alibaba)** for tonal adjustments. Each has its own
strength, face targeting, scaling, blending and preview. [Model files and stage behavior](docs/stages.md#alibaba-skin-retouching-stage).

For a studio set, add **White balance and color cast** before exposure. To reuse
one correction, open the stage preview on a gray-card shot, click **Pick neutral
from input**, click the card in the input pane, and save the settings on close.
Add **Face detection (YuNet)** anywhere before Alibaba to target each detected
face. Preview the detection stage to inspect its boxes. [Portrait stage guide](docs/stages.md#white-balance-and-color-cast).

The 3b storage slice now uses uncompressed float32 TIFF intermediates with typed
context manifests, immutable source metadata blobs, checksum validation and
reference-aware cleanup. `tifffile` is pinned in the main shared dependencies.
See [artifact evidence](docs/verification/lossless-artifacts.md).

The headless JPEG adapter uses pinned Pillow to apply input orientation and color
management, then verifies capture metadata, sRGB and processing history before
publishing exports. Both headless schedules support restart recovery. Staged
execution keeps a lossless checkpoint for each active image and encodes the selected format
after the final stage releases its resources. Both modes run in a local worker
process. The desktop workspace keeps the pipeline editor, source and destination
paths, photo thumbnails, and export settings on one screen. **Start processing**
opens the progress dialog. See
[JPEG verification](docs/verification/jpeg-boundary.md),
[staged job verification](docs/verification/staged-jobs.md), and
[desktop workspace verification](docs/verification/desktop-workspace.md).

Use standard x64 Python 3.14 on Windows build 19045 (Windows 10 22H2) or later.
Windows 11 is the tested platform. For a new installation, run
`prepare_env.cmd` and answer both prompts. Enter selects CUDA at either prompt.
Setup installs the hash-pinned packages in `.venv` and tests execution on both devices.
GPU setup fails when its provider cannot execute; it never silently falls back.
CUDA also requires compatible NVIDIA drivers/CUDA/cuDNN runtime provisioning;
that profile has not been hardware-tested here.

On this development machine, choose **2. DirectML** for ONNX Runtime and
**2. CPU** for PyTorch. Use the prepared environment for development. Rerun
setup or change backends only for setup improvements or bug fixes. Launch with
`run.cmd`; `run.cmd --help` lists repeatable `--source`, `--pipeline`, and `--config`
options. Launch never installs packages or starts processing automatically.
Open **Settings** to see the active configuration file and effective paths.
Saving creates the default `config.json` or updates the file passed to `--config`.
Relative paths resolve from that file's directory. Folder changes apply to future
previews and batches. Existing jobs retain their recorded paths.

Open **AI models** to see the model entries used by the available operations,
including operations outside your pipeline. The window checks the folder configured
in **Settings** (`models/` by default). Choose **Download** next to a missing
model to fetch its missing files from the publisher. You can queue several models
and cancel individual transfers. The window shows progress and verifies the files.
Downloads are opt-in. The app never sends photos or their analysis to publishers.

**Details** lists the version, publisher page and exact file paths for manual
installation. Use **Recheck all** after placing files yourself. If a checksum is
wrong, inspect and move the incorrect file aside before downloading a replacement.
Enable any recovered operation explicitly on its card.

For personal photos, a **non-commercial** label identifies stages whose
checkpoints lack confirmed commercial rights. The label appears in **Add
operation**, **AI models** and on the stage card even when collapsed. Check
the model details for terms and leave marked stages off for paid photography.

Open **Add operation** to browse by task or search across all tasks. Try
`glare`, `dark faces` or `camera shake`. Select a row to inspect its effect,
target and requirements. For example, choose **Skin retouching → Skin shine
reduction**. If the pipeline needs a mask, **Add with mask** inserts it first.
**Add only**, Enter and double-click add just the selected operation. Undo
removes a grouped addition in one step. Choose **Keep open** to continue adding
operations, or use the star to save a favorite.

Use the stage settings menu to **Insert before…** or **Insert after…**.
The pipeline header lets you jump to a stage or collapse all cards. The
blocked count at the bottom takes you to the next problem. **Find operation…**
inserts the chosen analysis before the blocked stage. **Show stage** locates
an existing analysis so you can move, fix or enable it.

Search **Add operation** for **Deblur**. Wiener and Richardson–Lucy work
without downloads. NAFNet REDS and Restormer offer motion correction, and
Restormer also has a separate single-photo focus correction. Try one at a time
and check fine detail at 100% before processing a batch. See the
[deblurring controls](docs/stages.md#deblurring).

For straight motion blur, add **Detect motion blur** before **Deblur (Wiener)**,
choose **Auto motion** under **Blur type**, then use **Preview in pipeline**.
The detector estimates length and angle for each photo. If it finds no reliable
streak, Wiener leaves that photo unchanged and reports a warning.
[Motion analysis and limits](docs/stages.md#detect-motion-blur)

For soft focus, add **Detect missed focus** before **Deblur (Wiener)** or
**Deblur (Richardson–Lucy)**. Set **Blur type** to **Auto defocus** and use
**Preview in pipeline**. To measure a portrait, put **Face detection (YuNet)**
first and select **Detected faces** under **Measure**. The correction still
applies to the whole photo. [Defocus analysis and limits](docs/stages.md#detect-missed-focus)

Pipeline files use version 1 and registered operation versions. From the project
folder, `run.cmd --pipeline pipelines\Natural.json` opens Natural directly.
The CPU reference cards are available in `examples\pipelines\reference.json`.
Unknown operations/parameters fail explicitly.
Valid explicit settings replace last-used selection; corrupt restored state
produces a visible warning.

The **Pipeline** toolbar has icons for New, Open JSON, Save JSON, Undo, Redo
and Session details. Hover over an icon for its name. Save a pipeline with
**Save JSON…** in the application's `pipelines` folder.
Use **Preset** above the stages to load it again. To use another folder, change
**Settings → Folders → Pipeline presets**. If you switch presets with unsaved
changes, choose **Cancel** to keep editing or **Discard** to load the selection.

Drop a folder or photos on the contact sheet, or choose them in the source controls.
After scanning, click **Source** to change folders or files, include subfolders
or rescan. The folder icon beside **Output** opens the destination picker.
The photo outline marks the viewed photo. Checkboxes determine batch inclusion.
Use **Check shown** or **Uncheck shown** to adjust just a filtered view. Return to
**All photos** for the whole shoot. The grid remembers unchanged files, pins and
notes across scans and launches. Changed and newly added photos start included.
Choose **Small** (80 px), **Medium** (160 px, the default) or **Large** (320 px)
above the grid. The size applies to the photo’s longest side. Changing it
reuses the current scan and keeps the selected photo in view.

Auto ReTouch uses a dark workspace throughout. Windows high contrast takes
priority. Older saved theme choices can stay in `state.json` and are ignored.

Use **P** to pin a photo for sample comparisons, **I** to toggle batch inclusion
or **R** to record observations. These commands also work in previews. **Save
notes…** writes a local text file that includes source paths. Double-click a thumbnail or
press Enter on the selected photo to open the source. Choose **Run pipeline** in
that window to see the result. Comparisons open in **Side-by-side**. Choose
**Overlay** to see the result at full width. Hold **Shift** to inspect the input
at the same zoom and position, then release it to return to the result. Scroll over a detail to zoom there,
or use **+** and **−** to zoom around the center. Drag either image to pan both.
Select **100%** to inspect the current detail at one image pixel per physical
screen pixel. **Fit** shows the
whole photo again. Left and Right navigate photos. When a selector has focus,
use its arrow keys or Enter to choose an option. Alt+Left and Alt+Right
navigate photos while editing. **Edit operation…** opens a stage and returns to the
same detail when you close it.

When you open a filtered contact sheet in preview, the arrows follow the
readable photos in that view. The review set stays together even if you
change pins, notes or inclusion. Choose **All photos** in the preview to
look outside the set. Closing returns to the filtered contact sheet.

On a stage card, **Preview** compares the
source with the stage result. **Preview in pipeline** includes earlier enabled
stages in the comparison input. Both stage previews let you adjust and save
settings in the inspector on the right. In a narrow window the inspector sits
below the photos. Use **Settings** in the footer to hide or show it.
For stages that edit pixels, use **Display** to switch between the result,
affected pixels and pixel difference. Choose **Blend mode** and adjust
**Blending** to set opacity. The sliders for blending and normalized strength
accept percentages. For example, entering 55% stores `0.55` in pipeline JSON.
**Normal** uses the stage result, **Screen** lightens edited pixels, and
**Darken** keeps the darker value of each edited RGB channel.

Slow models have a note on the card. Restormer can take many minutes on CPU
for one large photo. Watch the tile count and estimated time left in the stage.
**Cancel preview** keeps the window open and preserves draft settings. Processing
stops after the current tile or, for operations without tile progress, at a
stage boundary. Choose **Preview changes** or **Run pipeline** to retry.

Choose **Pinned** in stage preview to compare the same draft across a sample.
Open the position menu to jump to a photo or see which photos have been viewed
with the current settings.
**Apply to pipeline** changes the shared stage for every included photo.
**Revert draft** restores the last applied values. **Undo** and **Redo** work
on committed pipeline edits. Expand a stage for **Duplicate** and **Reset**.
The asterisk next to a stage number marks a difference from the saved pipeline.

Enter an output path or use **Use Exports** to select an editable `Exports`
subfolder beside the source photos. This shortcut requires one source directory
and **Include subfolders** turned off. Recursive scans require an output path
outside the source tree. Missing folders are created only when processing starts.
Click the schedule and format summary beside **Start processing** to open
**Batch and export settings**. It shows scheduling, format controls, the enabled
and skipped stages and the disk estimate. Disk status updates
automatically when you select folders, rescan, change the included photos, or
switch schedules. Select **Start processing** when the batch is ready.
The processing window shows progress and per-photo results. **Pause** waits for
the current unit to finish. **Continue** resumes the open batch. **Break** asks
for confirmation before canceling the remaining work and keeps completed exports.
Filter by outcome or warning cause and double-click a result for details. After
processing, choose **Compare export…** to inspect a verified output against its
original or **Select failed photos for a new batch** to change the selection.
Starting again repeats all path, disk and collision checks.
Use **Export warnings and errors…** to save the current batch's messages to a
UTF-8 text file before closing the progress window. For unfinished work,
**Keep batch open** preserves Continue and the report. Confirming disposal or
application exit discards the batch. To finish a shoot later, reopen it, start a fresh batch
with the restored settings and choose **Skip existing files**.

Auto ReTouch keeps the working pipeline, selected preset, source selection,
recursion checkbox, destination, processing mode, export format, each format's
options, thumbnail size, recent photo choices and window sizes in
`state.json` in the application root, next to the default
`config.json`. The main window, photo preview, stage preview and batch progress
dialog remember their sizes independently. Job files use the temporary folder
selected in Settings. Older installations migrate their desktop settings on launch.

Run focused desktop batch checks in the existing environment:

```bat
.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_desktop_batch.py -v
```

Setup-specific checks are opt-in and reserved for setup work:

```bat
.venv\Scripts\python.exe -B -m unittest discover -s tests -p setup_checks.py -v
.venv\Scripts\python.exe -B tools\verify_clean_setup.py
```

The second setup command installs packages in a disposable Unicode-path copy and
switches that copy between CPU and DirectML; it leaves the main environment alone.
See [milestone evidence](docs/verification/runtime-foundation.md), the
[pipeline evidence](docs/verification/pipeline-contracts.md), the
[implementation backlog](docs/backlog.md), and the
[dependency decision and terms](docs/decisions/0001-runtime-foundation.md).

- [Product requirements](docs/requirements.md)
- [Implementation proposal](docs/architecture.md)
- [Pipeline contract](docs/pipeline.md)
- [Initial stage catalog and image state](docs/stages.md)
- [Runtime and launch contract](docs/runtime.md)
- [Logging and diagnostics contract](docs/diagnostics.md)
- [Development and agent workflow](docs/workflow.md)
- [Repository instructions for coding agents](AGENTS.md)
