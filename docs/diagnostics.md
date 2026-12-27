# Logging and diagnostics contract

Logging must make warnings, failures, and unexpected processing results useful
for product improvement and bug investigation. Bootstrap logging, batch worker
delivery, desktop log search, grouped batch summaries and local report export
are implemented.

Milestone 3a emits pipeline command failures, asset-unavailable/recovered and
context-blocked events. Stage sessions emit preparation, completion, release and
failure events plus explicit skips, measurements and clipping warnings, correlated
with job/image/stage instance, operation/version, backend and attempt. Technical
exceptions retain tracebacks and chained causes at INFO settings; unreadable model
issues include their captured technical cause. The initial Qt cards expose
readiness and command errors and retain a diagnostics-storage warning after a
command.

An invalid saved favorites or recent list emits `OPERATION_BROWSER_INVALID`
with the state path and cause. Failed favorites and insertion commands use
`PIPELINE_COMMAND_FAILED` with operation, version, model and any insertion
anchor. Existing stage asset and context events describe the validated result.

The 3b artifact store adds `ARTIFACT_COMMITTED`, `ARTIFACT_VALIDATED`,
`ARTIFACT_WRITE_FAILED`, `ARTIFACT_INVALID`, `ARTIFACT_STORE_FAILED` and explicit
retirement/collection outcomes. Write/read failures preserve technical causes and
tracebacks; image-stage writes carry the existing runtime correlation. Storage
creation/collection use job/store IDs. No pixel or metadata blob bytes enter these
records. See [artifact failure evidence](verification/lossless-artifacts.md).

JPEG events include job, image, attempt and preview request IDs where supplied.
Preview stage events carry the preview request ID for correlation with picture
failures. Thumbnail failures identify the indexed photo
and appear on its tile. Display and processing errors preserve their technical
causes in the local logs.

`PREVIEW_TILE_PROGRESS` records the device, completed and total tile counts and
elapsed milliseconds for a tiled model. INFO records the start, first tile,
first completed tile after each 30-second logging interval and final tile.
The desktop receives every count independently of log verbosity.
`PREVIEW_CANCELLED` records a requested stop at INFO with the request, image
and available stage context. A canceled preview releases stage resources and
returns no partial output. Model errors still include their technical causes.

Each successful source decode records oriented dimensions and color handling under
`INPUT_JPEG_DECODED`, `INPUT_AVIF_DECODED`, `INPUT_JXL_DECODED`, `INPUT_PNG_DECODED`,
`INPUT_TIFF_DECODED`, `INPUT_BMP_DECODED` or `INPUT_DNG_DECODED`. DNG inputs report decoder availability, unsupported camera data or development failures through `DNG_CODEC_UNAVAILABLE`, `INPUT_DNG_UNSUPPORTED` or `INPUT_DNG_DECODE_FAILED`. A scan with duplicate filename stems
records `SOURCE_NAME_CONFLICT` with the index ID and conflicting source paths.
`INPUT_EXIF_THUMBNAIL_INVALID` and `INPUT_SRGB_ASSUMED` expose recoverable input
issues. Input metadata/decode errors, unsupported export metadata, write errors,
collisions and `OUTPUT_VALIDATION_FAILED` carry causes or tracebacks.
`OUTPUT_JPEG_VERIFIED` records the pipeline hash and compression options after
publication. JPEG XL, PNG, TIFF and BMP use `OUTPUT_JXL_VERIFIED`,
`OUTPUT_PNG_VERIFIED`, `OUTPUT_TIFF_VERIFIED` and `OUTPUT_BMP_VERIFIED`.
These events record encoder options and the metadata policy. Failed cleanup has its own event. See
[JPEG verification](verification/jpeg-boundary.md).

`SCALING_SESSION_READY` records each new scaling graph's method, input and
output dimensions, precision, scaling provider and registered providers. The
model backend can differ from the scaling provider. Graph construction or
execution errors raise `SCALING_FAILED`. The stage logs the chained device
error under `STAGE_PROCESS_FAILED` with the image and job or preview context.

Batch preparation records header and scan failures with the index ID, source path
and image ID where applicable. It reports invalid or changed paths, conflicts and
write-probe failures with tracebacks, and includes the job ID when supplied.
`BATCH_SPACE_AVAILABLE` and `BATCH_SPACE_INSUFFICIENT` report paths and byte totals
per volume. See [batch preflight evidence](verification/batch-preflight.md).

Sequential jobs emit creation, skipped-stage, image result, bounded replay and
verified export recovery events. The SQLite journal holds durable per-image
attempts, warning counts and failures. Run summaries report status counts, and
stage/JPEG events retain their existing image and attempt correlation. A failed
journal write interrupts the run so uncommitted work can be recovered. See
[sequential job evidence](verification/sequential-jobs.md).

