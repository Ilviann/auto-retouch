"""Operation discovery and insertion, without a GUI or any inference runtime."""

from dataclasses import replace
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from retouching_tool.application.operation_browser import (
    BrowserPreferences, RECENT_LIMIT, TASKS, operation_entries, search_operations,
)
from retouching_tool.application.pipeline_service import PipelineService
from retouching_tool.application.service import ApplicationService
from retouching_tool.cli import LaunchOptions
from retouching_tool.config import load_config
from retouching_tool.diagnostics.service import Diagnostics
from retouching_tool.errors import RetouchingError
from retouching_tool.json_io import read_json
from retouching_tool.pipeline.assets import ModelCatalog
from retouching_tool.pipeline.definition import ContextChoiceParameter, ContextSpec, OperationDescriptor


ROOT = Path(__file__).resolve().parents[1]


class OperationBrowserTests(unittest.TestCase):
    def setUp(self):
        work = ROOT / ".test-work"
        work.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=work, prefix="browser ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = Diagnostics(self.root / "logs", console=io.StringIO())
        self.addCleanup(self.log.close)
        self.editor = PipelineService(self.root / "models", "directml", self.log,
                                      pytorch_backend="cpu", autosave=self.root / "state.json")
        self.entries = operation_entries(self.editor.registry.descriptors())
        self.by_name = {item.descriptor.operation: item for item in self.entries}

    def fixtures(self, *entries):
        manifests = []
        for entry in entries:
            model = self.editor.catalog.manifest(entry.model_ref)
            files = []
            for item in model.files:
                path = self.editor.checkpoints / item.relative_path
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"fixture")
                files.append(replace(item, sha256=hashlib.sha256(b"fixture").hexdigest(), size_bytes=7))
            manifests.append(replace(model, files=tuple(files)))
        self.editor.catalog = ModelCatalog(manifests)

    def add(self, entry, *, inputs=(), **where):
        return self.editor.add_operation(entry.descriptor.operation, entry.descriptor.version, model_ref=entry.model_ref,
                                         prerequisites=tuple(e.key for e in inputs), **where)

    def test_registered_catalog_has_tasks_and_searchable_effects(self):
        self.assertNotIn("retouch.alibaba_skin", self.by_name)
        self.assertEqual(len({entry.key for entry in self.entries}), len(self.entries))
        for entry in self.entries:
            self.assertIn(entry.task, TASKS)
            self.assertNotEqual(entry.task, "Other", entry.descriptor.title)
            self.assertTrue(entry.summary)
            self.assertEqual(search_operations(self.entries, entry.descriptor.title)[0], entry)
            if entry.model_ref:
                self.assertIn(entry, search_operations(self.entries, entry.model_ref))
        fallback, = operation_entries([OperationDescriptor("new", 1, "New", description="Find highlights")])
        self.assertEqual(fallback.task, "Other")
        self.assertEqual(search_operations([fallback], "highlights"), (fallback,))
        self.assertEqual(search_operations(self.entries, "  "), self.entries)
        for phrase in ("no possible result", "float32", "+++"):
            self.assertEqual(search_operations(self.entries, phrase), ())

    def test_photographer_language_and_model_names(self):
        for query, operation in (
            ("oily forehead", "retouch.skin_shine_reduction"),
            ("remove glare", "retouch.skin_shine_reduction"),
            ("how do I remove glare from my forehead", "retouch.skin_shine_reduction"),
            ("hotspots", "retouch.skin_shine_reduction"),
            ("shiny skin", "retouch.skin_shine_reduction"),
            ("spots", "retouch.alibaba_blemish_cleanup"),
            ("dark faces", "core.portrait_exposure"),
            ("backlit", "core.portrait_exposure"),
            ("  SHARPEN ", "core.high_pass"),
            ("high-pass", "core.high_pass"),
            ("fix camera shake", "core.deblur_wiener"),
            ("my photos are blurry", "core.deblur_wiener"),
            ("motion detection", "analysis.motion_blur"),
            ("masks", "analysis.exposed_skin"),
            ("soft focus", "core.deblur_richardson_lucy"),
            ("richardson lucy", "core.deblur_richardson_lucy"),
            ("faceMesh", "analysis.protect_facial_features"),
            ("CSRNet", "retouch.auto_color_grade"),
            ("selfieMulticlass", "analysis.exposed_skin"),
            ("colour cast", "core.white_balance"),
        ):
            with self.subTest(query=query):
                self.assertIn(self.by_name[operation], search_operations(self.entries, query))

    def test_add_multiple_required_inputs_before_stage_is_one_persisted_edit(self):
        editor = self.editor
        last = self.add(self.by_name["core.levels"]).definition.stages[-1]
        portrait = self.by_name["core.portrait_exposure"]
        face, person, mask = (self.by_name[name] for name in
                              ("analysis.face_detection", "analysis.person_foreground", "analysis.exposed_skin"))
        self.fixtures(face, person, mask)
        first = self.add(face, before=last.id).definition.stages[0]
        snapshot = editor.status.definition
        plan = editor.browser_status(before=last.id)[portrait.key].plan
        self.assertEqual(plan.prerequisites, (person, mask))
        added = self.add(portrait, inputs=plan.prerequisites, before=last.id)
        self.assertTrue(added.executable)
        self.assertEqual([s.stage.operation for s in added.stages],
                         [first.operation, person.key[0], mask.key[0], portrait.key[0], last.operation])
        self.assertEqual(snapshot.stages, (first, last))
        self.assertEqual(read_json(editor.autosave)["pipeline"], added.definition.to_json())
        self.assertEqual(editor.undo().definition, snapshot)
        self.assertEqual(editor.redo().definition, added.definition)
        self.assertEqual(editor.browser_status()[portrait.key].plan.missing, ())
        self.assertEqual(editor.browser_status(before=first.id)[portrait.key].plan.existing.stage_id, first.id)

    def test_prerequisites_exclude_optional_and_direct_to_misplaced_or_disabled_instances(self):
        editor = self.editor
        shine, mask = self.by_name["retouch.skin_shine_reduction"], self.by_name["analysis.exposed_skin"]
        self.fixtures(mask)
        plan = editor.browser_status()[shine.key].plan
        self.assertEqual(plan.prerequisites, (mask,))
        self.assertIn("protection", plan.warning)
        stage = self.add(shine).definition.stages[0]
        self.assertFalse(editor.status.executable)
        late = self.add(mask, after=stage.id).definition.stages[1]
        self.assertFalse(editor.status.executable)
        for enabled in (True, False):
            editor.set_enabled(late.id, enabled)
            blocked = editor.browser_status(before=stage.id)[shine.key].plan
            self.assertEqual(blocked.existing.stage_id, late.id)
            self.assertIn("Move" if enabled else "Move and enable", blocked.fix)
            self.assertFalse(blocked.prerequisites)
        self.assertEqual(editor.browser_status()[shine.key].plan.existing.stage_id, late.id)
        with self.assertRaises(RetouchingError) as changed:
            self.add(shine, inputs=plan.prerequisites)
        self.assertEqual(changed.exception.code, "STAGE_INPUTS_CHANGED")
        self.assertEqual(len(editor.status.stages), 2)
        editor.remove(late.id)
        self.assertTrue(self.add(mask, before=stage.id).executable)
        self.assertEqual(len(editor.status.stages), 2)
        self.assertIn("Whole image", editor.browser_status()[self.by_name["retouch.alibaba_blemish_cleanup"].key].plan.target)

    def test_unavailable_group_member_remains_off_after_recovery(self):
        editor = self.editor
        mask, shine = self.by_name["analysis.exposed_skin"], self.by_name["retouch.skin_shine_reduction"]
        self.assertIn("Missing files", editor.browser_status()[mask.key].issue)
        added = self.add(shine, inputs=(mask,))
        self.assertEqual([s.state for s in added.stages], ["unavailable", "blocked"])
        self.assertFalse(added.stages[0].stage.enabled)
        self.assertTrue(any(event["code"] == "STAGE_ASSET_UNAVAILABLE" for event in self.log.records))
        self.fixtures(mask)
        restored = editor.recheck()
        self.assertEqual([s.state for s in restored.stages], ["skipped", "blocked"])
        self.assertTrue(editor.set_enabled(restored.stages[0].stage.id, True).executable)

    def test_chain_conditional_default_and_ambiguous_producers(self):
        first, second = ContextSpec("test.first"), ContextSpec("test.second")
        parameter = ContextChoiceParameter("option", "Option", "Auto", ("Auto", "Manual"),
                                           requirements=(("Auto", second),))
        descriptors = (
            OperationDescriptor("first", 1, "First", provides=(first,)),
            OperationDescriptor("second", 1, "Second", requires=(first,), provides=(second,)),
            OperationDescriptor("third", 1, "Third", parameters=(parameter,), requires=(first,)),
        )
        for desc in descriptors:
            self.editor.registry.register(desc, None)
        *inputs, target = operation_entries(descriptors)
        plan = self.editor.browser_status()[target.key].plan
        self.assertEqual(list(plan.prerequisites), inputs)
        self.assertTrue(self.add(target, inputs=plan.prerequisites).executable)
        self.editor.undo()
        self.editor.registry.register(replace(descriptors[0], version=2), None)
        ambiguous = self.editor.browser_status()[target.key].plan
        self.assertTrue(ambiguous.missing)
        self.assertFalse(ambiguous.prerequisites)

    def test_planner_rejects_cycles_context_replacement_and_side_effects(self):
        x, y = ContextSpec("test.x"), ContextSpec("test.y")
        a, b = ContextSpec("test.a"), ContextSpec("test.b")
        source = ContextSpec("test.image")
        descriptors = (
            OperationDescriptor("x", 1, "X", provides=(x,), requires=(y,)),
            OperationDescriptor("y", 1, "Y", provides=(y,), requires=(x,)),
            OperationDescriptor("a", 1, "A", provides=(a,)),
            OperationDescriptor("b", 1, "B", provides=(b, replace(a, version=2))),
            OperationDescriptor("both", 1, "Both", requires=(a, b)),
            OperationDescriptor("pixels", 1, "Pixels", changes_pixels=True, provides=(source,)),
            OperationDescriptor("target", 1, "Target", requires=(source,)),
        )
        for desc in descriptors:
            self.editor.registry.register(desc, None)
        statuses = self.editor.browser_status()
        for operation in ("x", "y", "both", "target"):
            plan = statuses[operation, 1, None].plan
            self.assertTrue(plan.missing, operation)
            self.assertFalse(plan.prerequisites, operation)

    def test_planner_respects_geometry_and_enabled_inputs_at_insertion_point(self):
        mask = ContextSpec("test.mask")
        for desc in (OperationDescriptor("map", 1, "Map", provides=(mask,)),
                     OperationDescriptor("crop", 1, "Crop", changes_geometry=True),
                     OperationDescriptor("use", 1, "Use", requires=(mask,))):
            self.editor.registry.register(desc, None)
        editor = self.editor
        first = editor.add_operation("map", 1).definition.stages[0]
        crop = editor.add_operation("crop", 1).definition.stages[1]
        key = ("use", 1, None)
        self.assertFalse(editor.browser_status(before=crop.id)[key].plan.missing)
        after = editor.browser_status(after=crop.id)[key].plan
        self.assertEqual(after.existing.stage_id, first.id)
        self.assertIn("Move", after.fix)
        self.assertFalse(after.prerequisites)
        self.assertEqual(editor.add_operation("use", 1).stages[-1].missing_inputs, (mask,))
        self.assertTrue(editor.set_enabled(crop.id, False).executable)

    def test_favorites_recent_persistence_bounded_and_independent_of_pipeline(self):
        editor = self.editor
        shine = self.by_name["retouch.skin_shine_reduction"]
        editor.toggle_favorite(shine.key)
        self.assertFalse(editor.can_undo)
        self.assertFalse(editor.has_unsaved_changes)
        self.assertNotIn("pipeline", read_json(editor.autosave))
        for entry in self.entries[:RECENT_LIMIT + 2]:
            self.add(entry)
        self.add(shine)
        self.add(shine)
        self.assertEqual(len(editor.browser.recent), RECENT_LIMIT)
        self.assertEqual(editor.browser.recent[0], shine.key)
        self.assertEqual(editor.browser.recent.count(shine.key), 1)
        path = self.root / "saved.json"
        editor.save(path)
        self.assertNotIn("operation_browser", read_json(path))
        restored_editor = PipelineService(editor.checkpoints, "directml", self.log,
                                          pytorch_backend="cpu", autosave=editor.autosave)
        restored_editor.restore()
        self.assertEqual(restored_editor.browser, editor.browser)
        app = ApplicationService(self.root, load_config(self.root), self.log)
        app.startup(LaunchOptions((), path, None), "directml", pytorch_backend="cpu")
        self.assertEqual(app.pipeline_service.browser, editor.browser)
        app.pipeline_service.toggle_favorite(shine.key)
        self.assertFalse(app.pipeline_service.browser.favorites)
        self.assertEqual(BrowserPreferences.parse({"favorites": [["retired", 1, None]]}, self.entries),
                         BrowserPreferences())
        app.state.update(operation_browser={"recent": [["bad"]]})
        restored = app.startup(LaunchOptions((), None, None), "directml", pytorch_backend="cpu")
        self.assertTrue(any("favorite" in notice for notice in restored.notices))
        self.assertEqual(app.pipeline_service.status.definition, editor.status.definition)
        warning = next(event for event in self.log.records if event["code"] == "OPERATION_BROWSER_INVALID")
        self.assertIn("ValueError", warning["exception"])
        self.assertEqual(warning["severity"], "WARNING")

    def test_failed_edit_preserves_history_preferences_and_storage(self):
        editor = self.editor
        shine = self.by_name["retouch.skin_shine_reduction"]
        self.add(self.by_name["core.levels"])
        previous, prefs = editor.status, editor.browser
        saved = editor.autosave.read_bytes()
        plan = editor.browser_status()[shine.key].plan
        with patch.object(editor.state, "update", side_effect=OSError("test disk failure")):
            with self.assertRaises(RetouchingError):
                self.add(shine, inputs=plan.prerequisites)
            with self.assertRaises(RetouchingError):
                editor.toggle_favorite(shine.key)
        self.assertEqual(self.log.records[-1]["operation"], shine.key[0])
        self.assertIn("OSError: test disk failure", self.log.records[-1]["exception"])
        with self.assertRaises(RetouchingError):
            self.add(shine, before="missing-id")
        self.assertEqual(self.log.records[-1]["code"], "PIPELINE_COMMAND_FAILED")
        self.assertEqual(self.log.records[-1]["stage_instance_id"], "missing-id")
        self.assertIs(editor.status, previous)
        self.assertEqual(editor.browser, prefs)
        self.assertEqual(editor.autosave.read_bytes(), saved)
        self.assertFalse(editor.undo().stages)
