"""Photo choices for recent source selections. No job IDs, images or thumbnail data."""

from dataclasses import dataclass
from hashlib import sha256
import json
import os

from ..errors import RetouchingError


REVIEW_TAGS = ("Looks good", "Missed skin", "Spill onto clothes or hair", "Feature or texture loss",
               "Unexpected color or exposure", "Inconsistent with nearby shots", "Check group coverage")
NOTE_LIMIT = 400


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def _key(path):
    return os.path.normcase(os.path.abspath(path))


def _stamp(image):
    stamp = image.stamp
    if stamp is not None:
        return _digest((stamp.identity, stamp.size, stamp.modified_ns))
    return None


@dataclass(frozen=True)
class Review:
    tags: tuple[str, ...] = ()
    note: str = ""
    comparison: str = ""

    def __post_init__(self):
        if (not isinstance(self.tags, tuple) or len(self.tags) > len(REVIEW_TAGS)
                or any(tag not in REVIEW_TAGS for tag in self.tags)
                or not isinstance(self.note, str) or len(self.note) > NOTE_LIMIT
                or not isinstance(self.comparison, str) or len(self.comparison) > 512):
            raise ValueError("Invalid photo review")

    def __bool__(self):
        return bool(self.tags or self.note)


@dataclass(frozen=True)
class Choice:
    included: bool = True
    pinned: bool = False
    review: Review = Review()


@dataclass(frozen=True)
class RestoredChoices:
    choices: tuple[Choice, ...]
    current: int = 0
    scroll: int = 0
    summary: str = ""


class PhotoSelection:
    """Match the source set first, then path and identity, independent of scan order."""

    def __init__(self, sources, index):
        self.scope = _digest((sorted({_key(source) for source in sources}), index.recursive))
        self.files = tuple((_digest(_key(image.path)), _stamp(image)) for image in index.images)

    def capture(self, choices, current, scroll):
        rows = {}
        for (path, stamp), choice in zip(self.files, choices, strict=True):
            review = choice.review
            rows[path] = [stamp, choice.included, choice.pinned, list(review.tags), review.note, review.comparison]
        return {"rows": rows, "current": self.files[current][0] if 0 <= current < len(self.files) else None,
                "scroll": scroll}

    def restore(self, data=None):
        if data is None:
            return RestoredChoices((Choice(),) * len(self.files))
        try:
            rows, viewed, scroll = data["rows"], data["current"], data["scroll"]
            if (not isinstance(rows, dict) or type(scroll) is not int or not 0 <= scroll <= 2**31 - 1
                    or (viewed is not None and not isinstance(viewed, str))):
                raise ValueError("Invalid saved selection")
            choices = []
            added = changed = current = 0
            for row, (path, stamp) in enumerate(self.files):
                old = rows.get(path)
                if old is None:
                    added += 1
                    choices.append(Choice())
                    continue
                previous, included, pinned, tags, note, comparison = old
                if stamp is None or stamp != previous:
                    changed += 1
                    choices.append(Choice())
                    continue
                if type(included) is not bool or type(pinned) is not bool or not isinstance(tags, list):
                    raise ValueError("Invalid photo choice")
                choices.append(Choice(included, pinned, Review(tuple(tags), note, comparison)))
                if path == viewed:
                    current = row
            removed = len(rows.keys() - {path for path, _ in self.files})
            summary = f"{added} added · {removed} removed · {changed} changed"
            if added or changed:
                summary += " · New and changed photos are included."
            return RestoredChoices(tuple(choices), current, scroll, summary)
        except (ValueError, KeyError, TypeError) as exc:
            raise RetouchingError("PHOTO_CHOICES_INVALID", "Could not read the previous photo choices. "
                                  "Review the selection before starting.") from exc


def comparison_label(title, settings):
    """Distinguish observations made on different drafts without persisting a second pipeline."""
    return f"{title[:400]} · {_digest(settings)[:12]}"


def review_report(index, choices):
    lines = ["Auto ReTouch | Photographer review", "",
             "These are manual observations. A comparison fingerprint identifies the settings viewed.",
             "Compare at Fit and 100%. Check hands, legs, hairlines, eyes, makeup, glasses and touching subjects.",
             "Check each person and consecutive shots under the same lighting.", ""]
    for image, choice in zip(index.images, choices, strict=True):
        if not (choice.pinned or choice.review):
            continue
        review = choice.review
        lines.extend([str(image.path), " · ".join(filter(None, ("Pinned" if choice.pinned else "",
                      "Included" if choice.included else "Excluded", review.comparison))),
                      ", ".join(review.tags) or ("Note" if review.note else "Not reviewed"), review.note, ""])
    return "\n".join(lines)