Staged jobs add per-image stage cursors and correlated artifact events.
`JOB_IMAGE_REPLAYED` marks an interrupted unit retry. `JOB_ARTIFACT_REPLAY`
marks a rewind to the frozen source when a checkpoint is unreadable.
`JOB_UNIT_INTERRUPTED` links a storage or journal error to the affected image
and stage. The status snapshot continues to show the last committed cursor.
See [staged job evidence](verification/staged-jobs.md).

The batch worker sends bounded JSON records with the application session ID,
worker run ID, originating process ID, and job/image/stage context. The parent
drains events in the background and writes them through the session's existing
log writer. The worker queue reserves space for warnings and errors. Overflow
reports dropped counts and sends warnings/errors to stderr as a fallback.
Current activity events can reach the open batch even at Warning, Error or
Critical verbosity. The session writer still applies the configured threshold
before persisting events.
The parent captures the last 8 KiB of stderr and indicates truncation.
`WORKER_EXITED` reports an unexpected exit code and the last observed image
and stage where available. `WorkerOutcome` exposes incomplete diagnostic delivery
alongside execution errors. See [worker evidence](verification/worker-transport.md).

The desktop Job tab shows committed per-image outcomes, warning counts, stage
progress and worker errors. It surfaces incomplete worker diagnostic delivery
and keeps session log-storage failures visible across tabs. Saved-job discovery
reports unreadable journal entries with `JOB_DISCOVERY_SKIPPED`, the job ID, and
the technical cause. An unexpected desktop command exception is recorded as
`DESKTOP_BATCH_COMMAND_FAILED`.
See [desktop batch evidence](verification/desktop-batch.md).

**Diagnostics…** searches retained structured events on a background thread.
**Job diagnostics…** starts the same view with the selected job and minimum
severity Warning. Users can filter by minimum severity and exact job, photo, and
stage IDs. Free-text search is case-insensitive across messages, codes, technical
details, and context. The view shows the latest 200 matching events in local time
and displays copyable context and tracebacks for the selected event. Photo and
operation actions reveal matching IDs in the indexed grid, the current job's
result table, or the current pipeline. The view also opens the effective log
folder.

Search includes active and rotated JSONL in the effective and bootstrap log
folders, folders used earlier in the current session, and recent in-memory events.
Settings changes from previous launches can leave logs in folders outside that
search. Results reflect the available files at search time. Refresh to pick up
new records. Missing or invalid records and storage failures have visible status.
`DIAGNOSTIC_LOG_READ_FAILED` and `DIAGNOSTIC_RECORD_INVALID` record the affected
path, relevant filters, count, and first technical cause. See
[desktop diagnostics verification](verification/desktop-diagnostics.md).

Milestone 1a writes schema-version-1 UTF-8 JSONL and console messages through
`diagnostics/service.py`, with UTC millisecond times, session/process identity,
codes, structured context, and exception chains at INFO settings. Setup child
processes have distinct log files and `parent_session_id` correlation. Output from
their package manager/provider checks is captured by setup, with bounded tails
and credential redaction. Individual records are limited to 64 KiB; truncation is
marked, and memory fallback retains the latest 100 events.

Bootstrap/config-error fallback is `<app-root>/logs`. If this directory fails,
use the console and memory with an explicit `LOG_WRITE_FAILED`; no successful
persistence is claimed. A failed configured log path is also shown in startup
notices. Retention acts only on owned UUID-named JSONL files; retention failures
are distinct from write failures. The writer flushes each event and tracks the
bytes left in the measured directory allowance. It checks the folder on open,
after a settings change and whenever the allowance is exceeded. During steady
traffic it also checks once per second for expired files or changes by other
sessions. Bootstrap logging is synchronous. Worker log
delivery and persistence run in background threads.

Before Python or the installed package can run, CMD scripts record fixed codes in
`logs/bootstrap-errors.log` and print remediation. This minimal fallback uses
local shell timestamps and rotates at 64 KiB with one backup; configurable age
retention applies to JSONL, not this early shell fallback. Failed fallback writes
are reported in the console. The batch worker enables Python fault diagnostics
and captures stderr where the failing process can still produce it.

## Outputs and presentation

- Write UTF-8 structured JSON Lines logs with a versioned event schema. Show
  readable messages in the console and an in-app diagnostics panel from the same
  events. Persist logs outside disposable processing artifacts.
- Provide INFO, WARNING, ERROR, CRITICAL, and DEBUG levels. Default to INFO;
  configurable DEBUG adds diagnostic detail without changing processing behavior.
- The diagnostics panel filters by severity, job, image, and stage; supports search,
  copying technical details, and opening the log folder. Image/stage warnings link
  to the affected item instead of repeatedly interrupting a 500-photo batch.
