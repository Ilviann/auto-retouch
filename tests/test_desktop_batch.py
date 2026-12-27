"""Drive the desktop batch commands against generated JPEGs and real workers."""

from dataclasses import replace
from io import StringIO
import json
import os
from pathlib import Path
from random import Random
import tempfile
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, JpegImagePlugin
from PySide6.QtCore import QEvent, QLocale, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QDesktopServices, QFont, QFontDatabase, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QComboBox, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QLabel,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSlider, QToolButton)

from retouching_tool.application.service import ApplicationService
from retouching_tool.application.batch import BASE_SCRATCH_BYTES
from retouching_tool.cli import LaunchOptions
from retouching_tool.config import load_config
from retouching_tool.diagnostics.service import Diagnostics
from retouching_tool.jobs.journal import saved_job_files
from retouching_tool.errors import RetouchingError
from retouching_tool.operations.reference import EXPOSURE, Exposure
from retouching_tool.pipeline.definition import Parameter
from retouching_tool.ui.qt.diagnostics_dialog import DiagnosticsDialog
from retouching_tool.ui.qt.main_window import MainWindow
from retouching_tool.ui.qt.settings_dialog import SettingsDialog

from test_settings import add_fixture_stages
from test_worker import CHECKPOINT_WORKER


ROOT = Path(__file__).resolve().parents[1]


class DesktopBatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        if not QFontDatabase.families():
            font = Path(os.environ["WINDIR"]) / "Fonts" / "segoeui.ttf"
            if QFontDatabase.addApplicationFont(str(font)) < 0:
                raise RuntimeError(f"Cannot load test font: {font}")
            cls.qt.setFont(QFont("Segoe UI", 10))

    def setUp(self):
        work = ROOT / ".test-work"
        work.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=work, prefix="desktop batch ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve(strict=True)
        self.log = Diagnostics(self.root / "logs", console=StringIO())
        self.addCleanup(self.log.close)
        self.source = self.root / "вход"
        self.nested = self.source / "nested"
        self.nested.mkdir(parents=True)
        self.destination = self.root / "выход"
        self.destination.mkdir()
        self.originals = {}
        for path in (self.source / "a.jpg", self.nested / "фото.jpg"):
            with Image.new("RGB", (40, 30), (96, 72, 48)) as image:
                exif = Image.Exif()
                exif[271] = "Desktop Test Camera"
                image.save(path, exif=exif)
            self.originals[path] = path.read_bytes()

    def open_window(self, sources=(), *, pipeline=None):
        application = ApplicationService(self.root, load_config(self.root), self.log)
        snapshot = application.startup(LaunchOptions(sources, pipeline, None), "directml")
        window = MainWindow(snapshot, application.pipeline_service, application=application)
        window.show()
        self.addCleanup(self.dispose_window, window)
        return window, window.batch_panel

    def close_window(self, window):
        if window.isVisible():
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as confirm:
                window.close()
                self.until(lambda: not window.isVisible(), "window did not close")
            confirm.assert_called_once()

    def dispose_window(self, window):
        panel = window.batch_panel
        if panel._stage_preview is not None:
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
                panel._stage_preview.close()
                self.until(lambda: panel._stage_preview is None, "stage preview did not close")
        self.close_window(window)
        window.deleteLater()
        self.qt.sendPostedEvents(window, QEvent.Type.DeferredDelete)

    def until(self, predicate, message):
        deadline = monotonic() + 15
        while not predicate():
            self.qt.processEvents()
            self.assertLess(monotonic(), deadline, message)
            sleep(0.01)

    def wait_for_scan(self, panel, expected):
        self.until(lambda: panel.images.count() == expected and panel.scan.isEnabled(),
                   "automatic source scan did not finish")

    def double_click_thumbnail(self, panel):
        grid = panel.images
        position = grid.visualItemRect(grid.currentItem()).center()
        QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=position)
        QTest.mouseDClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=position)

    def check_comparison_views(self, window, focus_widget):
        view = window.comparison
        self.assertEqual([view.mode.itemText(i) for i in range(view.mode.count())], ["Side-by-side", "Overlay"])
        self.assertEqual(view.mode.currentText(), "Side-by-side")
        self.assertTrue(view.before.isVisible() and view.after.isVisible())
        split_width = view.before.width()
        focus_widget.setFocus()
        QTest.keyClick(focus_widget, Qt.Key.Key_Space)
        QTest.keyPress(focus_widget, Qt.Key.Key_Shift)
        self.assertTrue(view.before.isVisible() and view.after.isVisible())
        QTest.keyRelease(focus_widget, Qt.Key.Key_Shift)
        view.mode.setCurrentText("Overlay")
        QTest.keyClick(focus_widget, Qt.Key.Key_Space)
        self.assertFalse(view.before.isVisible())
        self.assertTrue(view.after.isVisible())
        QTest.keyPress(focus_widget, Qt.Key.Key_Shift)
        self.qt.processEvents()
        self.assertTrue(view.before.isVisible())
        self.assertFalse(view.after.isVisible())
        self.assertGreater(view.before.width(), split_width)
        QTest.keyRelease(focus_widget, Qt.Key.Key_Shift)
        self.qt.processEvents()
        self.assertFalse(view.before.isVisible())
        self.assertTrue(view.after.isVisible())
        self.assertGreater(view.after.width(), split_width)
        QTest.keyPress(focus_widget, Qt.Key.Key_Shift)
        self.qt.sendEvent(window, QEvent(QEvent.Type.WindowDeactivate))
        self.assertFalse(view.before.isVisible())
        self.assertTrue(view.after.isVisible())
        QTest.keyRelease(focus_widget, Qt.Key.Key_Shift)
        view.mode.setCurrentIndex(0)
        self.assertTrue(view.before.isVisible() and view.after.isVisible())

    def wait_for_space(self, panel, *, ready=True):
        self.until(lambda: panel._space_check_after is None and panel._space_check is None, "disk check did not return")
        self.assertEqual(panel.start.isEnabled(), ready, panel.space.text())

    def choose_existing(self, label, path):
        execute = QMessageBox.exec

        def respond(dialog):
            self.assertIn(str(path), dialog.detailedText())
            self.assertEqual(dialog.defaultButton().text(), "Stop processing")
            self.assertIs(dialog.escapeButton(), dialog.defaultButton())
            button = next(button for button in dialog.buttons() if button.text() == label)
            QTimer.singleShot(0, button.click)
            return execute(dialog)

        return patch.object(QMessageBox, "exec", respond)

    def start_at_checkpoint(self, panel, action, button):
        worker = panel.application.job_worker
        command = worker._command

        def test_command(job_id, run_id):
            args = command(job_id, run_id)
            offset = args.index("-m")
            return [*args[:offset], "-c", CHECKPOINT_WORKER, *args[offset + 2:], action]

        marker = self.root / "worker-at-checkpoint"
        with patch.object(worker, "_command", test_command):
            button.click()
            self.until(lambda: marker.exists() and panel.pause.isEnabled(), "worker did not reach a checkpoint")
        marker.unlink()

    def test_dark_theme_applies_to_native_controls_and_restores_on_restart(self):
        # The previous desktop stored an appearance choice alongside unrelated settings.
        (self.root / "state.json").write_text(json.dumps({"schema_version": 1, "appearance": "Light"}))
        window, panel = self.open_window(pipeline=ROOT / "examples/pipelines/reference.json")
        theme = window.appearance
        card = window.pipeline_page.stage_cards["exposure-reference"]
        card.expand.setChecked(True)
        panel.export_toggle.setChecked(True)

        def assert_dark(widget):
            # Native Windows controls can paint a light surface despite a dark QPalette.
            # Flat glyph buttons are transparent. Include the card underneath the glyph.
            if card.isAncestorOf(widget):
                image = card.grab(QRect(widget.mapTo(card, QPoint()), widget.size())).toImage()
            else:
                image = widget.grab().toImage()
            self.assertFalse(image.isNull())
            average = image.scaled(1, 1, Qt.AspectRatioMode.IgnoreAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation).pixelColor(0, 0)
            self.assertLess(average.lightness(), 128, widget.objectName() or type(widget).__name__)

        # The offscreen plugin ignores color scheme requests. Check the Windows hint as well.
        with patch.object(theme.hints, "setColorScheme", wraps=theme.hints.setColorScheme) as override:
            theme.apply()
            override.assert_called_with(Qt.ColorScheme.Dark)
        self.qt.processEvents()
        self.assertIsNone(window.findChild(QComboBox, "appearance"))
        for widget in (panel.source_text, panel.destination, panel.filter, panel.quality,
                       card.parameters["stops"], card.parameters["blend"].entry, card.parameters["blend"].reset,
                       card.settings, card.expand, card.preview):
            assert_dark(widget)
        window.pipeline_page._choose_operation(query="glare")
        picker = self.qt.activeModalWidget()
        self.qt.processEvents()
        for widget in (picker.search, picker.rows[picker.selected.key], picker.detail_panel, picker.single):
            assert_dark(widget)
        picker.reject()
        self.close_window(window)
        window, panel = self.open_window()
        self.assertEqual(panel.application.state.read()["appearance"], "Light")
        self.assertIsNone(window.findChild(QComboBox, "appearance"))
        assert_dark(panel.destination)
        dialog = SettingsDialog(window, panel.application)
        dialog.resize(580, 440)
        dialog.show()
        self.qt.processEvents()
        for field in (*dialog.fields.values(), *dialog.limits.values(), dialog.level):
            assert_dark(field)
            self.assertGreaterEqual(field.height(), field.minimumSizeHint().height())
        self.assertTrue(dialog.buttons.visibleRegion().contains(dialog.buttons.rect().center()))
        dialog.reject()

    def test_high_contrast_releases_the_app_color_scheme(self):
        window, _ = self.open_window()
        theme = window.appearance
        with patch.object(theme.accessibility, "contrastPreference", return_value=Qt.ContrastPreference.HighContrast), \
                patch.object(theme.hints, "unsetColorScheme", wraps=theme.hints.unsetColorScheme) as follow:
            theme.apply()
            follow.assert_called_once()
            self.assertTrue(self.qt.property("contrastMode"))
            self.assertEqual(self.qt.style().name(), self.qt.property("platformStyle"))
            self.assertFalse(window.styleSheet())
            window.pipeline_page._choose_operation(query="glare")
            picker = self.qt.activeModalWidget()
            self.qt.processEvents()
            self.assertFalse(picker.styleSheet())
            self.assertTrue(picker.rows[picker.selected.key].isChecked())
            self.assertIn("Add with mask", picker.add.text())
            self.assertTrue(picker.single.isVisible())
            picker.reject()
        theme.apply()
        self.assertFalse(self.qt.property("contrastMode"))
        self.assertTrue(window.styleSheet())
        self.assertLess(window.palette().window().color().lightness(), 128)

    def test_percentage_entry_commits_fractions_and_one_undo_per_edit(self):
        window, panel = self.open_window(pipeline=ROOT / "examples/pipelines/reference.json")
        card = window.pipeline_page.stage_cards["exposure-reference"]
        card.expand.setChecked(True)
        editor = panel.application.pipeline_service
        blend = card.parameters["blend"]
        entry = blend.entry
        for locale, text, amount in (("en_US", "55.2345", .552345), ("ru_RU", "12,3", .123)):
            with self.subTest(locale=locale):
                previous = blend.value()
                entry.setLocale(QLocale(locale))
                entry.setFocus()
                entry.selectAll()
                QTest.keyClicks(entry, text)
                self.assertEqual(blend.value(), previous)
                QTest.keyClick(entry, Qt.Key.Key_Return)
                self.qt.processEvents()
                self.assertEqual(entry.text(), text + "%")
                self.assertGreaterEqual(entry.lineEdit().width(), entry.fontMetrics().horizontalAdvance(entry.text()))
                self.assertEqual(blend.slider.value(), round(amount * 100))
                stage = next(s for s in editor.status.definition.stages if s.id == "exposure-reference")
                self.assertEqual(stage.parameter("blend"), amount)
                window.pipeline_page.undo.click()
                self.until(lambda: blend.value() == previous, "one undo did not restore the previous amount")

    def test_compact_workspace_and_inspector_keep_controls_reachable(self):
        window, panel = self.open_window((self.source,), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 1)
        window.resize(790, 590)
        panel.pin.click()
        panel.filter.setCurrentIndex(panel.filter.findData("pinned"))
        self.qt.processEvents()
        for button in panel.thumbnail_size.group.buttons():
            self.assertGreaterEqual(button.width(), button.sizeHint().width())
            self.assertTrue(button.visibleRegion().contains(button.rect().center()))
        QTest.mouseClick(panel.thumbnail_size.group.button(0), Qt.MouseButton.LeftButton)
        self.assertEqual(panel.images.iconSize().width(), 80)
        card = window.pipeline_page.stage_cards["exposure-reference"]
        card.expand.setChecked(True)
        self.qt.processEvents()
        self.assertEqual(window.pipeline_page.scroll.horizontalScrollBar().maximum(), 0)
        card.preview.click()
        dialog = panel._stage_preview
        view = dialog.comparison
        self.until(lambda: view.controls.isEnabled(), "no stage preview")
        dialog.resize(736, 540)
        self.qt.processEvents()
        self.assertTrue(dialog.settings_toggle.isVisible())
        self.assertEqual(dialog.settings_scroll.horizontalScrollBar().maximum(), 0)
        initial = view.after.height()
        dialog.settings_toggle.click()
        self.until(lambda: view.after.height() > initial, "collapsing settings did not make room for the photos")
        self.assertTrue(dialog.settings_scroll.isHidden())
        QTest.mouseClick(view.mode.group.button(1), Qt.MouseButton.LeftButton)
        self.assertTrue(view.source_pane.isHidden())
        self.assertTrue(view.after.isVisible())
        overlay = view.mode.group.button(1)
        overlay.setFocus()
        QTest.keyClick(overlay, Qt.Key.Key_Left)
        self.assertEqual(view.mode.currentIndex(), view.SIDE_BY_SIDE)
        overlay.setFocus()
        QTest.keyClick(overlay, Qt.Key.Key_Return)
        self.assertEqual(view.mode.currentIndex(), view.OVERLAY)
        dialog.resize(1180, 740)
        self.qt.processEvents()
        self.assertTrue(dialog.settings_toggle.isHidden())
        self.assertTrue(dialog.settings_scroll.isVisible())
        self.assertTrue(dialog.apply.isVisible())
        QTest.mouseClick(dialog.preview_mode.group.button(2), Qt.MouseButton.LeftButton, pos=QPoint(8, 8))
        self.until(lambda: dialog._future is None, "difference preview did not finish")
        self.assertEqual(dialog.preview_mode.currentText(), "Pixel difference")
        self.assertFalse(dialog.apply.isEnabled())
        dialog.close()

    def test_settings_save_cancel_card_recovery_and_disk_recheck(self):
        window, panel = self.open_window((self.source,))
        app = panel.application
        self.wait_for_scan(panel, 1)
        panel.destination.setText(str(self.destination))
        self.wait_for_space(panel)
        plan = panel._plan
        config = app.config
        add_fixture_stages(app.pipeline_service)
        stage_id = app.pipeline_service.status.stages[0].stage.id

        def open_settings():
            window.findChild(QPushButton, "openSettings").click()
            dialog = self.qt.activeModalWidget()
            self.assertIsInstance(dialog, SettingsDialog)
            return dialog

        dialog = open_settings()
        labels = [label.text() for label in dialog.findChildren(QLabel)]
        self.assertIn(str(config.file), labels)
        self.assertIn("directml", labels)
        self.assertIn(f"In use: {config.temporary}", labels)
        dialog.fields["temporary"].setText("discard")
        dialog.fields["pipelines"].setText("discard presets")
        dialog.scaling["downscale"].setValue("nearest")
        dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel).click()
        self.assertFalse(config.file.exists())
        self.assertIs(panel._plan, plan)

        dialog = open_settings()
        self.assertEqual(dialog.fields["temporary"].text(), config.folders.temporary)
        self.assertEqual(dialog.fields["pipelines"].text(), "pipelines")
        preset_folder = self.root / "studio presets"
        preset_folder.mkdir()
        (preset_folder / "Studio.json").write_text(json.dumps(app.pipeline_service.status.definition.to_json()))
        dialog.fields["pipelines"].setText(preset_folder.name)
        self.assertEqual(dialog.scaling["downscale"].value(), "bilinear")
        down = dialog.scaling["downscale"]
        self.assertEqual(down.findData("bicubic_smoother"), -1)
        self.assertEqual(dialog.scaling["upscale"].findData("area"), -1)
        down.setValue("area")
        self.assertIn("moiré", down.hint.text())
        self.assertEqual(down.hint.text(), down.accessibleDescription())
        dialog.scaling["upscale"].setValue("nearest")
        dialog.fields["temporary"].setText("logs")
        save = dialog.buttons.button(QDialogButtonBox.StandardButton.Save)
        save.click()
        self.until(lambda: "CONFIG_INVALID" in dialog.message.text(), "invalid folders were accepted")
        self.assertFalse(config.file.exists())
        dialog.fields["temporary"].setText(str(self.source))
        dialog.fields["checkpoints"].setText("empty models")
        release = Event()
        save_settings = app.save_settings

        def delayed_save(*args):
            if not release.wait(5):
                raise TimeoutError("Settings test did not release the save")
            return save_settings(*args)

        with patch.object(app, "save_settings", delayed_save):
            save.click()
            try:
                dialog.reject()
                window.close()
                self.assertTrue(dialog.isVisible() and window.isVisible())
            finally:
                release.set()
        self.until(lambda: "SCRATCH_INSIDE_SOURCE" in panel.space.text(),
                   "edited scratch path was not rechecked")
        self.assertFalse(panel.start.isEnabled())
        self.assertEqual(load_config(self.root), app.config)
        presets = window.pipeline_page.presets
        self.assertEqual([presets.itemText(i) for i in range(presets.count())], ["Studio"])
        self.assertEqual(presets.currentIndex(), -1)
        self.assertEqual(app.config.scaling.upscale, "nearest")
        self.assertEqual(app.config.scaling.downscale, "area")
        card = window.pipeline_page.stage_cards[stage_id]
        self.assertIn("MODEL_MISSING", card.findChild(QLabel, "stageStatus").text())
        self.assertIn("empty models", window.pipeline_page.details.toPlainText())
        self.assertIn("blocked", panel.pipeline_summary.text())

        dialog = open_settings()
        dialog.fields["temporary"].setText("new scratch")
        dialog.fields["checkpoints"].setText(config.folders.checkpoints)
        dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()
        self.until(lambda: panel._plan is not None and panel._plan.scratch == self.root / "new scratch",
                   "new scratch volume was not checked")
        recovered, consumer = app.pipeline_service.status.stages
        self.assertEqual((recovered.state, consumer.state), ("skipped", "blocked"))
        self.assertFalse(recovered.stage.enabled)
        self.assertFalse(panel.start.isEnabled())
        self.assertTrue(card.toggle.isEnabled())
        card.toggle.click()
        self.until(panel.start.isEnabled, "explicit enable did not restore the batch")

    def test_processing_modal_pause_and_continue_current_job(self):
        window, panel = self.open_window(tuple(self.originals), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 2)
        panel.destination.setText(str(self.destination))
        panel.mode.setCurrentIndex(panel.mode.findData("staged"))
        self.wait_for_space(panel)
        self.start_at_checkpoint(panel, "pause", panel.start)
        self.assertIs(self.qt.activeModalWidget(), panel.monitor)
        self.assertFalse(panel.monitor.close_button.isEnabled())
        self.assertFalse(panel.resume.isEnabled())
        panel.pause.click()
        self.until(panel.resume.isEnabled, "worker did not pause")
        self.assertTrue(panel.cancel.isEnabled())
        job = panel._status
        self.log.emit("PAUSED_INSPECTION", "Inspect this checkpoint", level="WARNING", job_id=job.job_id,
                      image_id=job.images[0].image_id, stage_instance_id=job.stage_ids[0])
        for button_name, title in (("photo", "Batch photo"), ("operation", "Batch operation")):
            panel.job_diagnostics.click()
            dialog = self.qt.activeModalWidget()
            self.until(lambda: dialog.pending is None, "diagnostics search did not finish")
            row = next(i for i, event in enumerate(dialog.events) if event.code == "PAUSED_INSPECTION")
            dialog.table.selectRow(row)
            getattr(dialog, button_name).click()
            detail = self.qt.activeModalWidget()
            self.assertEqual(detail.windowTitle(), title)
            detail.findChild(QPushButton).click()
            self.assertIs(self.qt.activeModalWidget(), panel.monitor)
            self.assertTrue(panel.resume.isEnabled())
            self.assertIsNotNone(panel.application.job_service.current_issues)
        panel.resume.click()
        self.until(lambda: "2 exported" in panel.job_counts.text(), "could not resume with the frozen paths")
        self.assertFalse((self.root / "future scratch").exists())
        records = [json.loads(line) for line in self.log.path.read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(event.get("worker_run_id") and event.get("job_id") == panel._job_id for event in records))

    def test_rescan_keeps_curation_and_preview_navigation(self):
        for i in range(41):
            Image.new("RGB", (64, 64), (65, 82, 110)).save(self.source / f"study-{i:02}.jpg")
        window, panel = self.open_window((self.source,))
        window.resize(1024, 640)
        self.wait_for_scan(panel, 42)
        self.assertTrue(panel.start.visibleRegion().contains(panel.start.rect().center()))
        self.assertIn("Export only", panel.readiness.text())
        self.assertTrue(panel.choose_preset.isVisible())
        grid = panel.images
        grid.setCurrentRow(33)
        grid.currentItem().setCheckState(Qt.CheckState.Unchecked)
        grid.scrollToItem(grid.currentItem())
        self.qt.processEvents()
        scroll = grid.verticalScrollBar().value()
        self.assertGreater(scroll, 0)
        name = grid.currentItem().text()
        (self.source / "study-00.jpg").rename(self.source / "z.jpg")
        panel.scan.click()
        self.wait_for_scan(panel, 42)
        self.assertEqual(name, grid.currentItem().text())
        self.assertEqual(grid.currentItem().checkState(), Qt.CheckState.Unchecked)
        self.assertEqual(grid.verticalScrollBar().value(), scroll)
        self.assertIn("1 added · 1 removed", panel.setup_message.text())
        self.double_click_thumbnail(panel)
        self.until(lambda: panel._picture_window is not None, "source preview did not open")
        photo = panel._picture_window
        position = photo.position.text()
        photo.run_pipeline.click()
        self.until(lambda: photo.processed, "comparison did not render")
        view = photo.comparison
        view.mode.setCurrentIndex(view.OVERLAY)
        view.zoom(2)
        scale = view.scale()
        photo.next.click()
        self.until(lambda: panel._task is None, "next photo did not render")
        self.assertTrue(photo.processed)
        self.assertTrue(photo.windowTitle().endswith(grid.currentItem().text()))
        self.assertNotEqual(photo.position.text(), position)
        self.assertEqual(view.mode.currentIndex(), view.OVERLAY)
        self.assertEqual(view.scale(), scale)
        photo.previous.click()
        self.until(lambda: panel._task is None, "previous photo did not render")
        self.assertTrue(photo.windowTitle().endswith(name))
        self.assertEqual(photo.position.text(), position)
        self.assertEqual(grid.currentItem().checkState(), Qt.CheckState.Unchecked)

    def test_filtered_preview_scope_stage_return_and_inclusion_are_independent(self):
        for i in range(32):
            Image.new("RGB", (40, 30), (80, 90, 100)).save(self.source / f"photo-{i:02}.jpg")
        window, panel = self.open_window((self.source,), pipeline=ROOT / "examples/pipelines/reference.json")
        window.resize(980, 660)
        self.wait_for_scan(panel, 33)
        grid = panel.images
        for row in range(0, 33, 2):
            grid.toggle_pin(row)
        panel.filter.setCurrentIndex(panel.filter.findData("pinned"))
        grid.setCurrentRow(22)
        grid.scrollToItem(grid.currentItem())
        self.qt.processEvents()
        scroll = grid.verticalScrollBar().value()
        self.assertGreater(scroll, 0)
        self.double_click_thumbnail(panel)
        self.until(lambda: panel._picture_window, "no filtered preview")
        photo = panel._picture_window
        self.assertTrue(photo.photos.sample.isVisible())
        self.assertEqual(photo.photos.sample.currentText(), "Pinned")
        self.assertEqual(photo.position.text(), "12 of 17")
        photo.next.click()
        self.until(lambda: panel._task is None, "next filtered photo failed")
        self.assertEqual(panel._picture_id, panel._index.images[24].image_id)
        photo.photos.included.click()
        self.assertFalse(grid.choice(24).included)
        self.assertTrue(grid.choice(22).included)
        photo.photos.pin.click()
        self.assertFalse(grid.choice(24).pinned)
        self.assertEqual(photo.position.text(), "13 of 17")
        photo.operations.menu().actions()[1].trigger()
        dialog = panel._stage_preview
        self.until(lambda: dialog._future is None, "stage preview failed")
        self.assertEqual(dialog.photo_id, panel._index.images[24].image_id)
        self.assertEqual(dialog.photos.sample.currentText(), "Pinned")
        dialog.next.click()
        self.until(lambda: dialog._future is None, "stage navigation failed")
        self.assertEqual(dialog.photo_id, panel._index.images[26].image_id)
        dialog.close()
        self.until(lambda: panel._picture_window, "did not return to filtered photo")
        photo = panel._picture_window
        self.assertEqual(panel._picture_id, panel._index.images[24].image_id)
        self.assertEqual(photo.position.text(), "13 of 17")
        photo.photos.sample.setCurrentIndex(0)
        self.assertEqual(photo.position.text(), "25 of 33")
        photo.next.click()
        self.until(lambda: panel._task is None, "all photos failed")
        self.assertEqual(panel._picture_id, panel._index.images[25].image_id)
        self.assertEqual(panel.filter.currentData(), "pinned")
        photo.operations.menu().actions()[1].trigger()
        dialog = panel._stage_preview
        self.until(lambda: dialog._future is None, "hidden photo stage preview failed")
        self.assertEqual(dialog.photo_id, panel._index.images[25].image_id)
        self.assertEqual(dialog.photos.sample.currentText(), "All photos")
        dialog.close()
        self.until(lambda: panel._picture_window, "did not return to hidden photo")
        photo = panel._picture_window
        self.assertEqual(photo.position.text(), "26 of 33")
        photo.photos.sample.setCurrentIndex(1)
        self.until(lambda: panel._task is None, "did not return to first pinned photo")
        self.assertEqual(photo.position.text(), "1 of 17")
        photo.close()
        self.qt.processEvents()
        self.assertEqual(panel.filter.currentData(), "pinned")
        self.assertEqual(grid.verticalScrollBar().value(), scroll)
        self.assertEqual(grid.currentRow(), 22)
        self.assertEqual(len(grid._visible), 16)
        self.assertEqual(len(panel._selected_ids()), 32)

    def test_filtered_preview_empty_contact_sheet_and_failed_scope_change(self):
        from retouching_tool.errors import RetouchingError
        other = self.source / "b.jpg"
        Image.new("RGB", (40, 30), (82, 102, 110)).save(other)
        window, panel = self.open_window((self.source,), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 2)
        panel.images.toggle_check(0)
        panel.filter.setCurrentIndex(panel.filter.findData("excluded"))
        self.double_click_thumbnail(panel)
        self.until(lambda: panel._picture_window, "no excluded photo")
        photo = panel._picture_window
        self.assertEqual(photo.photos.sample.currentText(), "Excluded")
        self.assertFalse(photo.next.isEnabled())
        photo.photos.included.click()
        self.assertFalse(panel.images._visible)
        photo.photos.sample.setCurrentIndex(0)
        photo.next.click()
        self.until(lambda: panel._task is None, "next photo failed")
        self.assertEqual(photo.position.text(), "2 of 2")
        with patch.object(panel.application.preview_service, "picture",
                          side_effect=RetouchingError("TEST_FAILURE", "Could not load photo")):
            photo.photos.sample.setCurrentIndex(1)
            self.until(lambda: panel._task is None, "failed scope change did not finish")
        self.assertIn("TEST_FAILURE", photo.feedback.text())
        self.assertEqual(photo.photos.sample.currentText(), "All photos")
        self.assertEqual(photo.position.text(), "2 of 2")
        photo.photos.sample.setCurrentIndex(1)
        self.until(lambda: panel._task is None, "could not retry scope")
        self.assertEqual(photo.position.text(), "1 of 1")
        photo.operations.menu().actions()[1].trigger()
        dialog = panel._stage_preview
        self.until(lambda: dialog._future is None, "no stage preview on empty sheet")
        self.assertEqual(dialog.photos.sample.currentText(), "Excluded")
        self.assertFalse(dialog.next.isEnabled())
        dialog.close()
        self.until(lambda: panel._picture_window, "empty sheet lost preview")
        panel._picture_window.close()
        self.assertEqual(panel.filter.currentData(), "excluded")
        self.assertFalse(panel.images._visible)
        self.assertFalse(panel._preview_available)

    def test_blocker_navigation_and_fix_inserts_before_from_preview(self):
        from retouching_tool.operations.skin_shine import DESCRIPTOR as SHINE
        from retouching_tool.operations.exposed_skin import DESCRIPTOR as SKIN
        from retouching_tool.ui.qt.operation_picker import OperationPicker
        window, panel = self.open_window((self.source,))
        self.wait_for_scan(panel, 1)
        window.resize(790, 590)
        page = window.pipeline_page
        editor = panel.application.pipeline_service
        first = editor.add_operation(SHINE.operation, SHINE.version).definition.stages[0]
        second = editor.add_operation(SHINE.operation, SHINE.version).definition.stages[-1]
        page._refresh_cards()
        panel.refresh_pipeline()
        self.assertTrue(panel.jump_issue.isVisible())
        self.assertIn("2 blocked", panel.jump_issue.text())
        panel.jump_issue.click()
        self.qt.processEvents()
        self.assertTrue(page.stage_cards[first.id].expand.isChecked())
        self.assertIn("Next issue", panel.jump_issue.text())
        panel.jump_issue.click()
        self.qt.processEvents()
        self.assertTrue(page.stage_cards[second.id].expand.isChecked())
        self.assertTrue(page.stage_cards[second.id].expand.visibleRegion())
        self.assertTrue(panel.start.visibleRegion())
        self.assertEqual(page.scroll.horizontalScrollBar().maximum(), 0)
        execute = QMessageBox.exec
        def find(dialog):
            button = next(b for b in dialog.buttons() if b.text() == "Find operation…")
            QTimer.singleShot(0, button.click)
            return execute(dialog)
        with patch.object(QMessageBox, "exec", find):
            page.stage_cards[first.id].preview_pipeline.click()
        picker = self.qt.activeModalWidget()
        self.assertIsInstance(picker, OperationPicker)
        self.assertEqual(picker.selected.descriptor, SKIN)
        self.assertEqual(picker.before, first.id)
        picker.add.click()
        self.qt.processEvents()
        self.assertEqual([s.stage.operation for s in editor.status.stages],
                         [SKIN.operation, SHINE.operation, SHINE.operation])
        self.assertEqual(editor.status.stages[0].state, "unavailable")
        page.stage_cards[first.id].toggle.click()
        self.qt.processEvents()
        self.assertIn("1 blocked", panel.jump_issue.text())
        page.stage_cards[second.id].toggle.click()
        self.qt.processEvents()
        self.assertFalse(panel.jump_issue.isVisible())
        self.assertTrue(editor.status.executable)

    def test_choices_pins_notes_and_filters_match_files_on_restart(self):
        from retouching_tool.ui.qt.photo_review import PhotoReview
        photo = self.source / "b.jpg"
        photo.write_bytes(next(iter(self.originals.values())))
        window, panel = self.open_window((self.source,))
        self.wait_for_scan(panel, 2)
        grid = panel.images
        grid.setCurrentRow(1)
        rect = grid.visualItemRect(grid.currentItem())
        QTest.mousePress(grid.viewport(), Qt.MouseButton.LeftButton, pos=rect.topLeft() + QPoint(13, 13))
        QTest.mouseRelease(grid.viewport(), Qt.MouseButton.LeftButton,
                           pos=grid.visualItemRect(grid.item(0)).topLeft() + QPoint(13, 13))
        self.assertTrue(grid.choice(0).included and grid.choice(1).included)
        QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=rect.topLeft() + QPoint(13, 13))
        self.assertFalse(grid.choice(1).included)
        QTest.keyClick(grid, Qt.Key.Key_P)
        def annotate():
            dialog = self.qt.activeModalWidget()
            if not isinstance(dialog, PhotoReview):
                return
            dialog.tags[0].click()
            dialog.tags[1].click()
            dialog.note.setPlainText("Wrist at 100%")
            dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()
        QTimer.singleShot(0, annotate)
        QTest.keyClick(grid, Qt.Key.Key_R)
        self.assertEqual(grid.reviews[1].tags, ("Missed skin",))
        panel.thumbnail_size.setCurrentIndex(2)
        panel.destination.setText(str(self.destination))
        self.close_window(window)
        window, panel = self.open_window()
        self.wait_for_scan(panel, 2)
        self.wait_for_space(panel)
        grid = panel.images
        self.assertEqual(panel.thumbnail_size.currentIndex(), 2)
        self.assertEqual(grid.currentRow(), 1)
        self.assertFalse(grid.choice(1).included)
        self.assertEqual(grid.pinned, {1})
        self.assertEqual(grid.reviews[1].note, "Wrist at 100%")
        self.assertEqual(len(panel._plan.images), 1)
        report = self.root / "quality.txt"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(report), "")):
            panel.notes_report.click()
        self.assertIn("Wrist at 100%", report.read_text(encoding="utf-8-sig"))
        panel.filter.setCurrentIndex(panel.filter.findData("included"))
        self.assertTrue(grid.item(1).isHidden())
        self.assertEqual(panel.uncheck_all.text(), "Uncheck shown")
        panel.uncheck_all.click()
        self.assertFalse(panel._selected_ids())
        panel.filter.setCurrentIndex(panel.filter.findData("excluded"))
        self.assertFalse(grid.item(1).isHidden())
        panel.filter.setCurrentIndex(panel.filter.findData("pinned"))
        panel.check_all.click()
        self.assertFalse(grid.choice(0).included)
        self.assertTrue(grid.choice(1).included)
        panel.uncheck_all.click()
        with Image.new("RGB", (81, 61), "brown") as replacement:
            replacement.save(photo)
        panel.scan.click()
        self.wait_for_scan(panel, 2)
        self.assertIn("1 changed", panel.setup_message.text())
        self.assertFalse(grid.choice(0).included)
        self.assertTrue(grid.choice(1).included)
        self.assertFalse(grid.pinned or grid.reviews)
        panel.recursive.setChecked(True)
        self.wait_for_scan(panel, 3)
        self.assertEqual(len(panel._selected_ids()), 3)

    def test_exports_shortcut_creates_folder_only_when_starting(self):
        _, panel = self.open_window((self.source,))
        self.wait_for_scan(panel, 1)
        self.assertFalse(panel.source_options.isVisible())
        panel.subfolder.click()
        folder = self.source / "Exports"
        self.assertEqual(panel.destination.text(), str(folder))
        self.assertEqual(panel.destination.selectedText(), "Exports")
        self.wait_for_space(panel)
        self.assertIn("created on Start", panel.readiness.text())
        self.assertFalse(folder.exists())
        panel.start.click()
        self.until(lambda: "1 exported" in panel.job_counts.text() and panel.monitor.close_button.isEnabled(),
                   "the new destination did not receive an export")
        self.assertTrue((folder / "a.jpg").is_file())
        panel.monitor.close_button.click()
        self.until(lambda: panel._task is None, "release the completed job")
        panel.recursive.setChecked(True)
        self.wait_for_scan(panel, 3)
        self.assertFalse(panel.subfolder.isEnabled())
        self.assertFalse(panel.start.isEnabled())
        self.assertTrue(panel.name_error.isVisible())
        panel.filter.setCurrentIndex(panel.filter.findData("pinned"))
        self.assertTrue(panel.name_error.isVisible())
        self.assertFalse(panel.start.isEnabled())

    def test_bulk_photo_checks_preserve_preview_selection_and_recheck_space_once(self):
        _, panel = self.open_window(tuple(self.originals))
        self.assertFalse(panel.check_all.isEnabled() or panel.uncheck_all.isEnabled())
        self.wait_for_scan(panel, 2)
        panel.destination.setText(str(self.destination))
        self.wait_for_space(panel)
        panel.images.setCurrentRow(1)
        current = panel.images.currentItem()
        self.assertFalse(panel.check_all.isEnabled())
        self.assertTrue(panel.uncheck_all.isEnabled())
        with patch.object(panel.application.batch_service, "estimate", wraps=panel.application.batch_service.estimate) as estimate:
            panel.uncheck_all.click()
            estimate.assert_called_once()
            self.assertIn("0 included", panel.source_summary.text())
            self.assertFalse(panel.start.isEnabled() or panel.uncheck_all.isEnabled())
            self.assertEqual(panel.space.text(), "")
            panel.images.item(0).setCheckState(Qt.CheckState.Checked)
            self.assertTrue(panel.check_all.isEnabled() and panel.uncheck_all.isEnabled())
            estimate.reset_mock()
            panel.check_all.click()
            estimate.assert_called_once()
        self.wait_for_space(panel)
        self.assertIn("2 included", panel.source_summary.text())
        self.assertIs(panel.images.currentItem(), current)
        self.assertFalse(panel.check_all.isEnabled())

    def test_sequential_folder_preflight_and_jpeg_export(self):
        corrupt = self.source / "broken.jpg"
        corrupt.write_bytes(b"not a JPEG")
        window, panel = self.open_window()
        try:
            with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.source)):
                panel.findChild(QPushButton, "chooseSourceFolder").click()
            self.wait_for_scan(panel, 2)
            panel.recursive.setChecked(True)
            self.assertEqual(panel.images.count(), 0)
            self.wait_for_scan(panel, 3)
            self.assertIn("1 unreadable", panel.source_summary.text())

            panel.destination.setText(str(self.nested))
            self.wait_for_space(panel, ready=False)
            self.assertIn("DESTINATION_INSIDE_SOURCE", panel.space.text())
            panel.destination.setText(str(self.destination))
            self.wait_for_space(panel, ready=False)
            self.assertIn("BATCH_INDEX_INCOMPLETE", panel.space.text())
            row = next(row for row in range(3) if panel.images.item(row).text() == corrupt.name)
            panel.images.item(row).setCheckState(Qt.CheckState.Unchecked)
            self.assertIn("1 excluded", panel.source_summary.text())
            self.assertIn("Estimated temporary space", panel.space.text())
            self.wait_for_space(panel)
            self.assertIn("MiB", panel.space.text())
            self.assertIn("required", panel.space.text())
            collision = self.destination / "a.jpg"
            collision.write_bytes(b"occupied after preflight")
            with self.choose_existing("Stop processing", collision):
                panel.start.click()
                self.until(lambda: panel.scan.isEnabled(), "job creation did not return")
            self.assertIn("stopped", panel.setup_message.text())
            self.assertTrue(panel.start.isEnabled())
            self.assertFalse(saved_job_files(panel.application.job_service.job_folder))
            self.assertEqual(collision.read_bytes(), b"occupied after preflight")
            collision.unlink()
            with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.destination)):
                panel.findChild(QPushButton, "chooseDestination").click()
            self.wait_for_space(panel)
            panel.quality.setValue(81)
            panel.chroma.setCurrentText("4:2:0")
            panel.progressive.setChecked(True)
            panel.start.click()
            self.until(lambda: panel.monitor.close_button.isEnabled() and panel.results.rowCount() == 2,
                       "finished job did not become available")
            self.assertIn("2 exported", panel.job_counts.text())
            self.assertIn("JPEG 81, 4:2:0, progressive", panel.job_metadata.text())
            self.assertEqual(panel.job_progress.value(), 2)
            self.assertRegex(panel.job_timing.text(), r"Elapsed: \d+:\d\d:\d\d .*Estimated remaining: 0:00:00$")
            self.assertFalse((self.destination / corrupt.name).exists())
            for path, original in self.originals.items():
                self.assertEqual(path.read_bytes(), original)
                with Image.open(self.destination / path.relative_to(self.source)) as image:
                    self.assertEqual(image.getexif()[271], "Desktop Test Camera")
                    self.assertEqual(JpegImagePlugin.get_sampling(image), 2)
                    self.assertTrue(image.info["progressive"])
            records = [json.loads(line) for line in self.log.path.read_text(encoding="utf-8").splitlines()]
            error = next(event for event in records if event["code"] == "DESTINATION_INSIDE_SOURCE")
            self.assertIn("index_id", error)
            self.assertIn("Traceback", error["exception"])
        finally:
            self.close_window(window)

    def test_format_selection_rechecks_destination_and_starts_staged_png_worker(self):
        _, panel = self.open_window((self.source,))
        self.wait_for_scan(panel, 1)
        panel.destination.setText(str(self.destination))
        self.wait_for_space(panel)
        panel.export_toggle.click()
        panel.format.setCurrentText("JPEG XL")
        self.assertTrue(panel.jxl_effort.isVisible())
        panel.jxl_lossless.setChecked(True)
        self.assertFalse(panel.jxl_quality.isEnabled())
        panel.format.setCurrentText("TIFF")
        self.assertTrue(panel.tiff_compression.isVisible())
        self.assertFalse(panel.jxl_effort.isVisible())
        panel.format.setCurrentText("BMP")
        self.assertTrue(panel.bmp_dpi.isVisible())
        self.assertTrue(any("EXIF" in label.text() and label.isVisible() for label in panel.export.findChildren(QLabel)))
        collision = self.destination / "a.png"
        collision.touch()
        panel.format.setCurrentText("PNG")
        self.assertFalse(panel.start.isEnabled())
        self.wait_for_space(panel)
        self.assertNotIn("OUTPUT_COLLISION", panel.space.text())
        panel.mode.setCurrentIndex(1)
        panel.png_compression.setValue(2)
        self.wait_for_space(panel)
        with self.choose_existing("Overwrite existing files", collision):
            panel.start.click()
            self.until(lambda: panel.monitor.close_button.isEnabled() and panel.results.rowCount() == 1, "PNG worker did not finish")
        self.assertIn("1 exported", panel.job_counts.text())
        self.assertIn("PNG lossless, compression 2", panel.job_metadata.text())
        with Image.open(collision) as output:
            self.assertEqual(output.format, "PNG")
            self.assertEqual(output.getexif()[271], "Desktop Test Camera")

    def test_skip_existing_files_runs_only_the_remaining_photos(self):
        _, panel = self.open_window((self.source,))
        self.wait_for_scan(panel, 1)
        panel.recursive.setChecked(True)
        self.wait_for_scan(panel, 2)
        collision = self.destination / "a.jpg"
        collision.write_bytes(b"previous export")
        remaining = panel._index.images[1]
        free = BASE_SCRATCH_BYTES + remaining.working_bytes + 2 * remaining.stamp.size
        with patch("retouching_tool.application.batch.shutil.disk_usage", return_value=SimpleNamespace(free=free)):
            panel.destination.setText(str(self.destination))
            self.wait_for_space(panel)
            self.assertFalse(panel._plan.ready)
            with self.choose_existing("Skip existing files", collision):
                panel.start.click()
                self.until(lambda: panel.monitor.close_button.isEnabled() and "1 exported" in panel.job_counts.text(),
                           "remaining photo was not exported")
        self.assertIn("1 skipped", panel.job_counts.text())
        self.assertEqual(collision.read_bytes(), b"previous export")
        self.assertEqual(panel.results.item(0, 2).text(), "0")
        self.assertEqual(panel.job_progress.value(), panel.job_progress.maximum())
        self.assertTrue((self.destination / "nested" / "фото.jpg").is_file())

    def test_destination_picker_starts_in_source_until_destination_is_chosen(self):
        _, panel = self.open_window()
        browse = panel.findChild(QPushButton, "chooseDestination")
        with patch.object(QFileDialog, "getExistingDirectory", return_value="") as picker:
            browse.click()
            picker.assert_called_once_with(panel, "Choose destination folder", "")

        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.source)):
            panel.findChild(QPushButton, "chooseSourceFolder").click()
        self.wait_for_scan(panel, 1)
        with patch.object(QFileDialog, "getExistingDirectory", return_value="") as picker:
            browse.click()
            picker.assert_called_once_with(panel, "Choose destination folder", str(self.source))
            self.assertEqual(panel.destination.text(), "")

        avif = self.nested / "фото.avif"
        with Image.new("RGB", (32, 24), "green") as image:
            image.save(avif)
        files = [str(avif), str(self.source / "a.jpg")]
        with patch.object(QFileDialog, "getOpenFileNames", return_value=(files, "")) as picker:
            panel.findChild(QPushButton, "chooseSourceFiles").click()
            for suffix in ("jpg", "jpeg", "avif", "jxl", "png", "tif", "tiff", "bmp", "dng"):
                self.assertIn(f"*.{suffix}", picker.call_args.kwargs["filter"])
        self.wait_for_scan(panel, 2)
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.destination)) as picker:
            browse.click()
            picker.assert_called_once_with(panel, "Choose destination folder", str(self.nested))
            browse.click()
            picker.assert_called_with(panel, "Choose destination folder", str(self.destination))

    def test_duplicate_stems_block_start_and_highlight_until_rescanned(self):
        conflict = self.nested / "A.PNG"
        with Image.new("RGB", (20, 36), "green") as photo:
            photo.save(conflict)
        _, panel = self.open_window((self.source,))
        self.wait_for_scan(panel, 1)
        panel.destination.setText(str(self.destination))
        self.until(panel.start.isEnabled, "initial scan should be ready")
        panel.recursive.setChecked(True)
        self.wait_for_scan(panel, 3)
        self.assertFalse(panel.start.isEnabled())
        self.assertTrue(panel.name_error.isVisible())
        self.assertIn("Rename or remove", panel.name_error.toPlainText())
        for path in (self.source / "a.jpg", conflict):
            self.assertIn(str(path), panel.name_error.toPlainText())
            tile, = panel.images.findItems(path.name, Qt.MatchFlag.MatchExactly)
            self.assertEqual(tile.background().color().name(), "#ffd6df")
        tile.setCheckState(Qt.CheckState.Unchecked)
        panel.format.setCurrentText("TIFF")
        self.assertFalse(panel.start.isEnabled())
        self.assertTrue(panel.name_error.isVisible())
        with self.assertRaises(RetouchingError) as caught:
            panel.application.batch_service.preflight(*panel._plan_args()[0], **panel._plan_args()[1], check_outputs=False)
        self.assertEqual(caught.exception.code, "SOURCE_NAME_CONFLICT")
        conflict.rename(conflict.with_name("unique.PNG"))
        panel.scan.click()
        self.wait_for_scan(panel, 3)
        self.until(panel.start.isEnabled, "renaming then rescanning should clear the conflict")
        self.assertFalse(panel.name_error.isVisible())
        tile, = panel.images.findItems("a.jpg", Qt.MatchFlag.MatchExactly)
        self.assertEqual(tile.background().style(), Qt.BrushStyle.NoBrush)

    def test_auto_preflight_after_folder_selection_rescan_and_destination_edit(self):
        _, panel = self.open_window()
        self.assertIsNone(panel.findChild(QPushButton, "checkBatchSpace"))
        self.assertEqual(panel.start.text(), "Start processing")
        self.assertEqual(panel.scan.text(), "Rescan source folder")
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.destination)):
            panel.findChild(QPushButton, "chooseDestination").click()
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.source)):
            panel.findChild(QPushButton, "chooseSourceFolder").click()
        self.until(panel.start.isEnabled, "selecting the source did not validate disk space")

        collision = self.destination / "a.jpg"
        collision.touch()
        panel.scan.click()
        self.assertFalse(panel.start.isEnabled())
        self.until(panel.start.isEnabled, "existing files blocked the rescan")
        collision.unlink()

        service = panel.application.batch_service
        preflight = service.preflight
        started, release = Event(), Event()

        def delayed(index, destination, **options):
            if destination == self.destination:
                started.set()
                if not release.wait(5):
                    raise TimeoutError("Disk check test did not release the request")
            return preflight(index, destination, **options)

        with patch.object(service, "preflight", delayed):
            panel.scan.click()
            self.until(started.is_set, "new rescan did not check the destination")
            try:
                panel.destination.setText(str(self.source))
            finally:
                release.set()
            self.wait_for_space(panel, ready=False)
            self.assertIsNone(panel._plan)
            self.assertNotIn("required ·", panel.space.text())
        panel.destination.setText(str(self.destination))
        self.until(panel.start.isEnabled, "valid destination did not restore start")

    def test_confirmed_break_of_paused_job(self):
        _, panel = self.open_window(tuple(self.originals), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 2)
        panel.destination.setText(str(self.destination))
        panel.mode.setCurrentIndex(panel.mode.findData("staged"))
        self.wait_for_space(panel)
        self.start_at_checkpoint(panel, "pause", panel.start)
        panel.pause.click()
        self.until(panel.resume.isEnabled, "Continue did not become available")
        self.assertIs(self.qt.activeModalWidget(), panel.monitor)
        self.assertEqual(panel.resume.text(), "Continue")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            panel.cancel.click()
        self.assertTrue(panel.resume.isEnabled())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            panel.cancel.click()
        self.until(lambda: panel.job_heading.text().startswith("Canceled"), "paused job was not canceled")
        self.assertEqual(list(self.destination.iterdir()), [])
        self.assertFalse(panel.resume.isEnabled())
        panel.monitor.close_button.click()
        self.assertIsNone(self.qt.activeModalWidget())

    def test_diagnostics_search_copy_and_workspace_links(self):
        with Image.new("RGB", (40, 30), (240, 160, 80)) as image:
            image.save(self.source / "bright.jpg")
        window, panel = self.open_window((self.source,))
        self.wait_for_scan(panel, 2)
        editor = panel.application.pipeline_service
        stage_id = editor.add_operation("core.exposure", 1).stages[-1].stage.id
        editor.set_parameter(stage_id, "stops", 3)
        window.pipeline_page._refresh_cards()
        panel.refresh_pipeline()
        panel.destination.setText(str(self.destination))
        self.wait_for_space(panel)
        panel.start.click()
        self.until(lambda: panel.monitor.close_button.isEnabled() and panel.results.rowCount() == 2,
                   "finished job did not become available")
        job_id = panel._status.job_id
        image_id = next(image.image_id for image in panel._status.images if image.source.name == "bright.jpg")

        def open_diagnostics(button):
            button.click()
            dialog = next(dialog for dialog in window.findChildren(DiagnosticsDialog) if dialog.isVisible())
            self.until(lambda: dialog.pending is None, "diagnostic search did not finish")
            return dialog

        dialog = open_diagnostics(panel.job_diagnostics)
        self.assertEqual(dialog.job_id.text(), job_id)
        self.assertEqual(dialog.severity.currentData(), "WARNING")
        self.assertTrue(all(event.job_id == job_id for event in dialog.events))
        dialog.text.setText("clipped channel samples")
        dialog.stage_id.setText(stage_id)
        dialog.image_id.setText(image_id)
        dialog.findChild(QPushButton, "refreshDiagnostics").click()
        self.until(lambda: dialog.pending is None, "filtered diagnostics did not finish")
        self.assertEqual([event.code for event in dialog.events], ["EXPOSURE_CLIPPED"])
        self.assertIn("clipped_samples", dialog.details.toPlainText())
        self.assertIn("worker_run_id", dialog.details.toPlainText())
        dialog.copy.click()
        self.assertEqual(self.qt.clipboard().text(), dialog.details.toPlainText())

        report = self.root / "job diagnostics.zip"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(report), "ZIP archive (*.zip)")) as save:
            dialog.export.click()
            self.assertIn("job diagnostics", save.call_args.args[1])
        self.until(lambda: dialog.pending is None, "job diagnostics export did not finish")
        self.assertIn("Saved", dialog.feedback.text())
        self.assertIn("README.txt", dialog.feedback.text())
        self.assertEqual([event.code for event in dialog.events], ["EXPOSURE_CLIPPED"])
        with ZipFile(report) as archive:
            events = [json.loads(line) for line in archive.read("events.jsonl").splitlines()]
            self.assertTrue(all(event["job_id"] == job_id for event in events))
            self.assertIn("EXPOSURE_CLIPPED", {event["code"] for event in events})
            self.assertIn("JOB_CREATED", {event["code"] for event in events})
            self.assertNotIn(b"bright.jpg", archive.read("settings.json"))
            self.assertNotIn(b"bright.jpg", archive.read("events.jsonl"))

        with patch.object(QDesktopServices, "openUrl", return_value=True) as opener:
            dialog.open_folder.click()
            self.assertEqual(Path(opener.call_args.args[0].toLocalFile()), self.log.path.parent)
        with patch.object(QDesktopServices, "openUrl", return_value=False):
            dialog.open_folder.click()
            self.assertIn("Check the Logs folder", dialog.feedback.text())
            self.assertEqual(self.log.records[-1]["code"], "DIAGNOSTIC_FOLDER_OPEN_FAILED")
            self.assertEqual(self.log.records[-1]["job_id"], job_id)
        dialog.photo.click()
        self.assertFalse(dialog.isVisible())
        detail = self.qt.activeModalWidget()
        self.assertEqual(detail.windowTitle(), "Batch photo")
        self.assertIn("bright.jpg", detail.findChild(QPlainTextEdit).toPlainText())
        detail.findChild(QPushButton).click()
        self.assertIs(self.qt.activeModalWidget(), panel.monitor)
        self.assertEqual(panel._job_id, job_id)
        panel.result_buttons["failed"].click()
        self.assertTrue(all(panel.results.isRowHidden(i) for i in range(2)))
        panel.result_buttons["warnings"].click()
        self.assertEqual([not panel.results.isRowHidden(i) for i in range(2)],
                         [image.warnings > 0 for image in panel._status.images])
        panel.result_buttons["all"].click()
        self.assertFalse(any(panel.results.isRowHidden(i) for i in range(2)))
        with patch.object(QDesktopServices, "openUrl", return_value=True) as opener:
            panel.open_destination.click()
            self.assertEqual(Path(opener.call_args.args[0].toLocalFile()), self.destination)
        panel.monitor.close_button.click()
        self.until(lambda: panel._task is None, "finished job was not discarded")
        self.assertFalse(saved_job_files(panel.application.job_service.job_folder))

        panel.filter.setCurrentIndex(panel.filter.findData("pinned"))
        self.assertIsNone(panel._current_image())
        dialog = open_diagnostics(window.findChild(QPushButton, "openDiagnostics"))
        self.assertEqual(dialog.job_id.text(), "")
        row = next(row for row, event in enumerate(dialog.events) if event.code == "EXPOSURE_CLIPPED")
        self.assertTrue(panel.show_diagnostic_photo(dialog.events[row]))
        self.assertEqual(panel.filter.currentData(), "all")
        self.assertEqual(panel._current_image().image_id, image_id)
        dialog.table.selectRow(row)
        with patch.object(window.pipeline_page.scroll, "ensureWidgetVisible") as reveal:
            dialog.operation.click()
            reveal.assert_called_once_with(window.pipeline_page.stage_cards[stage_id])
        self.assertFalse(dialog.isVisible())

    def test_large_monitor_reuses_result_cells_and_preserves_selection(self):
        from PySide6.QtWidgets import QHeaderView
        _, panel = self.open_window()
        rows = [SimpleNamespace(source=self.source / f"{n}.jpg", output=self.destination / f"{n}.jpg",
                                status="queued", message=None, warnings=0, attempts=0, completed_stages=0)
                for n in range(500)]
        status = SimpleNamespace(job_id="sample", mode="staged", stage_ids=("one", "two"), images=rows)
        panel._show_results(rows, None, status)
        table = panel.results
        table.selectRow(400)
        name, result = table.item(400, 0), table.item(400, 1)
        for column in range(table.columnCount()):
            self.assertNotEqual(table.horizontalHeader().sectionResizeMode(column),
                                QHeaderView.ResizeMode.ResizeToContents)
        current = [SimpleNamespace(**{**vars(image), "status": "completed", "warnings": 1,
                                      "attempts": 1, "completed_stages": 2}) for image in rows]
        panel._show_results(current, status, SimpleNamespace(**{**vars(status), "images": current}))
        self.assertIs(table.item(400, 0), name)
        self.assertIs(table.item(400, 1), result)
        self.assertEqual(result.text(), "Exported with warnings")
        self.assertEqual(table.currentRow(), 400)
        self.assertTrue(name.isSelected())

    def test_finished_job_groups_warnings_inspects_real_export_and_reselects_failures(self):
        from retouching_tool.ui.qt.picture_window import PictureComparison
        _, panel = self.open_window(tuple(self.originals))
        self.wait_for_scan(panel, 2)
        panel.destination.setText(str(self.destination))
        self.wait_for_space(panel)
        worker = panel.application.job_worker
        launch = worker.start
        failed = panel._index.images[1]

        def change_before_run(job_id):
            # Only the generated source in this temporary workspace changes after the snapshot.
            failed.path.write_bytes(b"fixture changed between freeze and start")
            return launch(job_id)

        with patch.object(worker, "start", change_before_run):
            panel.start.click()
            self.until(lambda: panel._status and panel._status.terminal and panel.monitor.close_button.isEnabled(),
                       "did not finish processing the test job")
        status = panel._status
        self.assertIn("1 failed", panel.job_counts.text())
        self.assertEqual(panel.results.item(0, 0).text(), status.images[0].source.name)
        self.assertEqual(panel.results.item(0, 1).text(), "Exported with warnings")
        self.assertEqual(panel.results.item(1, 1).text(), "Failed")
        group = next(i for i, g in enumerate(panel._issue_groups, 1) if g.code == "INPUT_SRGB_ASSUMED")
        panel.causes.setCurrentIndex(group)
        self.assertFalse(panel.results.isRowHidden(0))
        self.assertTrue(panel.results.isRowHidden(1))
        panel.results.selectRow(0)
        panel.inspect_result.click()
        details = self.qt.activeModalWidget()
        self.assertIn("INPUT_SRGB_ASSUMED", details.findChild(QPlainTextEdit).toPlainText())
        details.accept()
        self.assertTrue(panel.compare_result.isEnabled())
        panel.compare_result.click()
        self.until(lambda: panel._task is None, "comparison did not open")
        comparison = self.qt.activeModalWidget()
        self.assertEqual(comparison.objectName(), "verifiedExport", panel.job_message.text())
        view = comparison.findChild(PictureComparison)
        view.actual_size()
        self.assertTrue(view.after.isVisible())
        comparison.accept()
        self.assertTrue(view.after.pixmap().isNull())
        status.images[0].output.write_bytes(b"tampered test output")
        panel.compare_result.click()
        self.until(lambda: panel._task is None, "receipt check did not finish")
        self.assertIn("JOB_EXPORT_CONFLICT", panel.job_message.text())
        panel.retry_failed.click()
        self.assertTrue(panel.monitor.isVisible())
        self.assertEqual(panel._selected_ids(), (failed.image_id,))
        self.assertTrue(panel.export_issues.isEnabled())
        panel.monitor.close_button.click()
        self.until(lambda: panel._task is None, "completion cleanup pending")
        self.assertFalse(panel.start.isEnabled())
        self.assertTrue(panel._space_check_after or panel._space_check)

    def test_export_current_batch_warnings_while_running_and_after_completion(self):
        _, panel = self.open_window(tuple(self.originals), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 2)
        panel.destination.setText(str(self.destination))
        panel.mode.setCurrentIndex(panel.mode.findData("staged"))
        self.wait_for_space(panel)
        with self.log.changing_settings(self.log.path.parent, replace(self.log.settings, level="CRITICAL")):
            pass
        self.start_at_checkpoint(panel, "pause", panel.start)
        job_id = panel._job_id
        for index in range(205):
            self.log.emit("TEST_WARNING", f"Warning number {index}", level="WARNING", job_id=job_id)
        self.log.emit("OTHER_JOB_ERROR", "Unrelated", level="ERROR", job_id="other")

        def export(path):
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                panel.export_issues.click()
            self.until(lambda: panel._report is None, "text report did not finish")
            return path.read_text(encoding="utf-8")

        running = export(self.root / "running.txt")
        self.assertEqual(running.count("TEST_WARNING"), 205)
        self.assertNotIn("OTHER_JOB_ERROR", running)
        self.assertIn("WARNING", running)
        self.assertTrue(panel.pause.isEnabled())
        panel.pause.click()
        self.until(panel.resume.isEnabled, "batch did not pause")
        panel.resume.click()
        self.until(lambda: panel.monitor.close_button.isEnabled() and "2 exported" in panel.job_counts.text(),
                   "worker did not complete")
        self.log.emit("TEST_FAILURE", "Ошибка записи", level="ERROR", job_id=job_id)
        complete = export(self.root / "finished.txt")
        self.assertIn("Ошибка записи", complete)
        self.assertIn("INPUT_SRGB_ASSUMED", complete)
        self.assertEqual(complete.count("TEST_WARNING"), 205)
        self.assertEqual(self.log.job_issues.activity[0], "JOB_EXPORT_STARTED")
        persisted = self.log.path.read_text(encoding="utf-8")
        self.assertNotIn("TEST_WARNING", persisted)
        self.assertNotIn("JOB_EXPORT_STARTED", persisted)
        panel.monitor.close_button.click()
        self.until(lambda: panel._task is None, "job cleanup did not finish")
        self.assertEqual(saved_job_files(panel.application.job_service.job_folder), ())
        self.assertFalse(list((panel.application.job_service.job_folder).glob("*.issues")))
        self.assertTrue((self.root / "finished.txt").exists())

    def test_failed_batch_preparation_can_export_its_error_and_retry_a_save(self):
        _, panel = self.open_window(tuple(self.originals))
        self.wait_for_scan(panel, 2)
        panel.destination.setText(str(self.destination))
        self.wait_for_space(panel)
        with patch.object(panel.application.pipeline_service, "preflight", side_effect=OSError("fixture storage error")):
            panel.start.click()
            self.until(lambda: panel.job_heading.text() == "Batch could not start", "preparation error was not shown")
        path = self.root / "errors.txt"
        path.write_text("keep", encoding="utf-8")
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            panel.export_issues.click()
            self.until(lambda: panel._report is None, "report error was not shown")
            self.assertEqual(path.read_text(encoding="utf-8"), "keep")
            self.assertIn("Cannot save report", panel.job_message.text())
            path.unlink()
            panel.export_issues.click()
            self.until(lambda: panel._report is None, "retry did not finish")
        report = path.read_text(encoding="utf-8")
        self.assertIn("JOB_CREATE_FAILED", report)
        self.assertIn("fixture storage error", report)
        self.assertIn("Traceback", report)
        panel.monitor.close_button.click()
        self.until(lambda: panel._task is None, "preparation cleanup did not finish")
        self.assertFalse(list((panel.application.job_service.job_folder).glob("*.issues")))

    def test_staged_pause_continue_and_cancel(self):
        pipeline = ROOT / "examples/pipelines/reference.json"
        window, panel = self.open_window(tuple(self.originals), pipeline=pipeline)
        panel.application.pipeline_service.set_enabled("exposure-reference", True)
        panel.refresh_pipeline()
        self.assertEqual(panel.images.count(), 0)
        self.assertFalse(saved_job_files(panel.application.job_service.job_folder))
        self.wait_for_scan(panel, 2)
        panel.destination.setText(str(self.destination))
        self.wait_for_space(panel)
        panel.mode.setCurrentIndex(panel.mode.findData("staged"))
        self.assertFalse(panel.start.isEnabled())
        self.wait_for_space(panel)
        worker = panel.application.job_worker
        launch = worker.start
        with patch("retouching_tool.ui.qt.batch_panel.monotonic", return_value=100.0) as clock:
            def start(job_id):
                run = launch(job_id)
                clock.return_value = 112.0
                return run

            with patch.object(worker, "start", start):
                self.start_at_checkpoint(panel, "pause", panel.start)
            self.until(lambda: panel.job_progress.value() == 1, "stage progress did not reach the monitor")
            # Three enabled stages plus export across two photos, one unit committed.
            self.assertIn("Elapsed: 0:00:12", panel.job_timing.text())
            self.assertIn("Estimated remaining: 0:01:24", panel.job_timing.text())
            clock.return_value += 1
            self.until(lambda: "0:01:23" in panel.job_timing.text(), "ETA did not count down between checkpoints")
            panel.pause.click()
            self.until(lambda: panel.resume.isEnabled(), "paused job did not become resumable")
            clock.return_value += 3600
            panel._tick()
            self.assertIn("Elapsed: 0:00:13", panel.job_timing.text())
            self.assertIn("Estimated remaining: —", panel.job_timing.text())
        self.assertTrue(panel.job_heading.text().startswith("Paused"))
        self.assertGreater(panel.job_progress.value(), 0)
        self.assertLess(panel.job_progress.value(), panel.job_progress.maximum())
        issues = panel.application.job_service.current_issues
        for dismiss in (lambda: QTest.keyClick(panel.monitor, Qt.Key.Key_Escape), panel.monitor.close,
                        panel.monitor.close_button.click):
            defaults = []
            def decline():
                question = self.qt.activeModalWidget()
                if isinstance(question, QMessageBox):
                    defaults.append(question.defaultButton().text())
                    question.defaultButton().click()
            QTimer.singleShot(0, decline)
            dismiss()
            self.assertEqual(defaults, ["Keep batch open"])
            self.assertTrue(panel.monitor.isVisible() and panel.resume.isEnabled())
            self.assertIs(panel.application.job_service.current_issues, issues)
        self.start_at_checkpoint(panel, "cancel", panel.resume)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as confirm:
            QTest.keyClick(panel.monitor, Qt.Key.Key_Escape)
            confirm.assert_called_once()
            self.assertEqual(confirm.call_args.args[-1], QMessageBox.StandardButton.No)
        self.assertTrue(panel.monitor.isVisible())
        self.assertTrue(panel.pause.isEnabled())
        self.assertIsNone(panel._request_sent)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            panel.cancel.click()
        self.until(lambda: panel.monitor.close_button.isEnabled(), "canceled job did not finish")
        self.assertTrue(panel.job_heading.text().startswith("Canceled"))
        self.assertIn("2 canceled", panel.job_counts.text())
        self.assertIn("Estimated remaining: —", panel.job_timing.text())
        self.assertFalse(panel.resume.isEnabled())
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_close_discards_active_staged_job_and_next_run_skips_exports(self):
        window, panel = self.open_window((self.source,), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 1)
        panel.recursive.setChecked(True)
        self.wait_for_scan(panel, 2)
        panel.destination.setText(str(self.destination))
        panel.mode.setCurrentIndex(panel.mode.findData("staged"))
        panel.format.setCurrentText("PNG")
        panel.png_compression.setValue(2)
        self.wait_for_space(panel)
        self.start_at_checkpoint(panel, "cancel", panel.start)
        jobs = panel.application.job_service
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as decline:
            self.assertFalse(window.close())
        self.assertEqual(decline.call_args.args[-1], QMessageBox.StandardButton.No)
        self.assertTrue(window.isVisible() and panel.monitor.isVisible() and panel.pause.isEnabled())
        self.assertIsNone(panel._request_sent)
        self.close_window(window)
        self.assertEqual(saved_job_files(panel.application.job_service.job_folder), ())
        self.assertFalse(list(jobs.batch.scratch.glob("auto-retouch-job-*")))
        existing = self.destination / "a.png"
        existing.write_bytes(b"already exported")
        _, panel = self.open_window()
        self.wait_for_scan(panel, 2)
        self.assertIsNone(panel.findChild(QPushButton, "openSavedJob"))
        self.assertTrue(panel.recursive.isChecked())
        self.assertEqual(panel.destination.text(), str(self.destination))
        self.assertEqual(panel.mode.currentData(), "staged")
        self.assertEqual(panel.format.currentText(), "PNG")
        self.assertEqual(panel.png_compression.value(), 2)
        self.wait_for_space(panel)
        with self.choose_existing("Skip existing files", existing):
            panel.start.click()
            self.until(lambda: "1 exported" in panel.job_counts.text(), "fresh job did not finish")
        self.assertIn("1 skipped", panel.job_counts.text())
        self.assertEqual(existing.read_bytes(), b"already exported")

    def test_restart_restores_options_for_each_export_format_on_immediate_close(self):
        window, panel = self.open_window()
        panel.quality.setValue(79)
        panel.chroma.setCurrentText("4:2:0")
        panel.progressive.setChecked(True)
        panel.jxl_quality.setValue(74)
        panel.jxl_lossless.setChecked(True)
        panel.jxl_effort.setValue(4)
        panel.png_compression.setValue(1)
        panel.tiff_compression.setCurrentText("None")
        panel.bmp_dpi.setValue(144)
        panel.format.setCurrentText("JPEG XL")
        self.close_window(window)
        _, panel = self.open_window()
        self.assertEqual(panel.format.currentText(), "JPEG XL")
        self.assertFalse(panel.jxl_quality.isEnabled())
        self.assertEqual((panel.quality.value(), panel.chroma.currentText(), panel.progressive.isChecked()),
                         (79, "4:2:0", True))
        self.assertEqual((panel.jxl_quality.value(), panel.jxl_lossless.isChecked(), panel.jxl_effort.value()),
                         (74, True, 4))
        self.assertEqual((panel.png_compression.value(), panel.tiff_compression.currentText(), panel.bmp_dpi.value()),
                         (1, "None", 144))

    def test_invalid_batch_preferences_and_write_failure_are_visible(self):
        path = self.root / "state.json"
        path.write_text(json.dumps({"schema_version": 1, "batch": {"recursive": "no"}}), encoding="utf-8")
        window, panel = self.open_window()
        warning = window.findChild(QLabel, "diagnosticsWarning")
        self.assertIn("Could not restore batch settings", warning.text())
        self.assertFalse(panel.recursive.isChecked())
        self.assertEqual(panel.format.currentText(), "JPEG")
        with patch.object(panel.application.state, "update", side_effect=PermissionError("busy settings file")):
            panel.format.setCurrentText("TIFF")
            self.until(lambda: "Could not save batch settings" in warning.text(), "save failure was hidden")
        for code in ("BATCH_SETTINGS_RESTORE_FAILED", "BATCH_SETTINGS_SAVE_FAILED"):
            event = next(record for record in self.log.records if record["code"] == code)
            self.assertIn("Traceback", event["exception"])
        self.assertEqual(json.loads(path.read_bytes())["batch"], {"recursive": "no"})
        self.close_window(window)
        self.assertEqual(json.loads(path.read_bytes())["batch"]["format"], "TIFF")

    def test_pipeline_change_during_freeze_leaves_job_queued_for_review(self):
        pipeline = ROOT / "examples/pipelines/reference.json"
        _, panel = self.open_window(tuple(self.originals), pipeline=pipeline)
        self.wait_for_scan(panel, 2)
        panel.destination.setText(str(self.destination))
        self.wait_for_space(panel)
        editor = panel.application.pipeline_service
        preflight = editor.preflight

        def change_during_preflight():
            editor.set_enabled("statistics-before", False)
            return preflight()

        with patch.object(editor, "preflight", change_during_preflight):
            panel.start.click()
            self.until(lambda: panel.resume.isEnabled(), "frozen job did not become available")
        self.assertIn("availability changed", panel.job_message.text())
        self.assertIn("statistics-before (disabled)", panel.job_metadata.text())
        self.assertTrue(panel.job_heading.text().startswith("Queued"))
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_worker_exit_is_visible_and_saved_job_can_start_again(self):
        _, panel = self.open_window(tuple(self.originals))
        self.wait_for_scan(panel, 2)
        panel.destination.setText(str(self.destination))
        self.wait_for_space(panel)
        worker = panel.application.job_worker
        command = worker._command

        def fail_in_subprocess(job_id, run_id):
            args = command(job_id, run_id)
            return [*args[:args.index("-m")], "-c", "raise SystemExit(79)"]

        with patch.object(worker, "_command", fail_in_subprocess):
            panel.start.click()
            self.until(lambda: panel.resume.isEnabled(), "worker exit did not return control")
        self.assertIn("WORKER_EXITED", panel.worker_warning.text())
        self.assertIn("diagnostics are incomplete", panel.worker_warning.text())
        self.assertTrue(panel.job_heading.text().startswith("Queued"))
        panel.refresh.click()
        self.until(lambda: panel.resume.isEnabled(), "saved job did not refresh")
        self.assertIn("WORKER_EXITED", panel.worker_warning.text())
        panel.resume.click()
        self.until(lambda: panel.monitor.close_button.isEnabled(), "restarted job did not finish")
        self.assertIn("2 exported", panel.job_counts.text())

    def test_thumbnail_sizes_fit_both_orientations_and_reuse_one_decode_per_photo(self):
        landscape = self.source / "landscape.png"
        portrait = self.source / "portrait.png"
        Image.new("RGB", (800, 400), "#ab4567").save(landscape)
        Image.new("RGB", (400, 800), "#ab4567").save(portrait)
        _, panel = self.open_window()
        grid = panel.images
        service = panel.application.preview_service
        with patch.object(service, "thumbnail", wraps=service.thumbnail) as reads:
            panel._set_sources((landscape, portrait))
            self.wait_for_scan(panel, 2)
            item = grid.currentItem()
            self.until(lambda: not grid._pending and grid._future is None, "thumbnails not shown")
            self.assertEqual(panel.thumbnail_size.currentText(), "Medium")
            self.assertEqual(grid.item(0).icon().availableSizes()[0].toTuple(), (320, 160))
            self.assertEqual(grid.item(1).icon().availableSizes()[0].toTuple(), (160, 320))
            for name, edge in (("Small", 80), ("Medium", 160), ("Large", 320)):
                panel.thumbnail_size.setCurrentText(name)
                self.qt.processEvents()
                self.assertEqual(grid.iconSize().toTuple(), (edge, edge))
                for row, (w, h) in enumerate(((edge, edge / 2), (edge / 2, edge))):
                    tile = grid.viewport().grab(grid.visualItemRect(grid.item(row))).toImage()
                    # The square photo area is above the filename. Sample through its center.
                    center = tile.width() // 2
                    width = sum(tile.pixelColor(i, center).name() == "#ab4567" for i in range(tile.width()))
                    height = sum(tile.pixelColor(center, j).name() == "#ab4567" for j in range(tile.height()))
                    self.assertAlmostEqual(width / tile.devicePixelRatio(), w, delta=1)
                    self.assertAlmostEqual(height / tile.devicePixelRatio(), h, delta=1)
                self.assertIs(grid.currentItem(), item)
            self.assertEqual(reads.call_count, 2)

    def test_portrait_contact_sheet_uses_narrow_cells_and_accepts_a_rotated_photo(self):
        portrait = self.source / "portrait.png"
        rotated = self.source / "rotated.jpg"
        with Image.new("RGB", (400, 800), "#ab4567") as frame:
            frame.save(portrait)
            orientation = Image.Exif()
            orientation[274] = 6
            frame.save(rotated, exif=orientation)
        _, panel = self.open_window((portrait,))
        self.wait_for_scan(panel, 1)
        grid = panel.images
        self.until(lambda: not grid._pending and grid._future is None, "portrait thumbnail not shown")
        self.assertLess(grid.gridSize().width(), grid.iconSize().width())
        self.assertGreater(grid.gridSize().width(), grid.iconSize().width() // 2)
        panel._set_sources((portrait, rotated))
        self.wait_for_scan(panel, 2)
        self.until(lambda: not grid._pending and grid._future is None, "rotated thumbnail not shown")
        self.assertEqual(grid.item(1).icon().availableSizes()[0].toTuple(), (320, 160))
        self.assertGreaterEqual(grid.gridSize().width(), grid.iconSize().width())

    def test_small_thumbnail_badge_leaves_checkbox_clear_with_large_text(self):
        _, panel = self.open_window((self.source,))
        self.wait_for_scan(panel, 1)
        grid = panel.images
        grid.setFont(QFont("Segoe UI", 14))
        panel.thumbnail_size.setCurrentText("Small")
        self.qt.processEvents()
        check = grid.itemDelegate().check_rect(grid.visualItemRect(grid.item(0)))
        before = grid.viewport().grab(check).toImage()
        grid.toggle_pin(0)
        self.assertEqual(grid.viewport().grab(check).toImage(), before)
        QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=check.center())
        self.assertFalse(grid.choice(0).included)
        self.assertTrue(grid.choice(0).pinned)

    def test_thumbnail_cache_includes_offscreen_photos_and_survives_scrolling(self):
        original = next(iter(self.originals.values()))
        for row in range(12):
            (self.source / f"{row:02d}.jpg").write_bytes(original)
        _, panel = self.open_window()
        grid = panel.images
        grid.setFixedSize(180, 160)
        service = panel.application.preview_service
        decode = service.thumbnail

        def thumbnail(image):
            if image.path.name == "05.jpg":
                raise RetouchingError("THUMBNAIL_FAILED", "Test decode failure")
            return decode(image)

        with patch.object(service, "thumbnail", side_effect=thumbnail) as reads:
            panel._set_sources((self.source,))
            self.wait_for_scan(panel, 13)
            def keys():
                return [grid.item(row).icon().cacheKey() for row in range(grid.count())]
            placeholder = grid._placeholder.cacheKey()
            self.until(lambda: placeholder not in keys(), "offscreen photos were never loaded")
            self.assertGreater(grid.verticalScrollBar().maximum(), 0)
            self.assertCountEqual([call.args[0].path for call in reads.call_args_list], self.source.glob("*.jpg"))
            icons = keys()
            failed = grid.findItems("05.jpg", Qt.MatchFlag.MatchExactly)[0]
            self.assertEqual(failed.icon().cacheKey(), grid._warning.cacheKey())
            self.assertIn("Test decode failure", failed.toolTip())
            for move in (grid.scrollToBottom, grid.scrollToTop):
                move()
                QTest.qWait(100)
                self.assertEqual(keys(), icons)
            self.assertEqual(reads.call_count, 13)

    def test_source_change_during_thumbnail_decode_discards_the_old_result(self):
        window, panel = self.open_window()
        service = panel.application.preview_service
        decode = service.thumbnail
        started, release = Event(), Event()
        first, second = self.originals

        def thumbnail(image):
            if image.path == first:
                started.set()
                if not release.wait(10):
                    raise TimeoutError("Test did not release thumbnail decode")
            return decode(image)

        grid = panel.images
        with patch.object(service, "thumbnail", side_effect=thumbnail) as reads, \
                patch.object(grid, "_thumbnail_icon", wraps=grid._thumbnail_icon) as icons:
            panel._set_sources((first,))
            try:
                self.until(started.is_set, "first decode did not start")
                panel._set_sources((second,))
                self.until(lambda: grid.count() == 1 and grid.item(0).text() == second.name, "source did not change")
            finally:
                release.set()
            self.until(lambda: grid.item(0).icon().cacheKey() != grid._placeholder.cacheKey(), "new icon missing")
            self.assertEqual([call.args[0].path for call in reads.call_args_list], [first, second])
            self.assertEqual(icons.call_count, 1)
            self.close_window(window)
            self.assertEqual(grid.item(0).icon().cacheKey(), grid._placeholder.cacheKey())

    def test_portrait_exposure_dependencies_and_manual_tone_sliders(self):
        window, panel = self.open_window((self.source,))
        self.wait_for_scan(panel, 1)
        editor = panel.application.pipeline_service
        manual = editor.add_operation("core.shadows_highlights", 1).definition.stages[-1]
        auto = editor.add_operation("core.portrait_exposure", 1).definition.stages[-1]
        page = window.pipeline_page
        page._refresh_cards()
        card = page.stage_cards[auto.id]
        card.expand.setChecked(True)
        self.assertIn("Face detection", card.notice.text())
        self.assertIn("person.foreground", card.status_label.text())
        self.assertIn("skin.exposed", card.status_label.text())
        protection = card.parameters["background_protection"]
        self.assertEqual(protection.entry.text(), "90%")
        protection.slider.setValue(100)
        self.assertEqual(editor.status.definition.stages[-1].parameter("background_protection"), 1)
        card.toggle.click()
        self.assertTrue(editor.status.executable)
        card = page.stage_cards[manual.id]
        card.expand.setChecked(True)
        window.resize(790, 590)
        self.qt.processEvents()
        self.assertEqual(page.scroll.horizontalScrollBar().maximum(), 0)
        highlights = card.parameters["highlights"]
        highlights.slider.setValue(59)
        self.assertEqual(editor.status.definition.stages[-2].parameter("highlights"), -41)
        highlights.reset.click()
        self.assertEqual(highlights.value(), 0)
        card.preview.click()
        dialog = panel._stage_preview
        self.until(lambda: dialog.comparison.controls.isEnabled(), "tone preview unavailable")
        dialog._controls["shadows"].entry.setValue(37)
        self.until(lambda: dialog._rendered_parameters and dialog._rendered_parameters["shadows"] == 37,
                   "shadow slider did not refresh the preview")
        dialog.apply.click()
        self.assertEqual(editor.status.definition.stages[-2].parameter("shadows"), 37)
        dialog.close()

    def test_levels_editor_handles_histograms_and_point_pickers(self):
        path = self.source / "colors.png"
        Image.frombytes("RGB", (2, 1), bytes((18, 40, 60, 205, 230, 250))).save(path)
        window, panel = self.open_window((path, self.source / "a.jpg"))
        self.wait_for_scan(panel, 2)
        editor = panel.application.pipeline_service
        stage = editor.add_operation("core.levels", 1).definition.stages[-1]
        page = window.pipeline_page
        page._refresh_cards()
        card = page.stage_cards[stage.id]
        card.expand.setChecked(True)
        panel.images.setCurrentItem(panel.images.findItems(path.name, Qt.MatchFlag.MatchExactly)[0])
        self.until(lambda: sum(card.levels.input_ramp.bins) == 6, "selected thumbnail histogram missing")
        panel.images.clearSelection()
        self.assertFalse(card.levels.input_ramp.bins)
        panel.images.setCurrentItem(panel.images.findItems(path.name, Qt.MatchFlag.MatchExactly)[0])
        self.assertEqual(card.levels.input_ramp.bins[40], 1)

        def drag(ramp, name, fraction):
            y = ramp.height() - 6
            start = QPoint(round(ramp.position(name)), y)
            end = QPoint(round(8 + (ramp.width() - 16) * fraction), y)
            QTest.mousePress(ramp, Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(ramp, end)
            QTest.mouseRelease(ramp, Qt.MouseButton.LeftButton, pos=end)

        drag(card.levels.input_ramp, "gamma", .25)
        self.assertAlmostEqual(editor.status.definition.stages[-1].parameter("gamma"), 2.0, delta=.04)
        self.assertEqual(card.parameters["input_black"].value(), 0)
        card.preview.click()
        dialog = panel._stage_preview
        self.until(lambda: dialog._levels_input is not None, "stage input did not render")
        controls = dialog._controls
        controls["channel"].setValue("Green")
        self.assertEqual(dialog.levels.input_ramp.bins[40], 1)
        self.assertEqual(sum(dialog.levels.input_ramp.bins), 2)
        dialog.levels.pickers["input_black"].click()
        dialog.comparison.before.pixel_picked.emit(0, 0)
        self.assertEqual(controls["input_black"].value(), 40)
        self.assertEqual(controls["input_white"].minimum(), 41)
        dialog.levels.pickers["input_white"].click()
        dialog.comparison.before.pixel_picked.emit(0, 0)
        self.assertTrue(dialog.feedback.isVisible())
        self.assertTrue(dialog.comparison.before.picking)
        dialog.comparison.before.pixel_picked.emit(1, 0)
        self.assertEqual(controls["input_white"].value(), 230)
        self.assertFalse(dialog.comparison.before.picking)
        drag(dialog.levels.output_ramp, "output_white", .15)
        drag(dialog.levels.output_ramp, "output_black", .8)
        self.assertGreater(controls["output_black"].value(), controls["output_white"].value())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Save):
            dialog.close()
            self.until(lambda: panel._stage_preview is None, "edited preview did not close")
        saved = editor.status.definition.stages[-1]
        for name in ("channel", "gamma", "input_black", "input_white", "output_black", "output_white"):
            self.assertEqual(card.parameters[name].value(), saved.parameter(name))
        self.assertEqual(saved.parameter("input_black"), 40)

    def test_thumbnail_workspace_previews_and_live_estimates(self):
        window, panel = self.open_window(tuple(self.originals), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 2)
        self.assertTrue(window.pipeline_page.isVisible())
        self.assertTrue(panel.images.isVisible())
        self.assertTrue(panel.destination.isVisible())
        self.assertTrue(panel.export_toggle.isVisible())
        self.assertFalse(panel.export.isVisible())
        panel.export_toggle.click()
        self.assertTrue(panel.export.isVisible())
        self.assertFalse(panel.destination.text())
        self.assertIsNone(panel.findChild(QPushButton, "viewOriginal"))
        self.assertIsNone(panel.findChild(QPushButton, "previewPipeline"))
        self.assertIn("Estimated temporary space", panel.space.text())
        self.assertIn("MiB", panel.space.text())
        initial = panel.space.text()
        panel.mode.setCurrentIndex(panel.mode.findData("staged"))
        staged = panel.space.text()
        self.assertNotEqual(initial, staged)
        panel.images.item(1).setCheckState(Qt.CheckState.Unchecked)
        self.assertNotEqual(staged, panel.space.text())
        panel.images.setCurrentRow(1)
        item = panel.images.currentItem()
        self.until(lambda: item.icon().cacheKey() != panel.images._placeholder.cacheKey(), "thumbnail not shown")
        self.assertIn("фото.jpg", item.toolTip())

        service = panel.application.preview_service
        picture = service.picture
        release = Event()

        def delayed(*args, **kwargs):
            if not release.wait(10):
                raise TimeoutError("Preview test did not release its request")
            return picture(*args, **kwargs)

        with patch.object(service, "picture", delayed):
            self.double_click_thumbnail(panel)
            self.assertIsNotNone(panel._task)
            panel.images.setCurrentRow(0)
            release.set()
            self.until(lambda: panel._task is None, "obsolete original request did not finish")
            self.assertIsNone(panel._picture_window)

        QTest.keyClick(panel.images, Qt.Key.Key_Return)
        self.until(lambda: panel._picture_window is not None, "original window did not open")
        original = panel._picture_window
        self.assertTrue(original.isWindow())
        self.assertIs(self.qt.activeModalWidget(), original)
        self.assertTrue(original.windowTitle().startswith("Original"))
        view = original.comparison
        self.assertFalse(view.before.pixmap().isNull())
        self.assertFalse(view.controls.isVisible())
        self.assertFalse(view.after.isVisible())
        opened_filename = panel.images.currentItem().text()
        panel.images.setCurrentRow(1)
        with patch.object(QFileDialog, "getExistingDirectory") as choose:
            original.run_pipeline.click()
            self.assertIs(self.qt.activeModalWidget(), original.render_dialog)
            self.assertIs(original.render_dialog.parentWidget(), original)
            bar = original.render_dialog.findChild(QProgressBar)
            self.assertEqual((bar.minimum(), bar.maximum()), (0, 0))
            self.assertFalse(original.run_pipeline.isEnabled())
            self.until(view.controls.isVisible, "pipeline result did not render")
            choose.assert_not_called()
        self.assertIs(self.qt.activeModalWidget(), original)
        self.assertTrue(original.windowTitle().endswith(opened_filename))
        self.assertTrue(original.statistics.isVisible())
        self.assertFalse(view.after.pixmap().isNull())
        self.check_comparison_views(original, original.run_pipeline)
        release.clear()
        with patch.object(service, "picture", delayed):
            original.run_pipeline.click()
            self.assertIs(self.qt.activeModalWidget(), original.render_dialog)
            original.render_dialog.close_preview.click()
            self.assertIsNone(self.qt.activeModalWidget())
            self.assertTrue(view.before.pixmap().isNull())
            self.assertTrue(view.after.pixmap().isNull())
            release.set()
            self.until(lambda: panel._task is None, "closed preview did not finish")
        self.assertIsNone(self.qt.activeModalWidget())
        self.assertIsNone(panel._picture_window)
        self.assertEqual(list(self.destination.iterdir()), [])
        self.assertFalse(saved_job_files(panel.application.job_service.job_folder))

    def test_pipeline_progress_names_active_stage_and_times_each_run(self):
        _, panel = self.open_window((self.source,), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 1)
        self.double_click_thumbnail(panel)
        self.until(lambda: panel._picture_window is not None, "photo preview did not open")
        photo = panel._picture_window
        message = photo.render_dialog.message
        service = panel.application.preview_service
        process_stage = service._process_stage
        release = Event()

        def hold_second_stage(state, stage, *args):
            if stage.id == "statistics-after" and not release.wait(10):
                raise TimeoutError("Test did not release the preview stage")
            return process_stage(state, stage, *args)

        with patch.object(service, "_process_stage", side_effect=hold_second_stage):
            photo.run_pipeline.click()
            try:
                self.assertTrue(message.isVisible())
                self.assertEqual(message.text(), "Preparing preview…\nElapsed: 0:00:00")
                self.until(lambda: message.text().startswith("Stage 2 of 2 · Image statistics (reference)"),
                           "running stage was not shown")
                self.until(lambda: "Elapsed: 0:00:00" not in message.text(), "elapsed clock did not advance")
            finally:
                release.set()
            self.until(photo.run_pipeline.isEnabled, "pipeline preview did not finish")
        photo.run_pipeline.click()
        self.assertEqual(message.text(), "Preparing preview…\nElapsed: 0:00:00")
        self.until(photo.run_pipeline.isEnabled, "second pipeline preview did not finish")

    def test_tile_progress_cancel_retry_and_close_in_stage_and_pipeline_previews(self):
        release = Event()
        calls = []

        class TiledExposure(Exposure):
            def process(self, state):
                for completed in range(4):
                    self.runtime.on_tile_progress(completed, 3)
                    calls.append(completed)
                    if completed == 1 and not release.wait(10):
                        raise TimeoutError("Test did not release this tile")
                return super().process(state)

        window, panel = self.open_window((self.source,))
        self.wait_for_scan(panel, 1)
        editor = panel.application.pipeline_service
        editor.registry.register(replace(EXPOSURE, operation="test.tiled"), TiledExposure)
        stage = window.pipeline_page._command(editor.add_operation, "test.tiled", 1).stages[0].stage
        self.qt.processEvents()
        card = window.pipeline_page.stage_cards[stage.id]
        card.preview.click()
        dialog = panel._stage_preview
        try:
            self.until(lambda: "1/3 tiles" in dialog.status.text(), "missing stage tile count")
            self.assertIn("left", dialog.status.text())
            self.assertEqual((dialog.live_progress.value(), dialog.live_progress.maximum()), (1, 3))
            self.assertFalse(dialog.comparison.before.pixmap().isNull())
            self.assertTrue(dialog.comparison.after.pixmap().isNull())
            self.assertTrue(dialog.pending_title.isVisible())
            self.assertIn("33% complete", dialog.pending_detail.text())
            self.assertTrue(dialog.cancel_preview.isVisible())
            dialog.cancel_preview.click()
            self.assertFalse(dialog.cancel_preview.isEnabled())
            self.assertIn("Stopping", dialog.status.text())
        finally:
            release.set()
        self.until(lambda: dialog._future is None, "stage did not cancel")
        self.assertEqual(calls, [0, 1])
        self.assertIn("canceled", dialog.status.text())
        self.assertFalse(dialog.pending_title.isVisible())
        self.assertTrue(dialog.comparison.after.pixmap().isNull())
        self.assertTrue(dialog.apply_preview.isEnabled())
        dialog.apply_preview.click()
        self.until(lambda: dialog._future is None, "stage did not retry")
        self.assertEqual(calls, [0, 1, 0, 1, 2, 3])
        self.assertFalse(dialog.comparison.after.pixmap().isNull())
        dialog.close()

        self.double_click_thumbnail(panel)
        self.until(lambda: panel._picture_window is not None, "photo did not open")
        photo = panel._picture_window
        modal = photo.render_dialog
        release.clear()
        calls.clear()
        photo.run_pipeline.click()
        try:
            self.until(lambda: "1/3 tiles" in modal.message.text(), "missing pipeline tile count")
            self.assertIn("Stage 1 of 1", modal.message.text())
            self.assertIn("Elapsed", modal.message.text())
            self.assertEqual((modal.bar.value(), modal.bar.maximum()), (1, 3))
            modal.cancel_preview.click()
            self.assertFalse(modal.cancel_preview.isEnabled())
        finally:
            release.set()
        self.until(photo.run_pipeline.isEnabled, "pipeline did not cancel")
        self.assertEqual(calls, [0, 1])
        self.assertIs(self.qt.activeModalWidget(), photo)
        self.assertIn("canceled", photo.feedback.text())
        self.assertFalse(photo.processed)
        photo.run_pipeline.click()
        self.assertTrue(modal.cancel_preview.isEnabled())
        self.until(lambda: photo.processed, "pipeline did not retry")
        photo.close()

        release.clear()
        calls.clear()
        card.preview_pipeline.click()
        dialog = panel._stage_preview
        try:
            self.until(lambda: "1/3 tiles" in dialog.status.text(), "preview in pipeline did not start")
            dialog.close_button.click()
        finally:
            release.set()
        self.until(lambda: panel._stage_preview is None, "stage did not finish closing")
        self.assertEqual(calls, [0, 1])
        self.assertEqual(sum(event["code"] == "PREVIEW_CANCELLED" for event in self.log.records), 3)
        self.assertFalse(any(event["code"] == "STAGE_PROCESS_FAILED" for event in self.log.records))

    def test_preview_zoom_pan_and_overlay_preserve_displayed_detail(self):
        path = self.source / "detail.jpg"
        gradient = Image.linear_gradient("L")
        Image.merge("RGB", (gradient.rotate(90), gradient, gradient)).resize((1200, 800)).save(path)
        window, panel = self.open_window((path,), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 1)
        self.double_click_thumbnail(panel)
        self.until(lambda: panel._picture_window is not None, "source did not open")
        photo = panel._picture_window
        view = photo.comparison

        def samples(pane, *offsets):
            self.qt.processEvents()
            image = pane.grab().toImage()
            middle = image.rect().center()
            return [image.pixelColor(middle + offset * image.devicePixelRatio()).getRgb()[:2] for offset in offsets]

        def check_samples(actual, expected):
            for measured, reference in zip(actual, expected, strict=True):
                for value, target in zip(measured, reference, strict=True):
                    self.assertAlmostEqual(value, target, delta=2)

        def wheel(pane, offset, delta):
            position = pane.rect().center() + offset
            event = QWheelEvent(position, pane.mapToGlobal(position), QPoint(), QPoint(0, delta),
                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                Qt.ScrollPhase.ScrollUpdate, False)
            self.qt.sendEvent(pane, event)

        origin, anchor = QPoint(), QPoint(120, 40)
        offsets = (origin, QPoint(90, 60), QPoint(-80, -40))
        at_fit = samples(view.before, *offsets)
        under_cursor = samples(view.before, anchor)
        wheel(view.before, anchor, 480)
        check_samples(samples(view.before, anchor), under_cursor)
        zoomed = samples(view.before, *offsets)
        self.assertLess(abs(zoomed[1][0] - zoomed[0][0]), abs(at_fit[1][0] - at_fit[0][0]))
        self.assertGreater(abs(zoomed[0][0] - at_fit[0][0]), 6)

        photo.run_pipeline.click()
        self.until(view.controls.isVisible, "pipeline result did not render")
        check_samples(samples(view.before, *offsets), zoomed)
        check_samples(samples(view.after, *offsets), zoomed)
        middle = view.after.rect().center()
        drag = QPoint(70, 50)
        QTest.mousePress(view.after, Qt.MouseButton.LeftButton, pos=middle)
        QTest.mouseMove(view.after, middle + drag)
        QTest.mouseRelease(view.after, Qt.MouseButton.LeftButton, pos=middle + drag)
        check_samples(samples(view.after, drag), [zoomed[0]])
        panned = samples(view.after, *offsets)
        check_samples(samples(view.before, *offsets), panned)
        view.mode.setCurrentIndex(view.OVERLAY)
        QTest.keyPress(photo, Qt.Key.Key_Shift)
        check_samples(samples(view.before, *offsets), panned)
        QTest.keyRelease(photo, Qt.Key.Key_Shift)
        check_samples(samples(view.after, *offsets), panned)
        buttons = {button.text(): button for button in view.zoom_controls.findChildren(QToolButton)}
        previous_scale = view.scale()
        buttons["+"].click()
        self.assertGreater(view.scale(), previous_scale)
        buttons["−"].click()
        check_samples(samples(view.after, *offsets), panned)
        buttons["Fit"].click()
        check_samples(samples(view.after, origin), [at_fit[0]])
        self.assertAlmostEqual(view.scale(), min(view.after.width() / 1200, view.after.height() / 800, 1))
        view.mode.setCurrentIndex(view.SIDE_BY_SIDE)
        buttons["Fit"].click()
        fitted_pair = samples(view.after, *offsets)
        view.mode.setCurrentIndex(view.OVERLAY)
        QTest.keyPress(photo, Qt.Key.Key_Shift)
        check_samples(samples(view.before, *offsets), fitted_pair)
        QTest.keyRelease(photo, Qt.Key.Key_Shift)
        photo.close()

        window.pipeline_page.stage_cards["exposure-reference"].preview_pipeline.click()
        dialog = panel._stage_preview
        view = dialog.comparison
        self.until(lambda: not view.after.pixmap().isNull(), "stage comparison did not render")
        wheel(view.after, anchor, 480)
        stage_detail = samples(view.before, *offsets)
        dialog.findChild(QDoubleSpinBox, "parameter-stops").setValue(1)
        self.until(lambda: samples(view.after, origin)[0][0] > stage_detail[0][0] + 5, "stage did not refresh")
        check_samples(samples(view.before, *offsets), stage_detail)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
            dialog.close()

    def test_preview_100_percent_shows_native_pixels_after_pan_in_overlay(self):
        path = self.source / "grain.jpg"
        size = (2179, 521)
        Image.frombytes("L", size, Random(37).randbytes(size[0] * size[1])).save(path, quality=95)
        with Image.open(path) as jpeg:
            source = jpeg.convert("RGB")
        window, panel = self.open_window((path,), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 1)
        editor = panel.application.pipeline_service
        editor.set_parameter("exposure-reference", "stops", 1)
        editor.set_enabled("exposure-reference", True)
        index = panel._index
        result = panel.application.preview_service.picture(index, index.images[0].image_id, "expected", process=True).result
        expected_result = Image.frombytes("RGB", size, result.rgb)
        self.double_click_thumbnail(panel)
        self.until(lambda: panel._picture_window is not None, "source did not open")
        photo = panel._picture_window

        def actual_size(view):
            button = next(b for b in view.findChildren(QToolButton) if b.text() == "100%")
            center = view.center
            button.click()
            self.assertEqual(view.center, center)
            self.assertAlmostEqual(view.scale() * view.devicePixelRatioF(), 1)

        def check_pixels(pane, expected):
            self.qt.processEvents()
            screen = pane.grab().toImage()
            dpr = screen.devicePixelRatio()
            x, y = int(pane.width() * dpr / 2), int(pane.height() * dpr / 2)
            center = pane.comparison.center
            u, v = int(center.x() * expected.width), int(center.y() * expected.height)
            self.assertEqual([screen.pixelColor(x + dx, y + dy).red() for dy in range(3) for dx in range(9)],
                             [expected.getpixel((u + dx, v + dy))[0] for dy in range(3) for dx in range(9)])

        view = photo.comparison
        actual_size(view)
        check_pixels(view.before, source)
        middle = view.before.rect().center()
        QTest.mousePress(view.before, Qt.MouseButton.LeftButton, pos=middle)
        QTest.mouseMove(view.before, middle + QPoint(93, 26))
        QTest.mouseRelease(view.before, Qt.MouseButton.LeftButton, pos=middle + QPoint(93, 26))
        center = view.center
        self.assertLess(center.x(), .5)
        photo.run_pipeline.click()
        self.until(view.controls.isVisible, "pipeline result did not render")
        check_pixels(view.before, source)
        check_pixels(view.after, expected_result)
        view.mode.setCurrentIndex(view.OVERLAY)
        QTest.keyPress(photo, Qt.Key.Key_Shift)
        check_pixels(view.before, source)
        QTest.keyRelease(photo, Qt.Key.Key_Shift)
        check_pixels(view.after, expected_result)
        self.assertEqual(view.center, center)
        photo.close()
        self.assertTrue(view.before._native.isNull() and view.after._native.isNull())

        card = window.pipeline_page.stage_cards["exposure-reference"]
        for action in (card.preview, card.preview_pipeline):
            action.click()
            dialog = panel._stage_preview
            view = dialog.comparison
            self.until(view.zoom_controls.isEnabled, "stage comparison did not render")
            actual_size(view)
            check_pixels(view.before, source)
            check_pixels(view.after, expected_result)
            dialog.close()

    def test_neutral_picker_saves_fixed_white_balance_and_missing_detector_card(self):
        from retouching_tool.operations.face_detection import DESCRIPTOR, MODEL

        window, panel = self.open_window(tuple(self.originals))
        self.wait_for_scan(panel, 2)
        editor = panel.application.pipeline_service
        page = window.pipeline_page
        page._command(editor.add_operation, "core.white_balance", 1)
        wb = editor.status.stages[-1].stage
        self.until(lambda: wb.id in page.stage_cards, "white balance card did not appear")
        panel.images.setCurrentRow(0)
        self.double_click_thumbnail(panel)
        self.until(lambda: panel._picture_window is not None, "source preview did not open")
        photo = panel._picture_window
        photo.run_pipeline.click()
        self.until(photo.warning_panel.isVisible, "pipeline warning missing")
        self.assertIn("Insufficient consistent neutrals", photo.warning_text.text())
        photo.edit_warning.click()
        dialog = panel._stage_preview
        self.until(dialog.pick_neutral.isEnabled, "no white balance input")
        self.assertFalse(dialog._controls["red_stops"].isEnabled())
        self.assertFalse(page.stage_cards[wb.id].parameters["blue_stops"].isEnabled())
        self.assertIn("Insufficient consistent neutrals", dialog.feedback.text())
        dialog.comparison.actual_size()
        self.qt.processEvents()
        pane = dialog.comparison.before
        dialog.comparison.mode.setCurrentIndex(dialog.comparison.OVERLAY)
        dialog.pick_neutral.click()
        self.qt.processEvents()
        self.assertTrue(pane.isVisible())
        self.assertFalse(dialog.comparison.after.isVisible())
        QTest.mouseClick(pane, Qt.MouseButton.LeftButton, pos=pane.rect().center())
        self.until(lambda: dialog._submitted[0]["mode"] == "Fixed" and dialog._future is None,
                   "the sampled correction did not render")
        self.assertTrue(dialog.comparison.after.isVisible())
        self.assertEqual(dialog.comparison.mode.currentIndex(), dialog.comparison.OVERLAY)
        self.assertAlmostEqual(dialog.comparison.scale() * dialog.devicePixelRatioF(), 1)
        self.assertTrue(dialog._controls["red_stops"].isEnabled())
        self.assertLess(dialog._draft["red_stops"], 0)
        self.assertGreater(dialog._draft["blue_stops"], 0)
        self.assertEqual(editor.status.stages[-1].stage.parameter("mode"), "Automatic")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Save):
            dialog.close_button.click()
        self.assertEqual(editor.status.stages[-1].stage.parameter("mode"), "Fixed")
        # This test workspace has no model files. Verify the actual detector card and model link.
        stage = page._command(editor.add_operation, DESCRIPTOR.operation, 1, model_ref=MODEL.ref).stages[-1].stage
        self.until(lambda: stage.id in page.stage_cards, "face detector card did not appear")
        card = page.stage_cards[stage.id]
        self.assertFalse(card.toggle.isEnabled())
        self.assertIn(str(editor.checkpoints / MODEL.files[0].relative_path), card.status_label.text())
        self.assertEqual(card.model_page, MODEL.publisher_url)

    def test_standalone_preview_offers_explicit_scope_change_or_shows_producer(self):
        from retouching_tool.operations.reference import LUMINANCE
        from retouching_tool.pipeline.definition import OperationDescriptor
        from test_preview import ContextConsumer
        w, panel = self.open_window((self.source,), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 1)
        editor = panel.application.pipeline_service
        editor.registry.register(OperationDescriptor("test.consumer", 1, "Measurements", requires=(LUMINANCE,)),
                                 ContextConsumer)
        stage = editor.add_operation("test.consumer", 1).stages[-1].stage
        w.pipeline_page._refresh_cards()
        card = w.pipeline_page.stage_cards[stage.id]
        execute = QMessageBox.exec
        def choose(text):
            def respond(dialog):
                button = next(b for b in dialog.buttons() if b.text() == text)
                QTimer.singleShot(0, button.click)
                return execute(dialog)
            return patch.object(QMessageBox, "exec", respond)
        with choose("Cancel"):
            card.preview.click()
        self.assertIsNone(panel._stage_preview)
        with choose("Preview in pipeline"):
            card.preview.click()
        dialog = panel._stage_preview
        self.until(lambda: dialog._future is None, "the requested scope was not rendered")
        self.assertTrue(dialog.through_stage)
        self.assertFalse(dialog.comparison.after.pixmap().isNull())
        dialog.close()
        editor.set_enabled("statistics-after", False)
        editor.set_enabled("statistics-before", False)
        w.pipeline_page._refresh_cards()
        with choose("Show operation"):
            card.preview.click()
        self.assertIsNone(panel._stage_preview)
        self.assertTrue(w.pipeline_page.stage_cards["statistics-after"].expand.isChecked())

    def test_pinned_sample_reuses_draft_applies_once_and_returns_to_original_detail(self):
        extra = self.source / "extras.jpg"
        Image.new("RGB", (43, 30), (82, 74, 61)).save(extra)
        window, panel = self.open_window((*self.originals, extra), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 3)
        editor = panel.application.pipeline_service
        editor.set_enabled("exposure-reference", True)
        window.pipeline_page._refresh_cards()
        grid = panel.images
        grid.toggle_pin(0)
        grid.toggle_pin(2)
        grid.toggle_check(2)
        self.double_click_thumbnail(panel)
        self.until(lambda: panel._picture_window is not None, "preview did not open")
        initial = panel._picture_window
        initial.run_pipeline.click()
        self.until(lambda: initial.processed, "missing pipeline result")
        initial.comparison.mode.setCurrentIndex(1)
        initial.comparison.zoom(2)
        initial.comparison.pan(QPoint(2, 1))
        view = initial.comparison.view_state()
        initial.operations.menu().actions()[1].trigger()
        dialog = panel._stage_preview
        self.assertIsNotNone(dialog)
        self.until(lambda: dialog._future is None, "initial sample failed")
        self.assertEqual(dialog.photos.sample.currentText(), "Pinned")
        self.assertEqual(dialog.comparison.view_state(), view)
        dialog._controls["stops"].setValue(.75)
        self.until(lambda: dialog._rendered_parameters["stops"] == .75, "draft failed")
        previous = panel._stage_comparison
        dialog.next.click()
        self.assertFalse(dialog.photos.isEnabled())
        self.assertFalse(dialog.photos.position.isEnabled())
        self.until(lambda: dialog._future is None, "second sample failed")
        self.assertEqual(dialog.photo_id, panel._index.images[2].image_id)
        self.assertFalse(dialog.photos.included.isChecked())
        self.assertIsNone(previous._baseline)
        self.assertIsNone(previous._blended)
        self.assertEqual(dialog.comparison.view_state(), view)
        self.assertIn("2 viewed", dialog.scope_note.text())
        panel._fill_sample_menu()
        self.assertTrue(all("Current settings" in action.text() for action in dialog.photos.position.menu().actions()))
        self.assertEqual(dialog._draft["stops"], .75)
        self.assertEqual(editor.status.definition.stages[1].parameter("stops"), 0)
        dialog.revert.click()
        self.until(lambda: dialog._future is None, "revert failed")
        self.assertEqual(dialog._draft["stops"], 0)
        self.assertEqual(dialog.sample_status(panel._index.images[0].image_id), "Earlier settings")
        dialog._controls["stops"].setValue(.5)
        self.until(lambda: dialog._rendered_parameters["stops"] == .5, "fresh draft failed")
        dialog.apply.click()
        self.assertFalse(dialog.apply.isEnabled())
        self.assertEqual(editor.status.definition.stages[1].parameter("stops"), .5)
        with patch.object(QMessageBox, "question") as question:
            dialog.close()
            question.assert_not_called()
        self.until(lambda: panel._picture_window and panel._picture_window.processed, "comparison did not return")
        current = panel._picture_window
        self.assertEqual(current.comparison.view_state(), view)
        self.assertEqual(grid.currentRow(), 0)
        QTest.keyClick(current, Qt.Key.Key_I)
        self.assertFalse(grid.choice(0).included)
        QTest.keyClick(current, Qt.Key.Key_Right)
        self.until(lambda: grid.currentRow() == 1, "keyboard navigation did not advance")
        current.close()
        window.pipeline_page.undo.click()
        self.assertEqual(editor.status.definition.stages[1].parameter("stops"), 0)
        self.qt.processEvents()
        window.pipeline_page.redo.click()
        self.assertEqual(editor.status.definition.stages[1].parameter("stops"), .5)

    def test_modal_stage_comparison_uses_selection_and_saves_or_discards_draft(self):
        window, panel = self.open_window(tuple(self.originals), pipeline=ROOT / "examples/pipelines/reference.json")
        self.wait_for_scan(panel, 2)
        exposure = window.pipeline_page.stage_cards["exposure-reference"]
        editor = panel.application.pipeline_service
        data = editor.status.definition.to_json()
        data["stages"].insert(0, dict(data["stages"][1], id="upstream", enabled=True, parameters={"stops": 1}))
        window.pipeline_page._command(editor.load_data, data)
        self.qt.processEvents()
        self.assertFalse(exposure.toggle.isChecked())
        panel.images.clearSelection()
        self.assertFalse(exposure.preview.isEnabled())
        self.assertFalse(exposure.preview_pipeline.isEnabled())
        thumbnail = panel.images.item(1)
        thumbnail.setCheckState(Qt.CheckState.Unchecked)
        panel.images.scrollToItem(thumbnail)
        QTest.mouseClick(panel.images.viewport(), Qt.MouseButton.LeftButton,
                         pos=panel.images.visualItemRect(thumbnail).center())
        self.assertEqual(panel.images.selectedItems(), [thumbnail])
        self.assertFalse(panel.destination.text())
        self.assertTrue(exposure.preview.isEnabled())
        self.assertTrue(exposure.preview_pipeline.isEnabled())
        persisted = editor.state.read()["pipeline"]

        def red(picture):
            rendered = picture.pixmap()
            return rendered.toImage().pixelColor(0, 0).red() if not rendered.isNull() else 0

        preview_service = panel.application.preview_service
        start_comparison = preview_service.stage_comparison

        def capture_comparison(*args, **kwargs):
            comparisons.append(start_comparison(*args, **kwargs))
            return comparisons[-1]

        comparisons = []
        with (patch.object(QFileDialog, "getExistingDirectory") as choose,
              patch.object(preview_service, "stage_comparison", side_effect=capture_comparison)):
            exposure.preview.click()
            choose.assert_not_called()
        self.assertFalse(panel.destination.text())
        operation = panel._stage_preview
        self.assertIs(self.qt.activeModalWidget(), operation)
        self.assertEqual(operation.windowModality(), Qt.WindowModality.WindowModal)
        self.assertIn("фото.jpg", operation.windowTitle())
        self.until(lambda: red(operation.comparison.after) > 0, "stage preview did not render")
        self.assertIsNotNone(comparisons[0]._baseline)
        source = red(operation.comparison.before)
        self.assertEqual(source, red(operation.comparison.after))
        operation.preview_mode.setCurrentText("Pixel difference")
        self.until(lambda: "Pixel difference" in operation.comparison.result_label.text(),
                   "pixel difference did not render")
        self.assertEqual(red(operation.comparison.after), 0)
        operation.preview_mode.setCurrentText("Stage result")
        self.until(lambda: red(operation.comparison.after) == source, "stage result did not return")
        self.check_comparison_views(operation, operation.findChild(QDoubleSpinBox, "parameter-stops"))
        operation.findChild(QDoubleSpinBox, "parameter-stops").setValue(1)
        self.until(lambda: red(operation.comparison.after) > source, "exposure did not refresh automatically")
        self.assertEqual(editor.status.definition.stages[2].parameter("stops"), 0)
        self.assertEqual(editor.state.read()["pipeline"], persisted)

        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as prompt:
            self.assertFalse(operation.close())
            prompt.assert_called_once()
            self.assertTrue(operation.isVisible())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
            operation.close_button.click()
        self.assertIsNone(panel._stage_preview)
        self.assertIsNone(comparisons[0]._baseline)
        self.assertTrue(operation.comparison.before.pixmap().isNull())
        self.assertTrue(operation.comparison.after.pixmap().isNull())
        self.assertEqual(editor.state.read()["pipeline"], persisted)

        with patch.object(QFileDialog, "getExistingDirectory") as choose:
            exposure.preview_pipeline.click()
            choose.assert_not_called()
        cumulative = panel._stage_preview
        self.until(lambda: red(cumulative.comparison.after) > 0, "stage prefix did not render")
        baseline = red(cumulative.comparison.before)
        self.check_comparison_views(cumulative, cumulative.close_button)
        self.assertGreater(baseline, source)
        self.assertEqual(baseline, red(cumulative.comparison.after))
        cumulative.findChild(QDoubleSpinBox, "parameter-stops").setValue(1)
        self.until(lambda: red(cumulative.comparison.after) > baseline, "stage prefix did not refresh")
        self.assertEqual(red(cumulative.comparison.before), baseline)
        full_effect = red(cumulative.comparison.after)
        cumulative.findChild(QSlider, "blendSlider").setValue(50)
        self.until(lambda: baseline < red(cumulative.comparison.after) < full_effect, "blended preview did not refresh")
        mode = cumulative.findChild(QComboBox, "parameter-blend_mode")
        self.assertEqual(mode.currentText(), "Normal")
        mode.setCurrentText("Darken")
        self.until(lambda: red(cumulative.comparison.after) == baseline, "Darken did not refresh")
        self.assertEqual(red(cumulative.comparison.before), baseline)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Save):
            with patch("retouching_tool.application.state.atomic_json", side_effect=OSError("fixture write failure")):
                cumulative.close_button.click()
            self.assertTrue(cumulative.isVisible())
            self.assertIn("PIPELINE_WRITE_FAILED", cumulative.feedback.text())
            self.assertEqual(editor.state.read()["pipeline"], persisted)
            failure = next(event for event in self.log.records if event["code"] == "PIPELINE_COMMAND_FAILED")
            self.assertEqual(failure["stage_instance_id"], "exposure-reference")
            self.assertEqual(failure["image_id"], panel._index.images[1].image_id)
            self.assertIn("fixture write failure", failure["exception"])
            cumulative.close_button.click()
        self.assertIsNone(panel._stage_preview)
        self.assertFalse(exposure.toggle.isChecked())
        self.assertEqual(exposure.parameters["stops"].value(), 1)
        payload = editor.state.read()["pipeline"]
        self.assertEqual(payload["stages"][2]["parameters"], {"stops": 1, "blend": .5, "blend_mode": "darken"})
        self.assertEqual(exposure.parameters["blend_mode"].currentText(), "Darken")
        self.assertEqual(payload["stages"][0]["parameters"], {"stops": 1})
        self.assertEqual(list(self.destination.iterdir()), [])
        self.assertFalse(saved_job_files(panel.application.job_service.job_folder))

    def test_window_sizes_restore_independently_on_next_launch(self):
        sizes = {}
        def check_size(widget, name, width, height, first):
            if first:
                widget.resize(width, height)
                self.qt.processEvents()
                sizes[name] = widget.size()
            else:
                self.assertEqual(widget.size(), sizes[name], name)

        for first in (True, False):
            window, panel = (self.open_window(tuple(self.originals), pipeline=ROOT / "examples/pipelines/reference.json")
                             if first else self.open_window())
            self.wait_for_scan(panel, 2)
            check_size(window, "main", 790, 693, first)
            self.double_click_thumbnail(panel)
            self.until(lambda: panel._picture_window is not None, "photo preview did not open")
            check_size(panel._picture_window, "photo_preview", 702, 451, first)
            panel._picture_window.close()
            window.pipeline_page.stage_cards["exposure-reference"].preview.click()
            dialog = panel._stage_preview
            self.until(lambda: dialog._future is None, "stage preview did not finish")
            check_size(dialog, "stage_preview", 736, 511, first)
            dialog.close()
            panel.monitor.open()
            check_size(panel.monitor, "processing", 749, 432, first)
            self.close_window(window)
        contents = json.loads((self.root / "state.json").read_bytes())
        self.assertEqual(set(contents["windows"]), set(sizes))
        self.assertEqual(contents["sources"], list(map(str, self.originals)))
        self.assertEqual(contents["pipeline"]["name"], window.batch_panel.application.pipeline_service.status.definition.name)
        self.assertFalse((self.root / ".state").exists())

    def test_invalid_window_size_falls_back_and_maximized_main_restores(self):
        config = self.root / "state.json"
        config.write_text(json.dumps({"schema_version": 1, "windows": {"main": [0, -1]}}), encoding="utf-8")
        window, panel = self.open_window()
        self.assertIn("WINDOW_SIZE_RESTORE_FAILED", {event["code"] for event in self.log.records})
        window.resize(760, 591)
        self.qt.processEvents()
        normal = window.size()
        window.showMaximized()
        self.qt.processEvents()
        self.close_window(window)
        saved = json.loads(config.read_bytes())["windows"]["main"]
        self.assertEqual(saved, {"width": normal.width(), "height": normal.height(), "maximized": True})
        reopened, _ = self.open_window()
        self.assertTrue(reopened.isMaximized())

    def test_resize_consent_is_local_to_each_preview_and_job(self):
        from retouching_tool.errors import ResizeApprovalRequired

        window, panel = self.open_window((self.source,))
        self.wait_for_scan(panel, 1)
        editor = panel.application.pipeline_service
        descriptor = replace(EXPOSURE, operation="test.manual_resize",
                             parameters=(replace(EXPOSURE.parameters[0], preview_on_change=False),))
        editor.registry.register(descriptor, Exposure)
        stage = window.pipeline_page._command(editor.add_operation, descriptor.operation, 1).stages[0].stage
        self.qt.processEvents()
        preview = panel.application.preview_service
        picture = preview.picture
        approvals = []

        def render(*args, **kwargs):
            if not kwargs.get("process") and kwargs.get("stage_id") is None:
                return picture(*args, **kwargs)
            approvals.append(kwargs["resize_approvals"])
            if stage.id not in approvals[-1]:
                raise ResizeApprovalRequired(stage.id, "Approve the test resize?")
            return picture(*args, **kwargs)

        def approve_resize(parent, *args):
            self.assertIs(self.qt.activeModalWidget(), parent)
            self.assertFalse(parent.render_dialog.isVisible())
            return QMessageBox.StandardButton.Yes

        with patch.object(preview, "picture", side_effect=render), patch.object(
                QMessageBox, "question", side_effect=approve_resize):
            window.pipeline_page.stage_cards[stage.id].preview.click()
            dialog = panel._stage_preview
            self.assertIs(self.qt.activeModalWidget(), dialog.render_dialog)
            self.until(lambda: not dialog.comparison.after.pixmap().isNull(), "stage resize was not retried")
            dialog.close()
            self.double_click_thumbnail(panel)
            self.until(lambda: panel._picture_window is not None, "photo preview did not open")
            photo = panel._picture_window
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
                photo.run_pipeline.click()
                self.until(photo.run_pipeline.isEnabled, "declined resize kept the preview busy")
                self.assertIs(self.qt.activeModalWidget(), photo)
                self.assertIn("Approve the test resize?", photo.feedback.text())
                self.assertFalse(photo.comparison.after.isVisible())
            with patch.object(photo.render_dialog, "open", wraps=photo.render_dialog.open) as show_progress:
                photo.run_pipeline.click()
                self.until(lambda: photo.comparison.after.isVisible(), "pipeline resize was not retried")
                self.assertEqual(show_progress.call_count, 2)
            self.assertIs(self.qt.activeModalWidget(), photo)
            photo.close()
        self.assertEqual(approvals, [(), (stage.id,), (), (), (stage.id,)])

        panel.destination.setText(str(self.destination))
        self.wait_for_space(panel)
        with patch.object(panel.application.job_service, "create_current", side_effect=ResizeApprovalRequired(stage.id, "Resize?")), patch.object(
                QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as prompt:
            panel.start.click()
            self.until(lambda: panel._task is None, "resize request did not finish")
            prompt.assert_called_once()
        self.assertFalse(saved_job_files(panel.application.job_service.job_folder))

    def test_stage_preview_applies_manual_settings_explicitly_and_drops_stale_results(self):
        window, panel = self.open_window((self.source,))
        self.wait_for_scan(panel, 1)
        panel.destination.setText(str(self.destination))
        editor = panel.application.pipeline_service
        descriptor = replace(EXPOSURE, operation="test.preview_settings",
                             parameters=EXPOSURE.parameters + (Parameter("manual", "Manual value", 0, 0, 3),))

        def combined_exposure(stage):
            stops = stage.parameter("stops") + stage.parameter("manual")
            return Exposure(replace(stage, parameters=(("stops", stops),)))

        editor.registry.register(descriptor, combined_exposure)
        stage = window.pipeline_page._command(editor.add_operation, descriptor.operation, 1).stages[0].stage
        self.qt.processEvents()
        service = panel.application.preview_service
        picture = service.picture
        started, release = Event(), Event()
        requests = []

        def render(*args, **kwargs):
            parameters = kwargs["parameters"]
            requests.append(parameters)
            if parameters["stops"] == 1:
                started.set()
                release.wait(10)
            return picture(*args, **kwargs)

        with patch.object(service, "picture", side_effect=render):
            window.pipeline_page.stage_cards[stage.id].preview.click()
            dialog = panel._stage_preview
            self.assertIs(self.qt.activeModalWidget(), dialog.render_dialog)
            modal_bar = dialog.render_dialog.findChild(QProgressBar)
            self.assertEqual((modal_bar.minimum(), modal_bar.maximum()), (0, 0))
            view = dialog.comparison
            self.until(lambda: not view.after.pixmap().isNull(), "initial preview did not render")
            live = dialog.findChild(QDoubleSpinBox, "parameter-stops")

            def layout_rects():
                return [widget.geometry() for widget in
                        (view.before, view.after, live, dialog.live_progress, dialog.apply_preview, dialog.close_button)]

            idle_rects = layout_rects()
            self.assertIs(self.qt.activeModalWidget(), dialog)
            self.assertTrue(dialog.live_progress.isVisible())
            self.assertGreater(dialog.live_progress.maximum(), 0)
            with patch.object(view.after, "show_pixels", wraps=view.after.show_pixels) as paint:
                dialog.findChild(QDoubleSpinBox, "parameter-manual").setValue(2)
                self.assertTrue(dialog.apply_preview.isEnabled())
                live.setValue(1)
                try:
                    self.until(started.is_set, "first live preview did not start")
                    self.assertTrue(dialog.live_progress.isVisible())
                    self.assertEqual(dialog.live_progress.maximum(), 0)
                    self.assertIs(self.qt.activeModalWidget(), dialog)
                    self.assertEqual(layout_rects(), idle_rects)
                    self.assertEqual(requests, [{"stops": stops, "manual": 0, "blend": 1, "blend_mode": "normal"}
                                                for stops in (0, 1)])
                    live.setValue(2)
                finally:
                    release.set()
                self.until(lambda: len(requests) == 3 and dialog._future is None, "latest live preview did not render")
                self.assertEqual(requests[-1], {"stops": 2, "manual": 0, "blend": 1, "blend_mode": "normal"})
                paint.assert_called_once()
            live_red = view.after.pixmap().toImage().pixelColor(0, 0).red()
            dialog.apply_preview.click()
            self.assertIs(self.qt.activeModalWidget(), dialog.render_dialog)
            self.assertEqual(layout_rects(), idle_rects)
            self.until(lambda: len(requests) == 4 and dialog._future is None, "manual preview did not render")
            self.assertIs(self.qt.activeModalWidget(), dialog)
            self.assertTrue(dialog.live_progress.isVisible())
            self.assertGreater(dialog.live_progress.maximum(), 0)
            self.assertEqual(layout_rects(), idle_rects)
            self.assertEqual(requests[-1], {"stops": 2, "manual": 2, "blend": 1, "blend_mode": "normal"})
            self.assertGreater(view.after.pixmap().toImage().pixelColor(0, 0).red(), live_red)
            dialog.findChild(QDoubleSpinBox, "parameter-manual").setValue(1)
            dialog.apply_preview.click()
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard) as prompt:
                dialog.render_dialog.close_preview.click()
                self.assertFalse(dialog.render_dialog.close_preview.isEnabled())
                self.assertTrue(dialog.render_dialog.isVisible())
                prompt.assert_not_called()
                self.until(lambda: panel._stage_preview is None, "stage preview did not finish closing")
                prompt.assert_called_once()
