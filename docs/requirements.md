# Product requirements

Auto ReTouch, authored by Neyrome, automates repetitive color correction and skin
retouching for large studio portrait batches. The intended workflow is to configure an ordered
pipeline, inspect previews, select source and destination folders, and let the
computer finish the batch unattended. Natural and Beauty are reusable pipeline
presets rather than fixed processing paths.

## Confirmed user requirements

| ID | Requirement |
| --- | --- |
| U01 | Target Windows 11 desktop. Accept Windows x64 build 19045 or later at setup and startup to allow compatibility testing on Windows 10 22H2. |
| U02 | Photo processing is entirely local; no cloud processing. |
| U03 | Primary workload is studio portraits, approximately 500 photos per batch. |
| U04 | JPEG, AVIF, JPEG XL, PNG, TIFF, BMP and DNG still-photo input using the 8-bit SDR decode path. HDR processing and vendor-specific RAW formats are outside the initial scope. |
| U05 | Automatic overall color correction and human skin retouching. |
| U06 | Separate Natural and Beauty presets. |
| U07 | Minimum GPU class is consumer RTX 20-series with at least 6 GB VRAM. |
| U08 | A couple of hours of unattended background work is acceptable. No hard processing-time limit is specified; the computer need not serve other tasks during processing. |
| U09 | An editable ordered list of operations with add, remove, reorder, and separate parameter panels. **Add operation** offers a task browser and an alphabetical list, with live search. Select a compact row to see the version, input and output types and processing details. Conventional stages show “Conventional on” followed by their runtime. AI stages show their runtime and model. Removing a stage requires confirmation. |
| U10 | Operations can use conventional image processing or local neural-network checkpoints. Auto contrast, red-eye correction, and skin-texture correction are example operations. |
| U11 | Save and load pipeline settings as JSON files. |
| U12 | Automatically restore the last-used pipeline at application startup. |
| U13 | Select a source folder and optionally search for photos recursively. All indexed source names must be unique ignoring extension and case, including across folders. List conflicting names, mark their thumbnails, and disable Start processing until the conflicts are resolved and sources rescanned. |
| U14 | Require an output path before batch processing and reject a destination equal to the source folder. Provide a shortcut to a subfolder in the source directory. Create missing output folders when processing starts. |
| U15 | When recursive search is enabled, also reject a destination inside the source folder. |
| U16 | Display discovered source files in a thumbnail grid. Double-click a thumbnail to open its source preview. The preview window offers **Run pipeline** for that photo. Omit separate preview buttons above the photo list. |
| U17 | Every image comparison offers **Side-by-side** and **Overlay**. Overlay shows the result by default and the input while Shift is held. Space has no preview action. Use a stage card's **Preview** or **Preview in pipeline** action to compare the selected stage's input and output in a modal window. The input is the source for **Preview** and the result of preceding enabled stages for **Preview in pipeline**. Edit that stage's parameters in the window, with automatic refresh or **Preview changes** as appropriate. Ask whether to save changed parameters when the window closes. |
| U18 | Support a temporary folder for processing artifacts. |
| U19 | Sequential mode processes one image through every stage, exports it, then moves to the next image. |
| U20 | Staged mode processes every image through one stage, persists intermediate results, releases that stage's model resources, then advances to the next stage. |
| U21 | Implement the application in Python 3.14; assume Python 3.14 is already installed and available system-wide. |
| U22 | Use a Python virtual environment containing all required application packages. |
| U23 | Decompose the application into modules so new pipeline operations are easy to implement and add. |
| U24 | Provide a root-folder CMD script that checks or prepares the virtual environment. |
| U25 | Provide a root-folder CMD script that runs the application with its virtual environment, with options to specify photo sources and load a specific pipeline instead of the last-used pipeline. |
| U26 | Application configuration specifies the AI checkpoint folder and temporary-artifact folder. |
| U27 | Only setup asks for devices. It prompts independently for ONNX Runtime (CUDA, DirectML, CPU) and PyTorch (CUDA, CPU). CUDA is the default at each prompt. |
| U28 | Setup installs or updates the selected build of each runtime and their dependencies in the Python 3.14 virtual environment. |
| U29 | Launch uses the two devices recorded by setup. The development machine uses ONNX Runtime DirectML and PyTorch CPU. |
| U30 | Provide detailed logging, especially useful warning/error feedback, to support tool improvement and bug investigation. |
| U31 | Use PySide6 with Qt Widgets for the initial desktop GUI. |
| U32 | Keep the GUI separate behind an application boundary so another toolkit can replace it if problems arise. |
| U33 | Stages return image state: they may change pixels, add/update contextual analysis data, or do both. Later operations can use optional context such as face/eye/teeth/person regions. |
| U34 | Transfer standard EXIF fields, including camera and capture information, to the final image and identify processing by this tool. Omit MakerNotes and other private EXIF tags from every export. BMP exports omit EXIF entirely. |
| U35 | App name: Auto ReTouch (exact capitalization). |
| U36 | Every editable pipeline stage can be skipped by turning it off. |
| U37 | A stage missing a required AI model file must be turned off and show an error status on its own UI card. |
| U38 | Offer a separate window listing all models required by available operations, showing installation state, user-initiated downloads for missing files and progress. Keep manual installation available with version, publisher link, filenames and destination paths under the configured model folder (`models/` by default). |
| U39 | Retouch all exposed human skin, including multiple people in one photo. Face/neck-only coverage is insufficient for the first version. |
| U40 | Provide export settings. Support JPEG, JPEG XL, PNG, TIFF and BMP with format-specific controls. Omit EXIF when exporting BMP. |
| U41 | Plan WebP and AVIF export support for later versions. |
| U42 | Paid photography requires commercial-use rights for the actual checkpoints and dependencies used in that pipeline. |
| U43 | Minimum system RAM is 16 GB. |
| U44 | After source indexing, reserve temporary space of at least the largest uncompressed source image plus 200 MB in sequential mode, or all source images uncompressed plus 200 MB in staged mode. |
| U45 | Reserve output free space estimated as twice the total compressed size of the selected source files. |
| U46 | Development hardware is an AMD Ryzen 7 7840HS APU with Radeon 780M Graphics and reported DirectX 12 Ultimate support; NVIDIA CUDA hardware is unavailable here. |
| U47 | App author: Neyrome. |
| U48 | Provide an in-app UI for editing application configuration. |
| U49 | Give batch photo retouching higher implementation priority than logging and application maintenance. |
| U50 | Previews run without a destination folder. Keep preview images in memory and discard them when the preview window closes. |
| U51 | The Alibaba skin-retouching stage accepts the incoming image or one crop per face when an upstream stage supplies face rectangles or masks. Its input limit is 5000 pixels on the longest side. Warn before reducing an oversized input. If the user continues, preserve aspect ratio, reduce its longest side to 5000 pixels, process it, and scale the result back to its exact input dimensions. |
| U52 | Application settings provide independent methods for downscaling and upscaling. Every stage that scales images can override either method on its own stage card. |
| U53 | Each stage card shows the algorithm name, implementation version, enable checkbox, tagged In and Out rows, stage-specific controls, both stage previews, and move, remove and settings actions. Required and optional inputs are visually distinct. The Alibaba settings menu opens the publisher page and checks required model files. |
| U54 | Every pixel-editing stage offers a blend mode, including Normal, Screen and Darken, and a blending slider from 0.0 to 1.0 to apply its edits over the stage input. |
| U55 | Every **Run pipeline** in the main photo preview shows a modal progress dialog with the current stage and overall elapsed time. Automatic stage preview updates use a fixed-size progress bar that stays visible while idle. Explicit stage updates use a modal or overlay progress panel. Showing progress keeps the comparison panes and settings in place. |
| U56 | Update batch disk status automatically when the user chooses a source folder, chooses a destination folder, or rescans the source. |
| U57 | **Start processing** opens a modal window showing progress, **Pause**, **Continue**, and **Break**. Ask for confirmation before breaking processing. |
| U58 | Support zoom and pan in every image preview. Keep both comparison panes at the same zoom and position and preserve the view when holding or releasing Shift in Overlay. |
| U59 | Provide a true 100% view in every photo and stage preview. Show one full-resolution image pixel per physical display pixel, with synchronized zoom and pan across input and result. |
| U60 | Defer existing-output checks until **Start processing**. If planned filenames already exist, ask whether to stop, skip the affected photos, or overwrite those files. |
| U61 | When first browsing for an output folder, open the picker in the selected source folder if one is available. |
| U62 | Face detection provides a pixel margin for expanding detected rectangles. Alibaba skin retouching has a **Use face rects from context** checkbox to choose whether it uses those regions. |
| U63 | Settings specifies the pipeline preset folder, defaulting to the application's `pipelines` subfolder. A picker above the stages lists its JSON presets. Ask for confirmation before loading a preset when the current pipeline has unsaved changes. |
| U64 | Provide **Check all** and **Uncheck all** buttons for including or excluding all photos in the image list. |
| U65 | Show elapsed processing time and estimated remaining time in the batch processing window. |
| U66 | Generate all source thumbnails once per scan and cache them for reuse when scrolling. |
| U67 | Clean up temporary job folders when their contents are no longer needed. Preserve checkpoints required to resume a job. |
| U68 | Discard the batch when the progress window or application closes, including unfinished work. To continue later, start a new batch with the current pipeline and choose to skip existing output files. |
| U69 | Provide a button in the progress dialog to export all warnings and errors for the current batch to a local text file. |
| U70 | Store persistent desktop state in `state.json` in the application root. Restore the last pipeline, source selection, and sizes of the main, photo preview, stage preview and batch processing windows. Store job working data in the configured temporary folder. |
| U71 | Remember recursive source scanning, processing mode, export destination, selected format and format-specific settings across launches. Ask how to handle existing files when starting each batch that encounters them. |
| U72 | Ask for confirmation before closing the application. Declining keeps the workspace and any running batch open. |
| U73 | Provide separate **Skin tone smoothing (Alibaba)** and **Blemish cleanup (Alibaba)** stages. Omit the combined stage from the operation list and ignore its entries when loading pipeline JSON. |
| U74 | Keep each stage's named output for the current photo until the pipeline ends or a later enabled stage writes the same key. Multiple later stages can read the same output across pixel edits. Spatial data must match the photo and its coordinate frame. |
| U75 | Provide Skin shine reduction using the existing exposed-skin mask, with adjustable strength and a preview of the affected areas. Run its reflection estimate on the setup-selected ONNX Runtime backend, including CPU. |
| U76 | Offer **Show affected pixels** and **Pixel difference** in both stage previews for every operation that changes pixels. Show the selected stage's edits after blending as a highlight or as the absolute difference per RGB channel. |
| U77 | Provide **Protect facial features** for eyes, eyebrows and lips and connect its protection mask to **Skin shine reduction**. |
| U78 | Both Alibaba retouching stages run on the PyTorch device selected in setup, CPU or CUDA. Each new neural stage supports every compatible backend offered for its inference runtime. |
| U79 | Provide separate High Pass and Low Pass filter stages using the ONNX Runtime backend selected during setup. |
| U80 | Run the Auto exposure tone curve and Fixed white balance correction on the ONNX Runtime backend selected during setup. Keep Automatic white balance on the CPU. |
| U81 | Provide an editable Levels stage similar to a photo editor's Levels adjustment, with a GIMP-style settings editor. Use ONNX if it speeds up the stage by more than 1.5×. |
| U82 | Provide a separate Auto Levels stage that calculates and applies levels independently to every incoming photo. |
| U83 | Provide an Auto color grade stage using the local CSRNet PyTorch checkpoint. |
| U84 | Provide an optional Adaptive exposure correction (IAT) stage for the incoming photo, with the standard stage blending controls and local ONNX Runtime inference. |
| U85 | Restore unchanged photo choices, add independent pins and review notes, provide a compact filterable contact sheet and protect unfinished batch disposal with confirmation. |
| U86 | Explain operation effects, readiness, effective targets and unavailable preview inputs. Support reversible pipeline editing, explicit draft application and inspection across a pinned sample. Reuse validated results for display changes within bounded memory. |
| U87 | Show actionable batch progress and per-photo outcomes, grouped causes, selection of failed photos for another batch and inspection of verified exports. |
| U88 | Keep text fields, buttons and other controls dark and readable in the Dark theme. Offer Small (80 px), Medium (160 px) and Large (320 px) thumbnails. |
| U89 | Use the approved dark-only design for Auto ReTouch in the current PySide6 desktop, preserving the workspace and preview workflows. |
| U90 | Extend both scaling menus with Bicubic, Mitchell–Netravali, Lanczos 2 and Lanczos 3. Add Area averaging and Gaussian for reductions and Bicubic smoother and Catmull–Rom for enlargements. Explain each choice's advantages and drawbacks in the existing desktop style. Use ONNX where measured scaling speed is at least 1.2× the baseline. |
| U91 | Provide Shadows and Highlights with manual tonal controls and Automatic Portrait Exposure with subject metering and background protection. Include a separate full-pipeline test preset for dim and overly bright portraits. |
| U92 | Allow free checkpoints for personal photo libraries where their terms permit personal use. Show a visible **non-commercial** label on each stage card using a checkpoint without confirmed commercial rights. |
| U93 | Offer multiple independently selectable deblurring stages for different conventional algorithms and AI models. |
| U94 | Detect motion blur direction and length per photo in a separate analysis stage and expose the measurement to Wiener deblurring. |
| U95 | Estimate missed-focus blur radius per photo in a separate stage and expose it to Wiener and Richardson–Lucy deblurring. |
| U96 | Keep the current desktop style. Let users discover operations by task, effect, everyday search terms or model, inspect before adding, and return to favorites or recent choices. Offer explicit, undoable additions with required analyses and help resolve existing dependencies in the right order. Support repeated and in-place insertion, stage and blocker navigation, collapse all, preview scope guidance and review of filtered photos without losing the contact sheet filter. |
| U97 | Show progress for long-running models, allow users to cancel a preview, and flag slow models on their operation cards. |