- Show a concise explanation of what happened, whether processing continued or
  an output was produced, and a concrete suggested action where known. Keep the
  full technical cause and traceback available behind the message.
- End each batch with counts of successes, images with warnings, failures,
  canceled/unprocessed inputs, retries, and grouped warning/error reasons. Expose
  affected files and distinguish completion with warnings or partial failure from
  clean success. Show the summary until the current progress dialog closes.

## Event context

Each event includes a UTC timestamp with milliseconds, severity, stable event
code, human-readable message, module/component, session ID, and process identity.
Show times in the user's local timezone in the UI. Use a monotonic clock for
elapsed durations rather than subtracting wall-clock timestamps.

Attach applicable job, image, stage-instance, operation/version, attempt, and
preview-request IDs. Preserve correlation through worker processes, retries,
resumes, setup, and launch; fields that do not apply are omitted. A repeated
operation in one pipeline must remain distinguishable from other instances.

Record at the appropriate scope:

- Application/build version, Python version and executable, Windows version,
  dependency-lock identity, important package versions, installed backend,
  actual provider/device and driver/runtime versions when obtainable.
- The job's effective pipeline snapshot/hash, stage parameters, model asset
  identifiers/checksums, precision, source identity, image dimensions and color
  handling, scheduling mode, and artifact/output locations.
- Stage prepare/process/release, cache hit/miss/invalidation, model load/unload,
  timings, retry decisions, cancellation, resume, and export validation outcomes.
- Peak or sampled memory and available disk space where supported, especially
  around failures. Mark unavailable measurements explicitly; never invent values
  or force GPU synchronization on every stage solely for routine logging.
- Exception type, cause chain, traceback, underlying runtime/OS error, and operation
  context for failures. Do not require DEBUG mode to obtain an error traceback.

Avoid duplicating the full environment and pipeline snapshot on every event; use
references that remain resolvable in an exported report. Store normal image-stage
boundaries/timings at INFO and high-volume internals at DEBUG, with bounded payloads.

## Warnings and failures

Use stable searchable codes, for example `MODEL_OUT_OF_MEMORY`,
`CHECKPOINT_MISSING`, `INPUT_DECODE_FAILED`, `OUTPUT_WRITE_FAILED`,
`ARTIFACT_INVALID`, and `WORKER_EXITED`. These are illustrative codes until the
operation/error catalog is implemented.

Each code has a defined scope and disposition: informational warning, declared
no-op, bounded retry, failed image, failed stage pass, or aborted job. A stage
returning unchanged content due to absent detected regions must explicitly declare
that behavior and raise a visible warning when appropriate; an actual exception
must not be converted into silent pass-through success. Visual-quality flags are
identified as heuristics rather than guarantees of acceptable retouching.

Missing checkpoints disable the affected editor stage and set its card error
state; emit a correlated event naming every missing asset and expected location.
Distinguish this preflight unavailability from a failed operation inside an active
job. Log recovery/rechecks, subsequent user enable/skip actions, and dependency
blocking. Job summaries list unavailable/skipped stages so a successful reduced
pipeline is not reported as if every configured operation ran.

Log each retry's reason and outcome. Preserve the original cause when retries are
exhausted. Report the causal exception once with correlation to subsequent job/UI
events rather than repeating identical tracebacks at every call boundary.
Rate-limit repetitive runtime warnings with visible occurrence counts and first/
last occurrence times; the final summary must still account for every affected
image. Always retain the first diagnostic example and newly distinct causes.

Capture Python warnings and relevant backend messages. Monitor main-thread,
background-thread, and worker failures; collect worker exit codes and stderr even
when no normal result arrives. Use Python fault diagnostics where supported for
native failures. An abrupt kill, driver failure, or power loss cannot guarantee
a complete traceback: record the last known image/stage and classify unexpected
termination accurately instead of assuming a retouching error.

## Setup and launcher diagnostics

Start bootstrap diagnostics before `.venv`, configuration, or the GUI is ready.
Preparation records the selected backend, interpreter discovery, dependency
installation/check results, package-manager output on failure, validation outcome,
and exit code. Launch records the prepared backend and startup failures. Mask
credentials that may appear in package-index URLs or subprocess output.

If configuration is unreadable, use a documented local fallback log location and
print it to the console. `prepare_env.cmd --check` may produce diagnostics while
remaining read-only with respect to the environment and backend metadata.

## Implementation and retention

Use Python's standard logging facilities behind a shared diagnostics service.
Give each module a named logger and pass structured context from the execution
layer; individual operations do not configure handlers or write their own files.

Route worker events to one writer using a dedicated logging channel so processes
do not compete to rotate the same file. Keep disk writes and UI delivery off the
inference/UI critical paths. Preserve structured exception details across the
process boundary. Avoid routing a logging transport's own diagnostics recursively
back into that transport.

