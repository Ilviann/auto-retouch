"""Load the shipped presets through the editor and check their stage dependencies."""

from dataclasses import replace
import hashlib
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from retouching_tool.application.pipeline_service import PipelineService
from retouching_tool.diagnostics.service import Diagnostics
from retouching_tool.json_io import read_json
from retouching_tool.operations.alibaba_skin import BLEMISH, BLEMISH_MODEL, SMOOTHING, SMOOTHING_MODEL
from retouching_tool.operations.auto_color_grade import MODEL as GRADE_MODEL
from retouching_tool.operations.exposed_skin import MODEL as MASK_MODEL
from retouching_tool.operations.face_detection import MODEL as FACE_MODEL
from retouching_tool.operations.facial_features import MODEL as FEATURES_MODEL
from retouching_tool.operations.neural_deblur import DEFOCUS_MODEL, MOTION_MODEL
from retouching_tool.operations.person_foreground import MODEL as PERSON_MODEL
from retouching_tool.operations.skin_tone_evening import DESCRIPTOR as TONE
from retouching_tool.pipeline.assets import ModelCatalog
from retouching_tool.pipeline.definition import parse_pipeline
from retouching_tool.pipeline.image_state import EXPOSED_SKIN, FACE_REGIONS, FACIAL_FEATURES


PRESETS = Path(__file__).resolve().parents[1] / "pipelines"
# The picker can also contain the photographer's own files.
NO_CHECKPOINTS = ("Event Proofs", "Low Light", "Motion Blur Repair", "Warm Film")
PERSONAL = {"Motion Blur AI (non-commercial)": MOTION_MODEL, "Soft Focus AI (non-commercial)": DEFOCUS_MODEL}
SHIPPED = (*NO_CHECKPOINTS, *PERSONAL, "Backlit Portrait", "Beauty", "Bridal Portrait", "Editorial Color",
           "Face ReTouch", "Flash Shine", "Group Portrait", "Natural", "Overexposed Portrait",
           "Portrait Exposure Test", "Soft Focus Repair", "Studio Headshot", "Uneven Skin Tone")


class PortraitPresetTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        log = Diagnostics(self.root / "logs", console=StringIO())
        self.addCleanup(log.close)
        self.editor = PipelineService(self.root / "models", "directml", log, pytorch_backend="cpu",
                                      autosave=self.root / "state.json", preset_folder=PRESETS)

    def supply_fixtures(self):
        content = b"Preset validation fixture"
        digest = hashlib.sha256(content).hexdigest()
        manifests = []
        for manifest in (MASK_MODEL, SMOOTHING_MODEL, BLEMISH_MODEL, FACE_MODEL, FEATURES_MODEL,
                         PERSON_MODEL, GRADE_MODEL, *PERSONAL.values()):
            model_file, = manifest.files
            path = self.editor.checkpoints / model_file.relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            manifests.append(replace(manifest, files=(replace(model_file, sha256=digest),)))
        self.editor.catalog = ModelCatalog(manifests)

    def test_catalog_loads_without_losing_stages_or_optional_targets(self):
        self.supply_fixtures()
        discovered = {p.stem: p for p in self.editor.list_presets()}
        for name in SHIPPED:
            with self.subTest(preset=name):
                path = discovered[name]
                status = self.editor.load(path)
                self.assertEqual(status.definition.name, name)
                self.assertTrue(all(s.state == "ready" for s in status.stages))
                flagged = [s.stage.model_ref for s in status.stages if s.license_warning]
                self.assertEqual(bool(flagged), path.stem.endswith(" (non-commercial)"))
                self.assertEqual(flagged, [PERSONAL[name].ref] if name in PERSONAL else [])
                pipeline = self.editor.preflight()
                # Frozen parsing retains any retired entries that the editor would skip.
                self.assertEqual(pipeline, parse_pipeline(read_json(path), self.editor.registry, frozen=True))
                self.assertEqual(pipeline, parse_pipeline(pipeline.to_json(), self.editor.registry))
                edits = []
                for stage in pipeline.stages:
                    descriptor = self.editor.registry.descriptor(stage.operation, stage.operation_version)
                    if not descriptor.changes_pixels:
                        continue
                    edits.append(stage.operation)
                    self.assertGreater(stage.parameter("blend"), 0)
                    self.assertFalse(self.editor.guidance(stage.id).warning)
                    if stage.operation in (BLEMISH.operation, SMOOTHING.operation):
                        self.assertTrue(stage.parameter("preserve_detail"))
                        if name in ("Beauty", "Bridal Portrait"):
                            self.assertIn(EXPOSED_SKIN, descriptor.active_required_inputs(stage))
                        else:
                            self.assertIn(FACE_REGIONS, descriptor.active_optional_inputs(stage))
                    if stage.operation == "retouch.skin_shine_reduction":
                        self.assertIn(FACIAL_FEATURES, descriptor.active_optional_inputs(stage))
                    if stage.operation == "core.high_pass":
                        self.assertEqual(stage.parameter("blend_mode"), "overlay")
                self.assertTrue(edits)
                if name == "Face ReTouch":
                    self.assertEqual(edits, [BLEMISH.operation, SMOOTHING.operation])

    def test_checkpoint_free_presets_pass_preflight_without_a_models_folder(self):
        for name in NO_CHECKPOINTS:
            with self.subTest(preset=name):
                self.editor.load(PRESETS / f"{name}.json")
                self.assertTrue(all(s.enabled and s.model_ref is None for s in self.editor.preflight().stages))

    def test_personal_presets_keep_the_license_warning_without_the_checkpoint(self):
        for name, model in PERSONAL.items():
            with self.subTest(preset=name):
                status = self.editor.load(PRESETS / f"{name}.json")
                item, = (s for s in status.stages if s.license_warning)
                self.assertEqual(item.stage.model_ref, model.ref)
                self.assertEqual(item.state, "unavailable")
                self.assertFalse(item.stage.enabled)
                self.assertEqual(item.issues[0].code, "MODEL_MISSING")

    def test_directional_presets_keep_the_background_and_opposite_exposure_locked(self):
        self.supply_fixtures()
        for name, allowed, locked in (("Backlit Portrait", "max_brighten", "max_darken"),
                                      ("Overexposed Portrait", "max_darken", "max_brighten")):
            with self.subTest(preset=name):
                self.editor.load(PRESETS / f"{name}.json")
                edit, = (s for s in self.editor.preflight().stages
                         if self.editor.registry.descriptor(s.operation, s.operation_version).changes_pixels)
                self.assertEqual(edit.operation, "core.portrait_exposure")
                self.assertGreater(edit.parameter(allowed), 0)
                self.assertEqual(edit.parameter(locked), 0)
                self.assertEqual(edit.parameter("background_protection"), 1)
                self.assertTrue(edit.parameter("protect_clipping"))

    def test_blur_repairs_require_their_measurement(self):
        self.supply_fixtures()
        for name, mode in (("Motion Blur Repair", "Auto motion"), ("Soft Focus Repair", "Auto defocus")):
            with self.subTest(preset=name):
                self.editor.load(PRESETS / f"{name}.json")
                *prefix, measure, repair = self.editor.preflight().stages
                self.assertEqual(repair.parameter("blur_type"), mode)
                self.assertFalse(self.editor.set_enabled(measure.id, False).executable)
                self.assertTrue(self.editor.set_enabled(measure.id, True).executable)
                if name == "Soft Focus Repair":
                    self.assertEqual(measure.parameter("area"), "Detected faces")
                    self.assertFalse(self.editor.set_enabled(prefix[0].id, False).executable)

    def test_shipped_presets_discover_load_and_target_current_skin(self):
        self.supply_fixtures()
        discovered = {p.stem: p for p in self.editor.list_presets()}
        strengths = {}
        for name in ("Natural", "Beauty"):
            with self.subTest(name=name):
                status = self.editor.load(discovered[name])
                self.assertTrue(status.executable)
                self.assertEqual(status.definition.name, name)
                self.assertTrue(all(item.state == "ready" for item in status.stages))
                stages = self.editor.preflight().stages
                self.assertEqual([s.operation for s in stages[:2]], ["core.white_balance", "core.auto_exposure"])
                consumers = [s for s in stages if s.operation in (TONE.operation, SMOOTHING.operation)]
                strengths[name] = next(s.parameter("strength") for s in consumers if s.operation == TONE.operation)
                smoothing = [s for s in consumers if s.operation == SMOOTHING.operation]
                self.assertEqual(len(smoothing), int(name == "Beauty"))
                for stage in consumers:
                    descriptor = self.editor.registry.descriptor(stage.operation, stage.operation_version)
                    self.assertIn(EXPOSED_SKIN, descriptor.active_required_inputs(stage))
                self.assertFalse(any(s.operation == "retouch.alibaba_blemish_cleanup" for s in stages))
        self.assertLess(strengths["Natural"], strengths["Beauty"])

    def test_missing_mask_blocks_edits_and_recovery_requires_enabling_analysis(self):
        status = self.editor.load(PRESETS / "Beauty.json")
        masks = [item for item in status.stages if item.stage.model_ref == MASK_MODEL.ref]
        self.assertEqual(len(masks), 2)
        self.assertTrue(all(not item.stage.enabled and item.issues[0].code == "MODEL_MISSING" for item in masks))
        self.assertFalse(status.executable)
        self.supply_fixtures()
        self.editor.recheck()
        for item in masks:
            self.assertFalse(next(s.stage.enabled for s in self.editor.status.stages if s.stage.id == item.stage.id))
            self.editor.set_enabled(item.stage.id, True)
        smoothing, = [s.stage for s in self.editor.status.stages if s.stage.operation == SMOOTHING.operation]
        self.assertFalse(smoothing.enabled)
        self.editor.set_enabled(smoothing.id, True)
        self.assertTrue(self.editor.status.executable)

    def test_working_edits_restore_and_save_as_a_separate_preset(self):
        self.supply_fixtures()
        path = PRESETS / "Natural.json"
        original = self.editor.load(path).definition
        tone = next(s for s in original.stages if s.operation == TONE.operation)
        self.editor.set_parameter(tone.id, "strength", .42)
        self.assertTrue(self.editor.has_unsaved_changes)
        self.editor.restore()
        self.assertEqual(self.editor.preset_path, path)
        self.assertTrue(self.editor.has_unsaved_changes)
        custom = self.root / "Custom.json"
        self.editor.save(custom)
        self.assertEqual(next(s for s in self.editor.load(custom).definition.stages
                              if s.id == tone.id).parameter("strength"), .42)
        self.assertEqual(self.editor.load(path).definition, original)
