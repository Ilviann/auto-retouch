# Desktop workflow and model installation

Checked 14–15 December 2026 on the Windows development machine with project
Python 3.14.7, PySide6 6.12.0, ONNX Runtime DirectML 1.24.4 and PyTorch CPU
2.15.0. These checks cover U14–U17, U38, U68–U72 and U85–U87 in the
[requirements](../requirements.md). See the [usage guide](../../README.md)
for the current controls. Setup, runtime selections, processing algorithms and
photographer-owned presets were left unchanged.

## Installation and output paths

- The operation registry resolves eight active model entries and nine files.
  The two-file IAT entry counts as one model. The retired combined Alibaba
  operation is excluded. All nine local files passed SHA-256 verification.
- HTTPS requests for byte zero reached all nine pinned publisher files. Each
  returned HTTP 206 with a total matching the manifest. These requests checked
  availability and size only. No full model was fetched from the network.
- The Qt queue installed all nine files (309,766,875 bytes) into an empty
  temporary root using the existing local files as response streams. The
  downloader, scratch files, checksums, publication, status updates and stage
  recovery followed the application code. All eight showed verified. Previously
  unavailable stages remained off. A dependent operation remained blocked
  until its input was enabled.
- Generated transfers covered missing and partial installs, multiple operations
  sharing a model, checksum and size failures, timeout, cancellation while a
  read was pending, removing a queued item, closing during a transfer, invalid
  origins and an existing file appearing just before publication. No test
  overwrote a conflicting file or left a partial download.
- **Use Exports** fills an editable child of the single source root with
  recursion off. The nearest existing parent supplies preflight permissions
  and space. Preflight left the requested path absent. Start created multiple
  missing levels in both schedules and produced a verified export. Access
  failures, recursive destinations, original aliases, blocked parents, existing
  file decisions and a late collision were also checked.

## Desktop workflow

| Area | Verification |
| --- | --- |
| Photo choices | Restore after restart and reordered sources, separate recursion scopes, five recent selections, replacement and removal notices, invalid choices, pins, tags, note export and filter-aware bulk inclusion. |
| Batch disposal | Escape, window close and discard protect paused work. Keeping the batch preserves Continue and the report. Confirmed application exit uses one prompt. |
| Editor | Dependency guidance names upstream producers. Standalone previews needing context offer an explicit scope change. Missing models force stages off. Undo, redo, duplicate, reset, grouping a draft into one edit and failed persistence are exercised. |
| Preview | Compare pinned photos with one local draft. Track results by settings, preserve detail across the return to pipeline comparison, reject stale results, test neutral and Levels picking, physical zoom, overlay and resize consent. Repeat display changes reuse a bounded blended result. |
| Outcomes | Real subprocess runs, both schedules, progress, pause, recovery, cancellation and diagnostic overflow. A mixed-result run separated warnings and failures, preserved report access and selected only failures before fresh preflight. Cause groups count each image once and row details use the selected photo’s message. |
| Verified export | Open the source and actual output using the saved receipt. Covered JPEG, JPEG XL, PNG, TIFF and BMP. A modified export was rejected. |

### Dark-only workspace and previews

On 16 December 2026 the single dark workspace superseded the theme picker.
The Windows frame stays native. Qt Fusion draws the controls, with the
platform style restored for high contrast. Earlier `appearance` values
remain in local state and no longer select the palette. The same PySide6
adapter draws the contact sheet, stage controls, comparisons and dialogs.

Focused checks used Python 3.14.7, PySide6 Essentials 6.12.0 and Qt 6.12.0
on Windows with Qt's offscreen platform. All 60 tests passed.

| Check | Passed | Coverage |
| --- | ---: | --- |
| `test_desktop_batch` | 46 | Dark fields after restart, simulated high contrast, localized percentage edits and undo, responsive controls, photo choices, previews and worker integration |
| `test_qt_integration` | 10 | Operation catalog, cards, dependencies, display modes, JSON commands and restart |
| `test_models -k desktop` | 2 | Model dialogs, local test streams, progress, cancellation and recheck |
| `test_foundation -k boundary` | 2 | Static imports and a fresh interpreter with Qt blocked |