Bound buffers and record sizes. Under overload, discard/rate-limit DEBUG detail
first and emit a dropped-record summary; warnings/errors must have an explicit
fallback if the normal writer cannot accept them. Flush promptly on errors and
drain on orderly shutdown with a bounded wait. A logging failure must not deadlock
the app or recursively flood another logger.

Proposed configuration: `paths.logs`, `logging.level`, `logging.max_file_mb`,
`logging.max_total_mb`, and `logging.retention_days`. Defaults are INFO, 10 MB per
file, 200 MB total retained logs, and 14 days. Apply size/age rotation to owned logs
and bootstrap files, and report retention failures. The open batch collects
warnings and errors separately in a temporary file. **Export warnings and
errors…** saves a readable local copy with the original event details. Closing
the batch releases its journal and temporary report. General diagnostic logs
continue to follow their configured retention policy.

If logs cannot be persisted because of permissions or disk exhaustion, show a
persistent diagnostics warning and use console plus a bounded in-memory fallback.
Do not claim that missing records were saved. Job/output storage failures follow
their own error policies; log failure alone must not corrupt their state.

## Local bug report export

**Export report…** saves a local ZIP for the current application session or the
job identified by the Job ID field. The text, severity, photo, and operation
filters remain specific to the Diagnostics table.

- `README.txt` lists the contents, scope, and known gaps, including unusable
  records, evidence of worker delivery gaps, and unavailable saved-job settings.
  Expired logs and logs moved by settings changes in earlier launches can be
  missing.
- `settings.json` contains backend/runtime versions, ordered pipeline settings,
  and available model references/checksums. Job reports use the frozen settings
  and committed per-photo outcomes. Session reports describe the current
  workspace at export time.
- `events.jsonl` contains matching retained and recent in-memory events,
  including captured worker stderr where available. Exports stream up to
  64 MiB of redacted event data and report how many matching events were omitted.

Paths and photo names receive consistent aliases within an archive where they
can be recognized. The report redacts Windows paths, local account names, and
recognized photo names in free text on a best-effort basis. Correlation IDs stay
intact. The export excludes photos, thumbnails, model weights, and processing
artifacts. Review the archive before sharing. The app saves it locally and
preserves the original logs and any file already at the chosen destination.

`DIAGNOSTIC_REPORT_JOB_UNAVAILABLE` records the cause and produces a partial
report when a saved journal cannot be read. Export errors include the output
path, job ID when applicable, and technical cause. See
[desktop diagnostics verification](verification/desktop-diagnostics.md).

## Desktop review and model installation

The open job monitors `JOB_SOURCE_LOADING`, `STAGE_IMAGE_STARTED` and
`JOB_EXPORT_STARTED` for current activity. The journal remains authoritative
for committed progress. For warnings and errors with photo IDs, the temporary
report indexes distinct affected photos by severity, event code and stage.
The UI index is limited to 512 groups and 65,536 associations. Each row uses
the first message for that photo and cause, capped at 512 characters. The detailed
report continues recording events when the index fills. Closing a nonterminal
batch asks before discarding progress and the report. A verified comparison
checks the input identity and the committed export receipt. File changes
produce a diagnostic and prevent display of a misleading comparison.

Model transfers record start, cancellation, verification and errors with
model reference and path. Network and filesystem failures preserve their
underlying exceptions. A failed transfer does not substitute another checkpoint.
Failures restoring or saving choices, exporting observations or creating
output folders surface in the workspace or batch report. Photographer notes
are stored separately in local state and an optional text export. They are
excluded from routine diagnostics reports.

## Acceptance evidence

Exercise corrupt JPEGs, missing/wrong checkpoints, invalid folders, simulated
memory exhaustion, failed export, worker termination, invalid configuration,
retries, and resume. Verify useful context and correct UI/job summaries at INFO,
including tracebacks for exceptions. Label simulated failures as such in tests.

Check multi-process correlation, Unicode paths/messages, repeated-warning counts,
rotation/retention, invalid log paths, disk-full/write failure, buffer overload,
shutdown flushing, and loss reporting. Test a local diagnostics export for relevant
records, consistent path redaction, and exclusion of image/model content. Add a
diagnostic event and failure-path check with each new operation or significant
failure-handling change.

## Technical references

- [Python 3.14 logging cookbook](https://docs.python.org/3.14/howto/logging-cookbook.html)
  covers module loggers, structured logging patterns, and multi-process logging.
- [Python logging handlers](https://docs.python.org/3.14/library/logging.handlers.html)
  describes stream/file, rotation, and queue-based handlers.
- [Python fault diagnostics](https://docs.python.org/3.14/library/faulthandler.html)
  documents traceback capture for supported faults and its platform limitations.
