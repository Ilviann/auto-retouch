"""Temporary text report for the batch currently open in the desktop."""

from dataclasses import dataclass
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from ..errors import RetouchingError

ACTIVITY_CODES = frozenset(("STAGE_IMAGE_STARTED", "JOB_EXPORT_STARTED", "JOB_SOURCE_LOADING"))


@dataclass(frozen=True)
class IssueGroup:
    severity: str
    code: str
    stage_id: str | None
    example: str
    image_ids: frozenset[str]


class JobIssues:
    def __init__(self, job_id, stream):
        self.job_id, self.stream = job_id, stream
        self.lock = Lock()
        self.count = 0
        self.failure = None
        self._groups = {}
        self._links = 0
        self.truncated = False
        self.activity = None

    def groups(self, image_id=None):
        """Return one message per cause, specific to the requested photo when inspecting a row."""
        with self.lock:
            if image_id is not None:
                return tuple(IssueGroup(*key, messages[image_id], frozenset((image_id,)))
                             for key, messages in self._groups.items() if image_id in messages)
            return tuple(IssueGroup(*key, next(iter(messages.values())), frozenset(messages))
                         for key, messages in self._groups.items())

    def _index(self, event):
        image_id = event.get("image_id")
        if not isinstance(image_id, str):
            return
        stage_id = event.get("stage_instance_id")
        key = event["severity"], event["code"], stage_id if isinstance(stage_id, str) else None
        if image_id in self._groups.get(key, ()):
            return
        if self._links >= 65_536 or key not in self._groups and len(self._groups) >= 512:
            self.truncated = True
            return
        message = event["message"]
        self._groups.setdefault(key, {})[image_id] = message if len(message) <= 512 else message[:511] + "…"
        self._links += 1

    def record(self, event):
        if event.get("job_id") != self.job_id:
            return
        if event["code"] in ACTIVITY_CODES:
            self.activity = event["code"], event.get("image_id"), event.get("stage_instance_id")
        if event["severity"] not in ("WARNING", "ERROR", "CRITICAL"):
            return
        heading = f"{event['timestamp']}  {event['severity']}  {event['code']}\n{event['message']}\n"
        omit = {"schema_version", "job_id", "timestamp", "severity", "code", "message", "session_id", "process_id"}
        details = [f"{key}: {value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}"
                   for key, value in event.items() if key not in omit]
        with self.lock:
            self._index(event)
            try:
                self.stream.seek(0, 2)
                self.stream.write((heading + "\n".join(details) + "\n\n").encode("utf-8", "backslashreplace"))
                self.stream.flush()
                self.count += 1
            except OSError as exc:
                self.failure = f"JOB_ISSUE_WRITE_FAILED: Some events could not be saved. {exc}"
                raise

    def export(self, path, images):
        if path.suffix.lower() != ".txt":
            raise RetouchingError("JOB_REPORT_PATH", "Choose a .txt filename for the batch report.")
        with self.lock:
            end, count, failure = self.stream.seek(0, 2), self.count, self.failure
        temporary = None
        try:
            with NamedTemporaryFile(dir=path.parent, delete=False) as output:
                temporary = Path(output.name)
                output.write(f"Auto ReTouch batch {self.job_id}\nWarnings and errors recorded so far: {count}\n".encode())
                if failure:
                    output.write((failure + "\n").encode("utf-8", "backslashreplace"))
                output.write(b"\n")
                offset = 0
                while offset < end:
                    with self.lock:
                        self.stream.seek(offset)
                        chunk = self.stream.read(min(64 * 1024, end - offset))
                    if not chunk:
                        raise OSError("The current batch report ended unexpectedly.")
                    output.write(chunk)
                    offset += len(chunk)
                if count and images:
                    output.write(b"Photo IDs in this batch\n")
                    for image in images:
                        output.write(f"{image.image_id}  {image.source}\n".encode("utf-8", "backslashreplace"))
            temporary.rename(path)  # On Windows, preserve any existing destination.
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return count