For U97 the initial list of slow models, tile-based estimates and cancellation
boundaries are implementation choices. See [preview behavior](pipeline.md#preview-meaning).

For U96 the six task names, search vocabulary, keyboard shortcuts, recent
history limit and fixed review set while a preview is open are implementation
choices. The selected task browser updates the earlier U09 layout. See
[editor behavior](pipeline.md#finding-and-inserting-operations) and
[verification](verification/operation-browser.md).

For U95 the initial design uses a shared Gaussian radius. Whole-image
measurement, optional measurement on detected faces, automatic thresholds
and skipping uncertain results are evaluation choices.
[Defocus analysis](stages.md#detect-missed-focus)

For U94 the initial implementation estimates one global straight streak from
3 to 20 px. Automatic use is opt-in. The detection thresholds, range and
decision to leave uncertain photos unchanged with a warning are evaluation
choices. [Motion analysis](stages.md#detect-motion-blur)

For U92–U93 the initial algorithms, checkpoints, guide smoothing, tile sizes
and parameter defaults are implementation choices. Portrait quality is still
under evaluation. See the [deblurring decision](decisions/0008-deblurring.md).

For U91 the metering thresholds, curve shapes and test strengths are evaluation
choices. The photographer still needs to assess the results across lighting
setups and natural skin tones. [Stage behavior](stages.md#automatic-portrait-exposure)
and [verification](verification/portrait-exposure.md).

U85–U87 were requested on 2026-12-14. The editable name `Exports`,
the specific shortcuts, history and cache limits and the review tags are
implementation defaults. Portrait acceptance, per-image parameter overrides
and automatic preset changes are outside these desktop updates.

U89 was requested on 2026-12-16. The graphite palette, blue accent, toolbar
icons, sliding stage switches and responsive inspector are implementation
choices based on the approved previews. Windows high contrast retains priority.

For U90, retaining Bilinear as the default, making detail preservation opt-in
for oversized Alibaba inputs and selecting acceleration by workload size are
implementation choices. [Scaling behavior](pipeline.md#processing-scale-settings)
and [measurements](verification/scaling.md).

### Desktop workflow refinements approved on 2026-11-19

- **New pipeline** asks for confirmation before clearing the stage list. Each stage card keeps Move up, Move down and Remove visible to the left of its fold button.
- Rescanning the same source preserves inclusion, the viewed photo and grid position for surviving files and reports additions and removals.
- Keep stage cards expandable, summarize export settings and keep the included count, readiness and Start processing visible in the workspace. When no stages are enabled, indicate export-only processing and offer a preset shortcut.
- Provide Previous and Next in the photo preview with the current position, synchronized zoom and comparison mode. Show stage-specific pipeline warnings with access to the affected stage. Enable fixed white-balance adjustments in Fixed mode.
- Inspect the affected photo or frozen operation from batch diagnostics and return to the open batch. The progress window offers filters for failures and warnings and an action to open the export destination after processing.

### Feature priorities

1. **Primary workflow.** Import and preview photos, apply automatic color
   correction and retouch all exposed skin across multiple people, tune the
   Natural and Beauty presets, and run recoverable batches with verified JPEG
   export. Validate the appearance and resource use on representative batches.
2. **Lower priority.** Detailed logging, diagnostics tools, and application
   maintenance features. Keep actionable processing errors and basic job status
   available as part of the batch workflow.

The [implementation backlog](backlog.md#implementation-priorities) applies this
order to the remaining work.

The following sections are the proposed MVP baseline, rather than additional
user-confirmed requirements. Typical image dimensions, retouching examples, CPU
requirements, and model compatibility/quality remain to be established. The user
has now provided a local testing folder with seven JPEG study shots (2026-11-17).
Representative coverage and visual acceptance remain unreviewed.

## Proposed functional baseline

| ID | Behavior |
| --- | --- |
| F01 | Index JPEG files from the selected source folder using the recursion setting; show a thumbnail grid, file count, and original-image preview. |
| F02 | Supply editable Natural and Beauty pipeline presets. Stage parameters, including color and skin intensity where applicable, belong to the individual operations. |
| F03 | Correct exposure, white balance, tonal balance, and unwanted color casts conservatively. Allow color correction to be disabled for intentional lighting or grading. |
| F04 | Reduce temporary blemishes and uneven skin tone, with adjustable smoothing and protection of skin detail. Exact operations depend on the engine evaluation. |
| F05 | Provide before/after previews for the whole pipeline and the stage comparisons in U17, with full-resolution detail inspection as specified in U59. |
| F06 | Allow per-image settings and selected-image reprocessing. |
| F07 | Reuse a common preset for a studio setup while estimating corrections per image. Avoid normalizing distinct natural skin tones to one target tone. |
| F08 | Show queued, running, completed, failed, and canceled work, with progress, estimated remaining time, and actionable errors. Review flags are separate from execution status. |
| F09 | Pause at a safe boundary, continue the open batch, or cancel remaining work in either scheduling mode. |
| F10 | Continue past an isolated corrupt image or processing failure and provide a batch summary. |
| F11 | Export settings provide format and encoder controls, original pixel dimensions by default, destination, and names. Preserve originals and handle output-name collisions explicitly. Keep export adapters separate for later WebP and AVIF support. |
| F12 | Preserve standard source capture EXIF in metadata-bearing exports and add tool/version processing provenance. Normalize orientation, dimensions, and profile-related fields to match the actual output; keep original capture time and author/copyright information. |
| F13 | Every editable stage has an on/off control. Turning it off preserves its position and parameters; allow multiple instances of the same operation with distinct parameters. |
| F14 | Validate pipeline structure/parameters separately from asset availability. Load structurally valid pipelines with missing checkpoints, turn affected stages off, and show their errors. Unknown schema/operations and invalid parameters remain explicit import errors; enabled stages with unresolved required context block processing. |
| F15 | Preserve relative source subdirectories in destination by default, preventing same-name inputs from different folders from colliding. Existing-output policy is explicit; no silent overwrite. |
| F16 | Snapshot inputs and pipeline settings at batch start. Editing the pipeline affects previews and future jobs, not the running job. |
| F17 | In staged mode, use lossless intermediate data with defined precision and color metadata, retaining required masks and other artifacts. Encode the selected output format only at export. |
| F18 | Let the user configure the temporary root; create a dedicated job subdirectory, check free space, and provide safe cleanup of application-owned artifacts. Preserve required artifacts for resumable jobs. |
| F19 | Proposed script names are `prepare_env.cmd` and `run.cmd`. Preparation creates or verifies a project-local `.venv` using Python 3.14 and installs reproducible application dependencies. A check-only mode does not create or modify the environment. |
| F20 | The launcher invokes `.venv\Scripts\python.exe` explicitly. It forwards repeatable `--source` paths and optional `--pipeline` and `--config` paths. It opens the application without automatically starting photo processing. |
| F21 | Keep machine-local configuration separate from portable pipeline JSON. Resolve relative checkpoint/temporary paths against the configuration file's directory, and validate the effective folders before processing. |
| F22 | Setup records both selected backends in environment-owned metadata after both pass execution checks. Switching removes conflicting runtime builds. |
| F23 | Each neural operation declares its inference runtime, supported devices and model formats. Launch uses the two recorded devices. Missing metadata, unavailable hardware, or incompatible stages produce actionable errors. Backend selection is setup-only and automatic fallback is disabled. |
| F24 | Persist structured logs with readable console/UI messages and correlated session/job/image/stage context. Include actionable warnings, exception tracebacks, retry outcomes, effective pipeline/model/backend versions, and stage timings. |
| F25 | Provide searchable/filterable diagnostics, links to affected images/stages, copyable error details, and per-batch warning/error summaries. Tracebacks are available at normal logging verbosity. |
| F26 | Log setup, launch, worker, and native-runtime failures where observable. Support configurable verbosity and bounded log rotation/retention outside processing scratch; report logging failures explicitly. |
| F27 | Export a local diagnostics report containing relevant logs, configuration/pipeline and runtime details with consistent path redaction. Exclude photos and model weights by default; no automatic upload. |
| F28 | Expose toolkit-independent application commands, state snapshots, results, and events. GUI adapters call these contracts; pipeline, operations, jobs, model backends, configuration, storage, and diagnostics do not depend on Qt. |
| F29 | Confine PySide6 widgets, Qt item models, signals, image-display objects, and UI-thread dispatch to the Qt adapter. A future toolkit switch replaces that adapter and startup wiring while retaining application and processing services. |
| F30 | Represent analysis as typed, versioned context with producer, confidence and coordinate information. Operations declare required, optional and provided keys. Validate the latest upstream value's type, source and geometry before use. Missing or incompatible required targeting data blocks the edit. |
| F31 | Context-only stages preserve pixel data and offer overlay/measurement previews. Persist context and source metadata in staged artifacts and include dependency versions in cache validation. |
| F32 | Keep EXIF preservation and final processing markers in mandatory export infrastructure. Validate required metadata after writing; report metadata loss/marker failure as export failure. |
| F33 | Distinguish manually skipped stages, ready stages, and unavailable/error stages. Missing-model cards show the required files, expected local locations, and a recovery action with text/icon feedback. Keep parameters editable and prevent activation until all required assets are valid. |
| F34 | Recheck assets after pipeline/configuration changes, on explicit recheck, and before execution. When restored, clear the asset error but leave an automatically disabled stage off until the user enables it. Log the transition and revalidate downstream context dependencies. |
| F35 | The stage card shows the required files and paths and provides Open model page using the publisher URL. The user downloads and places the files, then selects Recheck to validate them locally. |
| F36 | Estimate scratch/output reservations after indexing and whenever the mode, folders, input list, or relevant processing settings change. Show the assumptions and required/available space per storage volume; prevent start when the required reservation cannot be met. |
| F37 | Provide a settings editor for machine-local configuration, including checkpoint, temporary-artifact, and log folders plus logging options. Show effective values and the active configuration file; validate through shared application services, save atomically, and show actionable validation/write errors. Cancel discards unsaved edits. Keep backend selection setup-only and preserve active job snapshots. |

## Disk space budgeting

For the indexed, selected inputs, define `S` as their summed compressed file sizes,
`Umax` as the largest uncompressed working-image size, and `Usum` as the summed
uncompressed working-image sizes. The confirmed minimum reservations are:

| Reservation | Minimum free space |
| --- | --- |
| Sequential temporary storage | `Umax + 200 MB` |
| Staged temporary storage | `Usum + 200 MB` |
| Output storage | `2 * S` |

Compute uncompressed bytes from image dimensions, channels, and the actual working/
intermediate sample precision, without assuming JPEG file size equals decoded
size. Inspect metadata/index entries incrementally; do not decode and retain the
whole batch to estimate it. Identify unreadable inputs and incomplete estimates
explicitly rather than treating unknown sizes as zero.

The formulas are baseline minimums, not a guarantee that arbitrary stages fit
within them. The proposed implementation adds known mask/context artifact storage,
file-format overhead, and transactional-write peak space when needed, exposing
each addition in the estimate. In particular, writing a new staged image before
reclaiming its predecessor can need an additional image-sized allowance. Prefer
rolling reclamation to retaining two complete batch generations.

If temporary and destination folders share a volume, sum their reservations before
comparing with that volume's free space. For separate volumes, check each one.
Existing source files already consume disk space and are not reserved a second
time. Resume estimates account for valid job artifacts already present.

`2 * S` is the agreed output estimate, not an enforced file-size ceiling. Monitor
free space during processing and preserve recoverable state on exhaustion; never
silently reduce JPEG quality or image resolution to fit the estimate. Checkpoint
provisioning and any other known storage needs are accounted for separately.

The [Runtime and launch contract](runtime.md) defines proposed script behavior,
launch options, configuration format, and dependency validation. These contracts
now include implemented runtime scripts and startup modules; processing contracts
remain partly planned. Pipeline/reference contracts, headless JPEG decode/export,
source indexing, disk preflight and both batch schedules are implemented. Both
schedules run through a toolkit-independent worker service. The Qt desktop
workspace supports source discovery, thumbnails, pipeline editing, synchronized zoom and pan in
previews, batch controls, and saved-job monitoring. See
[desktop workspace evidence](verification/desktop-workspace.md),
[runtime evidence](verification/runtime-foundation.md),
[pipeline evidence](verification/pipeline-contracts.md),
[JPEG evidence](verification/jpeg-boundary.md) and
[batch preflight evidence](verification/batch-preflight.md),
[sequential job evidence](verification/sequential-jobs.md),
[staged job evidence](verification/staged-jobs.md), and
[worker evidence](verification/worker-transport.md).
The [Logging and diagnostics contract](diagnostics.md) defines event context,
failure presentation, retention, and local bug-report evidence.
The [Initial stage catalog](stages.md) proposes image analysis, global correction,
portrait detection/parsing, and targeted retouching operations with metadata rules.

## Pipeline and folder behavior

The first editor is an ordered list with parameter panels. JSON portability is
required; graph branching and ComfyUI file-format compatibility are not part of
the initial specification. Pipeline settings and preview behavior are detailed in
[Pipeline contract](pipeline.md).

Validate the source, recursion setting, destination, temporary directory, and
planned output paths before batch processing. Selecting another source folder or
enabling recursion immediately revalidates the batch destination. Preview validates
the indexed source and the stages it runs. It uses neither the batch destination
nor the temporary directory.

Compare resolved filesystem locations rather than raw path strings. On Windows,
account for equivalent case, separators, trailing separators, and junction or
symbolic-link aliases; use directory identity where needed. Descendant checks
must compare directory boundaries, so `C:\photos2` is not inside `C:\photos`.
Reject paths whose required relationship cannot be established safely.

A destination inside the source is allowed when recursion is off, subject to
normal writeability and output-collision checks. Freeze the discovered input list
before processing and never overwrite any original input. Do not follow directory
junctions or symbolic links during recursive search by default; this avoids loops
and traversal into unintended directories.

The example operation catalog is not a claim that particular implementations or
checkpoint packages are already selected. Each operation must pass its own
quality and resource validation.

## Preset intent

**Natural** uses restrained cleanup and tone evening, preserving visible texture,
freckles, moles, facial hair, makeup, facial structure, and the subject's appearance.

**Beauty** permits stronger smoothing and tone evening while retaining believable
detail and the subject's appearance. It does not imply face or body reshaping.

Both presets expose intensity controls. Do not promise that a model can always
distinguish a temporary blemish from a permanent feature. Evaluate that distinction
on representative examples, favor conservative changes when uncertain, and allow
the user to inspect or bypass the result.

Coverage includes visible face, neck, arms, hands, legs, and other exposed skin
across multiple people. Skin-region analysis must exclude clothing/background and
preserve per-person associations and natural tone differences. Models covering
only faces cannot by themselves satisfy this scope.

## Reliability and resource requirements

- Process the reference batch without retaining all decoded images in RAM or VRAM.
- Validate bounded CPU image buffers, caches, queued results, and mask artifacts
  against the 16 GB system RAM target. Disk reservations do not establish RAM or
  VRAM sufficiency; measure those independently.
- Operate within the actual available memory of the minimum GPU, including memory
  used by Windows and the display. Validate supported image sizes experimentally.
- Never silently reduce exported resolution to work around memory limits.
- Keep the interface responsive while work runs in a separate processing process.
- Freeze job state, settings and model versions for the open batch.
- Journal progress per image and stage so an open batch can continue from a
  checkpoint. A new application session starts a fresh batch.
- Sequential and staged execution implement the same ordered pipeline. Their
  output must agree within a documented numerical tolerance for the same inputs,
  parameters, checkpoints, precision, and seed where relevant.
- Stage-major execution must not keep all neural checkpoints resident. Validate
  resource release at stage boundaries on the minimum GPU.
- Develop and verify core UI, JSON, path rules, scheduling, artifacts, and recovery
  on CPU without requiring CUDA. Use compatible real models for AMD GPU integration
  tests; synthetic reference stages verify orchestration, not retouching quality.
- AMD/CPU validation does not satisfy NVIDIA minimum-hardware acceptance. CUDA
  compatibility, 6 GB memory behavior, model release, full-batch stability, and
  performance remain unverified until exercised on actual target hardware.
- Mark work complete only after the exported file has been validated and finalized.
- Run imports, previews, processing, review, exports, and recovery without internet
  access once the application and model assets are installed.
- Prepare the project-local environment against the user's installed Python 3.14.
  Do not bundle or install another Python interpreter or silently select another
  Python minor version to accommodate a dependency.
- Validate all selected packages and neural runtimes on Windows with Python 3.14
  before committing to them. Record model checksums and redistribution terms;
  provision checkpoint assets separately in the configured checkpoint folder.
- Establish commercial-use rights for the actual selected checkpoints and their
  dependencies before adopting them for paid photography. A code repository's
  license alone does not establish the pretrained weights' usage terms.

## Acceptance evidence

1. **Visual quality:** compare Natural and Beauty on an agreed local evaluation
   set, including different skin tones, ages, portrait distances, lighting,
   makeup, facial hair, and visible skin features. Record user judgments at whole
   image and 100 percent detail scales; establish the required acceptance rate
   before choosing the production engine.
2. **Batch operation:** exercise both sequential and staged modes with
   approximately 500 representative JPEGs on the minimum hardware. Record
   dimensions, GPU, CPU, RAM, driver/runtime/model
   versions, total duration, per-image latency distribution, peak RAM/VRAM,
   failures, and review rate. A couple of hours is an acceptable reference,
   not a pass/fail deadline.
3. **Recovery:** interrupt a batch and restart. Preserve completed outputs and
   retry interrupted work without silently duplicating or overwriting files.
4. **Failure handling:** include corrupt inputs, unavailable output destinations,
   insufficient disk space, and GPU memory exhaustion. No input is silently lost
   from the final job accounting.
5. **Offline operation:** validate the installed application with networking
   unavailable through a complete import-to-export workflow.
6. **Image integrity:** verify originals are unchanged, output files decode,
   dimensions and orientation are correct, and color profiles are handled as
   configured.
7. **Pipeline persistence:** round-trip pipelines with reordered, disabled, and
   repeated stages through JSON without changing settings. Verify last-used
   restoration and clear errors for invalid JSON, unknown versions/operations,
   invalid parameters. Missing checkpoints must load into disabled/error stages
   without losing their settings or silently falling back to another pipeline.
8. **Folder validation:** check missing destination, equal locations and aliases,
   recursive descendant rejection, non-recursive descendant allowance, sibling
   directories with matching name prefixes, source/recursion changes, and duplicate
   input filenames in different subfolders.
9. **Previews:** verify whole-pipeline and stage previews use the configured
   operation implementations. Check each stage comparison's baseline, modal
   settings edits, refresh behavior, save/discard, and rejection of outdated results.
10. **Staged artifacts:** verify intermediate round-trip precision and metadata,
    mode equivalence, model release, per-stage recovery, low-disk handling, and
    cleanup limited to the job's own files.
11. **Environment and launcher:** exercise preparation, repeated preparation,
    check-only mode, missing/wrong Python, invalid existing environment, dependency
    failures, quoted paths with spaces/non-ASCII characters, and invocation from
    another working directory. Verify the application and workers use Python 3.14
    from `.venv`, with errors returned as nonzero exit codes.
12. **Launch settings and configuration:** check explicit-pipeline precedence over
    last-used state, repeatable source paths, unavailable inputs, relative-path
    resolution, invalid configuration, and configured checkpoint/temporary folders.
    Explicit invalid options must fail clearly without silently loading another
    pipeline or starting a job.
13. **Setup backends:** verify the two interactive menus and their CUDA defaults,
    repeated preparation, backend switching without conflicting packages, ready
    metadata, failed-update handling, and check-only validation without prompting.
    Verify launch uses the recorded device for each runtime, reports unavailable hardware
    or incompatible stages, and cannot override it through CLI/config or silently
    switch backends. Compare CPU/DirectML/CUDA model outputs in separately prepared
    setups on the same inputs where available, with documented tolerances and
    cache invalidation across providers/precision changes.
14. **Diagnostics:** verify warning/error context, exception capture at INFO,
    multi-process correlation, retry/failure summaries, setup/startup logging,
    worker termination, rotation, and logging-storage failures. Export a local
    report and check useful failure evidence, path redaction, and exclusion of
    photo/model content. Detailed cases are in `docs/diagnostics.md`.
15. **GUI separation:** import and exercise application/processing services without
    importing PySide6 or creating a GUI event loop. Verify command/event flows
    with a headless consumer, enforce import boundaries, and separately smoke-test
    the Qt adapter's display, user actions, progress, and error presentation.
16. **Context and metadata:** verify unchanged pixels in context-only stages,
    region coordinates/masks across orientation and scale, optional/required/stale
    context behavior, and context persistence in both modes. Verify EXIF capture
    values and author/copyright survive export while output technical tags and
    tool/version provenance are correct. See `docs/stages.md` for detailed cases.
17. **Stage availability UI:** verify manual skipping, missing one of several
    required model files, disabled/error cards on import and last-used restore,
    expected filenames/paths, activation prevention, recheck/recovery without
    auto-enabling, and dependency messages after a producer is disabled. Confirm
    manual installation and user-initiated downloads, checksum failures,
    cancellation, recovery and no silent stage omission from an active job.
18. **Export and resource planning:** verify format settings reach the exporter,
    supported metadata survives in JPEG, JPEG XL, PNG and TIFF, BMP omits EXIF, and output size assumptions remain visible. Check disk
    formulas on empty/single/mixed-resolution batches, shared/separate volumes,
    unknown dimensions, pipeline changes, resume, and low-disk transitions. Measure
    CPU memory against 16 GB and include multi-person/full-body skin examples in
    subsequent visual validation.
19. **Configuration editor:** edit and persist machine-local settings in the UI,
    reopen the application, and verify the saved values and configuration-relative
    paths. Check cancel, invalid values, failed writes without losing the last
    valid configuration, checkpoint revalidation, and unchanged active job
    snapshots. Verify the editor cannot change the setup-owned backend.
20. **Product identity:** verify the app name is exactly `Auto ReTouch` and the
    app author is `Neyrome` in application identity and distribution metadata.
    Export software provenance uses the app name/version without replacing the
    source photographer's author/copyright metadata.

## Initial exclusions and open decisions

Proposed exclusions: RAW processing beyond DNG import, manual brush editing, face/body reshaping,
background replacement, cloud processing, and training a model from scratch.

Open decisions: representative image dimensions and maximum supported size;
examples of acceptable Natural and Beauty output (photos to be provided later);
CPU requirements; actual working-image precision and
intermediate format; distribution audience; checkpoint commercial-use evidence
and compatibility/quality; later export-codec implementation and metadata support.
These can be resolved during planning and engine evaluation without repeatedly
asking for approval of routine implementation choices.
