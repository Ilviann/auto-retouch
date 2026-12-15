"""Local human annotations, kept independent of both processing and inclusion."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout

from ...application.curation import NOTE_LIMIT, REVIEW_TAGS, Review
from .controls import dialog_heading, primary


class PhotoReview(QDialog):
    def __init__(self, parent, filename, review, comparison):
        super().__init__(parent)
        self.setWindowTitle(f"Review · {filename}")
        self.resize(440, 510)
        self.comparison = comparison
        layout = QVBoxLayout(self)
        layout.addLayout(dialog_heading("note", "Review photo"))
        layout.addWidget(QLabel("Check each person at Fit and 100%. Inspect hands, legs, hairlines, cosmetics, "
            "glasses and overlapping subjects. Compare nearby shots under the same lighting.", wordWrap=True, objectName="hint"))
        self.tags = []
        for tag in REVIEW_TAGS:
            check = QCheckBox(tag, checked=tag in review.tags)
            layout.addWidget(check)
            self.tags.append(check)
        self.tags[0].clicked.connect(self._positive)
        for tag in self.tags[1:]:
            tag.clicked.connect(self._problem)
        self.note = QPlainTextEdit(plainText=review.note, placeholderText="Notes for this photo…")
        self.note.setAccessibleName("Photographer notes")
        layout.addWidget(self.note)
        self.count = QLabel()
        layout.addWidget(self.count)
        context = f"Viewing {comparison}"
        if review.comparison and review.comparison != comparison:
            context += f"\nSaved observation · {review.comparison}\nSaving replaces this observation."
        label = QLabel(context, wordWrap=True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(label)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        primary(self.buttons.button(QDialogButtonBox.StandardButton.Save), "save")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.buttons.addButton("Clear", QDialogButtonBox.ButtonRole.ResetRole).clicked.connect(self._clear)
        layout.addWidget(self.buttons)
        self.note.textChanged.connect(self._update_count)
        self._update_count()

    def _positive(self, checked):
        if checked:
            for tag in self.tags[1:]:
                tag.setChecked(False)

    def _problem(self, checked):
        if checked:
            self.tags[0].setChecked(False)

    def _clear(self):
        for tag in self.tags:
            tag.setChecked(False)
        self.note.clear()

    def _update_count(self):
        length = len(self.note.toPlainText())
        self.count.setText(f"{length} / {NOTE_LIMIT}")
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(length <= NOTE_LIMIT)

    def value(self):
        return Review(tuple(tag.text() for tag in self.tags if tag.isChecked()), self.note.toPlainText().strip(),
                      self.comparison)
