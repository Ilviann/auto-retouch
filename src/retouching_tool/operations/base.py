"""Lifecycle required by operation factories; schedulers use StageSession.

Factories construct lightweight objects. Allocate resources only in prepare and
allow release after partial preparation; process must not mutate its input state.
"""

from typing import Protocol, TYPE_CHECKING

if TYPE_CHECKING:
    from ..pipeline.executor import StageRuntime
    from ..pipeline.image_state import ImageState


class Operation(Protocol):
    runtime: StageRuntime

    def prepare(self, runtime: StageRuntime) -> None: ...

    def process(self, state: ImageState) -> ImageState: ...

    def release(self) -> None: ...


class TileCounter:
    """Report one stage's work across all of its grids, including skipped tiles."""

    def __init__(self, total, report):
        self.total = total
        self.report = report
        self.completed = 0
        if report and total:
            report(0, total)

    def advance(self):
        self.completed += 1
        if self.report:
            self.report(self.completed, self.total)