Ten of the desktop checks also passed at each of 125% and 150% Qt scaling,
including physical 100% inspection, overlay, zoom, keyboard selection, compact
layouts, portrait and mixed thumbnails, the large-text checkbox, draft updates,
restart and contrast switching. Captures used synthetic photo fixtures.
Visual checks covered the empty and populated workspace, export controls,
individual cards, both preview layouts, Levels, Settings, Diagnostics, review
notes, the operation and model lists, and batch progress. The workspace was
checked from 790 × 591 through 1712 × 1004 logical pixels. The stage inspector
moved below the comparison at 736 × 511 and returned to the right at desktop
widths. A clipping warning fits in the footer without changing the tested
comparison geometry during live and manual refresh.

A separate 1024 × 640 offscreen run exercised 500 generated 600 × 900 JPEGs.
All 500 thumbnails loaded with one read per file and zero failures. Scrolling,
filtering by pin and cycling all three sizes three times kept the same cached
icons, selection, pin and exclusion. This was a UI and cache check. Native
Windows frame colors, actual Windows high contrast and portrait quality
remain outside these checks. No setup or backend changes were made.

### Dark theme and thumbnail sizes

On 16 December 2026 the Windows 11 Qt style reproduced pale numeric fields
and tool buttons with Windows set to Light and Auto ReTouch set to Dark.
At that point the app set Qt’s color scheme as well as its palette. System
and high contrast released the override. Older Windows widget styles used
Qt Fusion in Dark mode because they still painted light controls with the
dark scheme.

Checked the rendered workspace, photo and stage previews, Settings, Diagnostics,
review notes, model list, operation picker and progress dialog with synthetic
images. The Settings form scrolls on short displays so fields keep their full
height. All 21 focused checks passed across `test_desktop_batch.py` (17),
`test_preview.py` (2) and the two Qt import boundary tests. Four desktop tests
also ran with the Windows 11 renderer at 100%, 125% and 150% scaling. They
covered theme changes, reopening, simulated high contrast, the inclusion
checkbox with large text, both photo orientations and cache reuse. The
Windows 11 machine also exercised Qt’s older Windows Vista style. Actual
Windows 10 and Windows high-contrast appearance remain unverified.

Small, Medium and Large fit the photo’s longest side within 80, 160 and 320
logical pixels. The frame and filename occupy additional space. One scan
caches up to 320 px per photo, preserving aspect ratio and leaving smaller
sources at their original size. The size selector still stores its index.

On the development machine, an offscreen 1024 × 640 window indexed and
loaded 500 generated 800 × 800 JPEGs in 6.93 seconds using Python 3.14.7,
Pillow 13.0.0 and PySide6 6.12.0. There were 500 unique thumbnail reads and
zero failures across scrolling, filtering and repeated size changes. The
selected photo, pin and exclusion survived. Windows reported a 300.02 MiB
peak working set for the desktop process and 99.93 MiB in use after close.
This check involved no processing stages or models.

### Earlier display and scale checks

Qt offscreen checks used synthetic images, long paths, light and dark themes
and scale factors 1, 1.25 and 1.5. The selected row stayed current and Start
remained visible. No horizontal scroll was needed for the pipeline.

| Window in logical pixels | Grid viewport in logical pixels |
| --- | --- |
| 1024 × 640 | 606 × 406 |
| 1180 × 760 | 762 × 526 |
| 1500 × 930 | 1096 × 696 |

At 1180 × 760, medium size fit 15 complete tiles in the checked layout,
up from eight before this work. The stage dialog placed controls below the
comparison at 736 × 511 and alongside it at 1050 × 720. At 100% the product of
the image scale and device pixel ratio was one. Offscreen checks leave native
multi-monitor transitions, keyboard accessibility with assistive technology
and Windows high-contrast appearance for manual review.

### Synthetic 500-photo contact sheet

Generated 500 small 40 × 30 JPEGs for a UI workload. Scrolling to the end
prioritized visible rows. Exactly 500 unique thumbnail requests completed in
one scan. Filters and tile size changes caused no extra decodes. After closing
and reopening, preflight used 400 included photos and restored 100 exclusions,
four pins and the viewed row (zero-based 498). State occupied 125,845 bytes.
The initial generation, scan, curation, preflight and close took 7.96 seconds.
Peak working set through reopen was 104.6 MiB. The following processing check
used a separate set of synthetic fixtures.

