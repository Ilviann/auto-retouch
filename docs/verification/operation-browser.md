# Operation browser and workspace navigation

22 December 2026 · [U09, U17, U36–U38, U85–U86, U89, U92 and U96](../requirements.md)

## What changed for a photographer

From **Add operation**, choose **Skin retouching** and inspect **Skin shine
reduction**. With an empty pipeline, **Add with mask** places **Exposed Skin
Mask** first. The optional facial protection stage stays out of the group.
Undo removes the pair. With an existing disabled or misplaced mask, the
dialog offers to locate it. The [editor guide](../pipeline.md#finding-and-inserting-operations)
describes the other actions and keyboard controls.

### Layout observations

Local Qt offscreen measurements used Segoe UI 10.5 pt at 96 logical DPI,
27 active choices, an empty pipeline and the local catalog. The two rows
below use the respective default dialog sizes. Text wrapping, missing files
and display settings can change the measurements.

| Picker | Dialog | Scrollable list height | Viewport height | Complete choices initially visible |
| --- | ---: | ---: | ---: | ---: |
| [Previous](../ux-review.md) | 560 × 640 | 5,185 | 536 | 2 |
| Task browser | 780 × 710 | 1,788 | 361 | 5 |

The four skin operations fit together, including the third row for shine.
All six tasks contained the expected choices. With a missing-model fixture,
selecting all 27 rows at 360 × 500, 535 × 480, 630 × 550 and 780 × 710
showed no horizontal scrolling or clipped labels in either the studio style
or the simulated high-contrast fallback. The details scroll vertically when
needed. Arrow navigation kept each selected row visible.

| Search | Matches | First result |
| --- | ---: | --- |
| glare, shiny (each) | 1 | Skin shine reduction |
| spots | 2 | Blemish cleanup (Alibaba) |
| dark face | 2 | Automatic Portrait Exposure |
| backlit | 3 | Adaptive exposure correction (IAT) |
| sharpen | 1 | High Pass |
| soft focus | 4 | Deblur (Wiener) |
| camera shake | 4 | Deblur motion (Restormer), marked non-commercial |
| CSRNet | 1 | Auto color grade |

## Focused checks

Windows, project-local Python 3.14.7, PySide6 Essentials 6.12.0, Qt offscreen.
The prepared ONNX Runtime DirectML and PyTorch CPU choices were unchanged.
Tests used generated photos and temporary model fixtures for availability.
All 56 focused checks passed. The table gives the `unittest discover -s tests`
selection for each file. Pass each listed substring as a separate `-k` option.

| Test file (`-p`) | Selection | Passed |
| --- | --- | ---: |
| `test_operation_browser.py` | All tests in this file | 10 |
| `test_pipeline.py` | `json_roundtrip`, `add_registered`, `invalid_import`, `history`, `guidance`, `asset_disable`, `static_context`, `nonempty_startup`, `headless_registry` | 10 |
| `test_foundation.py` | `boundary`, `legacy_state`, `invalid_restore`, `explicit_settings` | 5 |
| `test_qt_integration.py` | `picker`, `browser_`, `pipeline_editor`, `auto_motion_card`, `auto_defocus_cards`, `feature_protection_card`, `model_card_disable`, `iat_card_identifies`, `alibaba_inputs_and_model` | 15 |
| `test_desktop_batch.py` | `compact_workspace`, `portrait_exposure_dependencies`, `rescan_keeps`, `standalone_preview`, `pinned_sample`, `choices_pins_notes`, `modal_stage_comparison`, `diagnostics_search_copy`, `filtered_preview`, `blocker_navigation`, `dark_theme_applies`, `high_contrast_releases`, `thumbnail_workspace_previews`, `neutral_picker_saves`, `bulk_photo_checks` | 16 |

- [Browser service](../../tests/test_operation_browser.py) covers search,
  active choices, model identity, local history, invalid preferences, failed
  writes and tracebacks. Plans check conditional defaults, missing and optional
  inputs, later and disabled producers, cycles, ambiguous producers, context
  versions and geometry. Successful groups save and undo once. Missing assets
  force a stage off and recovery requires explicit enablement.
- [Pipeline checks](../../tests/test_pipeline.py) and [foundation checks](../../tests/test_foundation.py)
  cover validation, JSON, history, startup, state migration and the static and
  fresh-interpreter Qt import boundaries.
- [Qt integration](../../tests/test_qt_integration.py) covers selection, keyboard
  and mouse actions, search restoration, model and version choices, rights
  badges, favorites, insertion anchors, explicit grouped and single additions,
  refresh after repeated additions, stage reveal, collapse and jump. A combined
  run exposed a hidden window left by the existing model-menu test. After adding
  explicit GUI-thread disposal, the 15 selected Qt checks passed in eight
  consecutive runs.
- [Desktop checks](../../tests/test_desktop_batch.py) cover dark controls,
  high-contrast preference handling, navigation between blocked cards and
  fixing a missing producer from a preview. A 33-photo fixture exercised a
  17-photo pinned review, changes to pins and inclusion, switching to all
  photos, editing a hidden photo's stage, return to the same photo and filter,
  and restoration of the contact sheet scroll. A second fixture exercised an
  emptied filter and a failed scope change with a successful retry.

Nine picker and editor checks and four desktop checks also passed at each of
125% and 150% Qt scaling. Native assistive technology, physical multi-monitor
scaling and photographer usability remain unverified. These checks do not
assess model quality, portrait output or GPU performance.
