# Auto ReTouch UX review

**Original review · 22 December 2026**

The user selected the task browser and accompanying improvements. The
observations and alternatives below describe the earlier interface. See
[current behavior](pipeline.md#finding-and-inserting-operations) and
[checks on the implementation](verification/operation-browser.md).

Keep the dark Qt workspace, native window frame, typography, blue selection
and primary action, existing controls, warning labels and Windows high contrast.
No processing, preset or pipeline format changes are proposed.

## Start with Add operation

The picker asks a photographer to recognize an algorithm before it helps them
decide which one to use. It already has good effect descriptions, availability
hints and model information. Two changes would make those details easier to use.
Let people browse by photographic task, then show the full details for the
operation they are considering.

I checked the original picker
with all 27 active choices in an empty pipeline. At its 560 × 640 default size,
two complete cards and most of a third fit. The list measured 5,185 logical
pixels in a 536-pixel viewport, about 9.7 screens. **Skin shine reduction**
was number 25. Searching for `shine` worked. `shiny`, `glare`, `spots`,
`backlit`, `sharpen`, `camera shake` and `soft focus` each returned zero
matches. Clicking any card adds it and closes the dialog.

These are local Qt offscreen observations with Segoe UI 10.5 pt. Font and
display settings affect the measurements. The recommendations below have
not been tested with photographers.

### Recommended layout

Put a short list of tasks on the left with counts. Keep **All operations A–Z**
as the initial view and sort each task alphabetically. Show a short effect
line under each name. Mark analysis-only stages and keep missing inputs,
missing models and **non-commercial** warnings visible while browsing.
Use a single detail area for the selection, with version, inputs, outputs,
model, runtime, effective target and any action needed.

| Browse by task | Choices | What belongs here |
| --- | ---: | --- |
| Skin retouching | 4 | Blemishes, local tone evening, shine and smoothing |
| Exposure & tone | 7 | Manual, automatic, adaptive and portrait exposure, both Levels stages, Shadows and Highlights |
| Color | 2 | White balance and color grading |
| Blur & focus | 7 | Both blur measurements and five deblurring options |
| Detail filters | 2 | High Pass and Low Pass |
| Masks & analysis | 5 | Skin mask, face detection, facial protection, person foreground and image statistics |

Use one primary group per operation. Keep related stages discoverable through
search and links. For example, **Detect motion blur** belongs beside the
repairs, with “Measures only” and “Use with Wiener → Auto motion.” The mask
needed for a skin edit should be reachable from that edit.

- **Search all tasks** as soon as the user types. Clearing search restores the
  previous category, selection and scroll position. Match name, short effect,
  model and curated everyday phrases. Prefer exact names, then word matches,
  then related terms. Keep ties alphabetical. Avoid matching boilerplate
  such as the pixel format. Offer a clear way back from zero results.
- **Select to inspect.** Use arrows to compare, Enter or double-click to add
  one stage, and Escape to clear a query or close. Keep keyboard focus in
  search on opening. Never add anything from an empty result.
- **Explain the difference.** “Even patchy skin color while keeping brightness”
  distinguishes local evening from smoothing. “Extract detail. Use Overlay
  to sharpen” explains why High Pass can look gray. For Alibaba stages, show
  when the current target would be the whole photo.

The compact layout changes [U09](requirements.md#confirmed-user-requirements)
by moving some per-card fields to the selected detail area. A lower-impact
alternative keeps the current full cards and one-click addition under
collapsible task headings, with a separate A–Z view. That preserves more of
the current behavior but still makes it hard to compare seven blur choices.

## Make the suggested fix work on the first attempt

I reproduced a blocked pipeline in the [editor service](../src/retouching_tool/application/pipeline_service.py)
without saving it. Add **Skin shine reduction** to an empty pipeline. Its
guidance correctly requests **Exposed Skin Mask** first. The current
**Find operation** path fills in
the search but appends the chosen stage. Both stages became ready only after
moving the mask above the edit.

1. When opened from a dependency warning, say **Insert before #1 Skin shine
   reduction** and insert there. If a compatible stage is off, unavailable or
   later in the list, take the user to it and explain the fix.
2. From the regular picker, offer **Add with mask** alongside **Add only**
   when the mask is absent. Show the proposed order first. For multiple
   missing inputs, list every addition and require an explicit choice.
   Never add optional protection automatically.
3. Keep the existing validation and missing-model behavior. A file present on
   disk still needs verification. Recovering a model leaves its stage off.
   Recheck the new order, reveal the requested stage and undo an approved
   multi-stage addition as one edit.

## Other improvements, in priority order

| Priority | Observed friction | Proposed change |
| --- | --- | --- |
| High | The batch footer says “Resolve blocked operations” without locating them. | Show **2 blocked · Go to first**. Expand and focus the card. Offer **Next issue** when several remain. Keep intentionally disabled stages out of the count. |
| High | A stage that requires a mask still offers standalone Preview, which leads to a prompt. | Keep both actions visible. Show the reason beside Preview and emphasize **Preview in pipeline** when its inputs are available. When both are blocked, show the direct fix. Never silently change scope. |
| High | The main photo preview navigates all readable photos. Moving to a hidden photo can reset the contact sheet filter. | Start with the visible, readable set. Show **Pinned · 2 of 6** or **With notes · 2 of 6** and offer **All photos** explicitly. Preserve the filter and scroll position on return. Keep inclusion independent. |
| Next | Inserting into a long pipeline requires repeated Move up actions. | Add **Insert before…** and **Insert after…** to the stage menu. Keep the arrows and add **Collapse all** to the panel. |
| Later | Repeated additions require reopening the picker. | Offer **Add and keep open**. Refresh requirements in place and preserve the current task. Consider recent operations only if repeated browsing remains common. |

The preview and footer observations come from the [workspace navigation and
readiness code](../src/retouching_tool/ui/qt/batch_panel.py). The review did
not run a photo batch.

## How to check the proposal

Ask a photographer to reduce forehead glare without typing, find a correction
for camera shake, and explain which of two blur stages changes pixels. Check
whether they can add the required mask in order without manual moves, undo
the addition, and review a filtered photo set without losing their place.
Record wrong choices, backtracking and whether they needed a stage name.

For implementation, keep task names and search terms with the operation
descriptors as display metadata. Compute readiness at the proposed insertion
point in the headless editor. Keep layout and input handling in Qt. Verify
all active versions and model choices remain reachable, including unavailable
ones. Check keyboard navigation, long names, narrow windows, 125% and 150%
scaling, high contrast and the non-commercial labels.