### Two 500-photo desktop processing runs

The offscreen desktop launched actual workers on 500 generated 40 × 30 JPEGs
in a temporary source folder. Both schedules ran image statistics v1 followed
by the CPU reference exposure operation v1 at +0.25 stops with full Normal
blending. Each job created a separate new path under `Exports` at Start. The
outputs used JPEG quality 92, 4:4:4 and non-progressive encoding. These small
inputs intentionally exercised the monitor and diagnostic delivery at a high
event rate. There was no AI inference in this test.

An initial sequential run surfaced incomplete diagnostics. Instrumenting the
live workflow found a table refresh taking 5.065 s while the worker was sending
events. Per-cell content sizing repeatedly measured the table. The desktop now
retains existing cells, sizes the non-photo columns once and stretches the photo
column. The log writer also counts local bytes between directory checks while
continuing to flush each record. The queue size, overload reporting and warning
fallback remain intact.

| Final run | Verified exports | Failed / skipped | Time from Start | Peak worker working set | Longest timed table refresh |
| --- | ---: | --- | ---: | ---: | ---: |
| Sequential | 500 | 0 / 0 | 15.47 s | 52.4 MiB | 16.6 ms |
| Staged | 500 | 0 / 0 | 71.16 s | 56.5 MiB | 14.6 ms |

The desktop process peaked at 118.4 MiB across both runs. Windows
GetProcessMemoryInfo measured the worker process identified by its diagnostic
events, separately from the desktop. Each run grouped the expected
`INPUT_SRGB_ASSUMED` warning for all 500 photos. There were no incomplete
delivery notices in the final runs. The staged monitor showed both processing
passes and the export pass. All 500 pairs matched after RGB decode, retained
the fixture camera tag and survived batch disposal. All original SHA-256 values
matched. The measurements cover small synthetic images on the development
machine and cannot establish portrait throughput or GPU capacity.

## Local portrait check

The seven study JPEGs authorized on 17 November 2026 were each 4000 × 6000.
Their SHA-256 values matched before and after the check. Input names, pixels
and per-photo observations remain private. A temporary application state used
the following v1 pipeline and the existing local checkpoints.

1. YuNet face detection, `2023mar-fp32`, confidence 0.80, expansion zero.
2. Facial feature protection, `float16-bundle-v1-onnx-opset17`.
3. Exposed skin mask, `float32-v1-opset17`.
4. Skin shine reduction at strength 0.5 with protection enabled, Normal blend
   at full opacity.

Each photo had a fresh in-pipeline comparison followed by the affected-pixels
view and absolute RGB difference. The configured ONNX Runtime backend was
DirectML on the reported Ryzen 7 7840HS / Radeon 780M development system.
This run did not profile operator placement, GPU memory or CPU partitions.
The pipeline did not invoke PyTorch.

| Result | Observation |
| --- | --- |
| Completed / failed | 7 / 0 |
| Detections | Seven faces in total. One feature result used conservative whole-box protection. |
| Mask grids | Seven contained a face label and six contained a body label. |
| Pixel check | All seven changed. Zero float pixels changed where the protection-aware matte had zero alpha. |
| Median time per view | Fresh 5.969 s, affected pixels 1.021 s, difference 1.500 s. No stage reruns were logged for the two display changes. |
| Total time and memory | 68.89 s including checks. Peak process working set 1,202.2 MiB measured with Windows GetProcessMemoryInfo. |

The pixel check establishes that the edit stayed within its matte. It gives
no ground truth about the matte itself. Photographer review should use pins
to compare Fit and 100% on adjacent exposures, varied complexions, small faces,
overlapping people, hands and legs. Inspect clothing edges, hairlines, cosmetics
and glasses. Record missed skin, spill, feature loss, color changes and
inconsistency with **Review…** and **Save notes…**. Group coverage, aesthetic
acceptance, minimum RAM, CUDA on a 6 GB NVIDIA device and representative
500-photo processing in both schedules remain open.

