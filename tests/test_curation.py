"""Photo choices are independent of editor saves and disposable jobs."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from retouching_tool.application.batch import IndexedImage, SourceIndex
from retouching_tool.application.curation import Choice, PhotoSelection, Review, comparison_label, review_report
from retouching_tool.application.state import WorkspaceState
from retouching_tool.errors import RetouchingError
from retouching_tool.storage.batch_paths import FileStamp


class CurationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = WorkspaceState(self.root / "state.json")
        self.sources = (self.root / "first", self.root / "second")
        self.images = tuple(IndexedImage(str(i), folder / f"{i}.jpg", Path(f"{i}.jpg"),
                                         FileStamp((5, 10 + i), 128, 30), None)
                            for i, folder in enumerate(self.sources))
        self.index = SourceIndex("one", False, (), self.images)
        self.selection = PhotoSelection(self.sources, self.index)

    def test_scopes_and_replaced_or_unidentified_photos(self):
        choice = Choice(False, True, Review(("Missed skin",), "Wrist", "Draft 1"))
        saved = self.selection.capture((Choice(), choice), 1, 21)
        self.state.update(curation={self.selection.scope: saved})
        reordered = replace(self.index, images=self.images[::-1])
        restored = self.state.photo_choices(PhotoSelection(self.sources[::-1], reordered))
        self.assertEqual(restored.choices, (choice, Choice()))
        self.assertEqual((restored.current, restored.scroll), (0, 21))
        other = self.state.photo_choices(PhotoSelection(self.sources, replace(self.index, recursive=True)))
        self.assertEqual(other.choices, (Choice(), Choice()))
        for stamp in (FileStamp((5, 12), 128, 30), FileStamp((5, 11), 128, 31), None):
            new = replace(self.index, images=(replace(self.images[1], stamp=stamp),))
            result = self.state.photo_choices(PhotoSelection(self.sources, new))
            self.assertEqual(result.choices, (Choice(),))
            self.assertIn("1 removed · 1 changed", result.summary)

    def test_recent_scopes_keep_unchanged_reopened_set_without_mutating_caller(self):
        for i in ("1", "2", "3", "4", "5", "1", "6"):
            update = {i: {"rows": {}, "scroll": 0, "current": None}}
            self.state.update(curation=update)
            self.assertEqual(list(update), [i])
        self.state.update(appearance="dark")
        self.assertEqual(list(self.state.read()["curation"]), ["6", "1", "5", "4", "3"])

    def test_invalid_photo_choices_report_cause_instead_of_guessing(self):
        saved = self.selection.capture((Choice(), Choice()), 0, 30)
        row = next(iter(saved["rows"].values()))
        for i, bad in ((1, "false"), (2, 1), (3, ["unknown"]), (4, "x" * 401), (5, [])):
            with self.subTest(field=i):
                old, row[i] = row[i], bad
                with self.assertRaises(RetouchingError) as error:
                    self.selection.restore(saved)
                self.assertEqual(error.exception.code, "PHOTO_CHOICES_INVALID")
                self.assertIsNotNone(error.exception.__cause__)
                row[i] = old

    def test_review_reports_only_pinned_or_annotated_photos_and_identifies_settings(self):
        name = comparison_label("Stage", {"strength": .5})
        self.assertNotEqual(name, comparison_label("Stage", {"strength": .6}))
        choices = (Choice(False, review=Review(("Missed skin",), "Wrist", name)), Choice())
        report = review_report(self.index, choices)
        for text in ("Missed skin", "Wrist", name, "Excluded", str(self.images[0].path)):
            self.assertIn(text, report)
        self.assertNotIn(str(self.images[1].path), report)
        self.assertIn("Not reviewed", review_report(self.index, (Choice(), Choice(pinned=True))))