## Focused automated checks

Run the selected modules with the prepared interpreter via
`.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -p <module>.py`.
For individual filters append `-k <substring>` once per substring.
The counts below refer to distinct tests, excluding repeated runs.

| Module | Passed | Selection |
| --- | ---: | --- |
| `test_curation` | 4 | Photo choices, recency, validation and reports |
| `test_models` | 7 | Inventory, download and desktop queue |
| `test_pipeline` | 24 | Contracts, guidance, asset checks and editor history |
| `test_preview` | 9 | Display modes, invalidation and rendering |
| `test_qt_integration` | 10 | Cards, preview controls and editor |
| `test_desktop_batch` | 39 | Desktop workflow and real worker integration |
| `test_foundation` | 10 | Filters `boundary`, `restore`, `legacy_state`, `retention`, `simulated_disk_full`, `diagnostic_record_payload` |
| `test_diagnostic_history` | 3 | Rotation, relocation, bounded history and invalid records |
| `test_diagnostic_reports` | 2 | Filters `job_report_uses`, `session_report_includes` |
| `test_settings` | 3 | Filters `explicit_config_restart`, `preset_folder_discovery`, `new_pipeline_replaces` |
| `test_batch` | 21 | Index and path preflight. The Windows hard-link case required permission outside the sandbox. |
| `test_jobs` | 10 | Filters `create_missing`, `staged_passes`, `staged_pause`, `staged_export_receipt`, `mixed_backends`, `frozen_pipeline`, `overwrite_requires`, `reopen_exports`, `all_skipped`, `issue_groups` |
| `test_worker` | 7 | Filters `both_schedules_export`, `invalid_and_overflowed`, `pause_cancel`, `abrupt_worker`, `worker_pauses`, `run_failure`, `launch_failure` |

Total 149 focused tests. The busy-worker test checks the actual transient
exclusive-file lock and its chained exception. The earlier assertion referred
to the legacy byte-range lock. No setup, backend change or full smoke run was
performed.

## Long model previews

Checked 27 December 2026 for U97. The three recent Auto ReTouch 0.1.3 sessions
ended at `STAGE_PREPARED` for the two Restormer v1.0 stages. The logs showed
successful CPU loading, with no exception or evidence of how far inference
had progressed. The same oriented JPEG requires 13 × 19 overlapping tiles.

On the Ryzen 7 7840HS with Python 3.14.7 and PyTorch 2.15.0+cpu, a headless
stage preview of that 3648 × 5472 photo with Restormer v1.0 defocus completed
all 247 tiles in 1,080.30 s. The first render including setup and display
conversion took 1,084.53 s. Changing blending from 15% to 35% took 1.12 s,
changed the result and reused the single inference. The process peaked at
2,061.5 MiB working set across both renders. Both completed without errors
and the source file hash stayed unchanged. This run used the first progress
callback while other checks were running. It establishes completion on this
machine, with no controlled throughput comparison.

After sharing the tile counter across models, a separate run on the same
photo reported 1 of 247 tiles. Cancellation took 4.16 s while the next tile
finished (peak working set 1,894.6 MiB). The log recorded `STAGE_RELEASED`
then `PREVIEW_CANCELLED`, with no failure and no partial result in the cache.

The revised preview service reported progress with the installed Restormer
defocus, CSRNet and Alibaba blemish models on PyTorch CPU and NAFNet REDS on
ONNX Runtime DirectML for a 530 × 88 generated chart. Each changed blend
reused its model output. In offscreen Qt, the installed motion model ran on a
712 × 120 chart. Cancellation during a tile released the model in both stage
and whole-pipeline previews. Retrying the stage completed all three tiles.
Visual inspection covered the folded card, stage input and pending result,
progress dialog and completed comparison in a narrow window.

37 focused tests passed. They covered tile progress across all three preview
scopes, cancellation and retry, late completion, skipped repair tiles, blend
equivalence and cache limits, desktop controls, runtime import boundaries,
staged checkpoint compatibility and the CSRNet workers. CUDA, minimum GPU
memory and retouching quality remain unverified by these checks.
