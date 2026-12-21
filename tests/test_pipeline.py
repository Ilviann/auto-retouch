"""Synthetic-only contracts and failure checks; no model/portrait acceptance."""

from dataclasses import FrozenInstanceError, replace
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from retouching_tool.application.pipeline_service import PipelineService
from retouching_tool.application.service import ApplicationService
from retouching_tool.cli import LaunchOptions
from retouching_tool.config import load_config
from retouching_tool.diagnostics.service import Diagnostics
from retouching_tool.errors import RetouchingError
from retouching_tool.json_io import atomic_json, read_json
from retouching_tool.operations.reference import EXPOSURE, LUMINANCE, Exposure, ReferenceOperation, Statistics
from retouching_tool.pipeline.assets import ModelCatalog, ModelFile, ModelManifest
from retouching_tool.pipeline.definition import BLEND_MODE, ContextSpec, OperationDescriptor, Parameter, parse_pipeline
from retouching_tool.pipeline.executor import StageRuntime, StageSession
from retouching_tool.pipeline.image_state import ContextEntry, ImageState, SourceMetadata
from retouching_tool.pipeline.registry import reference_registry

ROOT = Path(__file__).resolve().parents[1]


def stage(key="statistics", operation="analysis.image_statistics", *, enabled=True, parameters=None, model_ref=None):
    return {"id": key, "operation": operation, "operation_version": 1, "enabled": enabled,
            "parameters": parameters or {}, **({"model_ref": model_ref} if model_ref else {})}


def pipeline(*stages):
    return {"schema_version": 1, "name": "Synthetic contract fixture", "stages": list(stages)}


class PipelineTests(unittest.TestCase):
    def setUp(self):
        (ROOT / ".test-work").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / ".test-work", prefix="pipeline пример ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.log = Diagnostics(self.root / "logs", console=io.StringIO())
        self.addCleanup(self.log.close)
        self.registry = reference_registry()
        self.catalog = ModelCatalog()
        self.editor = PipelineService(self.root / "models", "directml", self.log, autosave=self.root / "last.json",
                                      registry=self.registry, catalog=self.catalog)
        self.state = ImageState.from_pixels(np.array([[[0, 0, 0], [.25, .25, .25]], [[.5, .5, .5], [1, 1, 1]]], dtype=np.float32),
                                            SourceMetadata("synthetic-image", b"EXIF fixture", b"ICC fixture"))

    def run_stage(self, raw, state=None):
        definition = parse_pipeline(pipeline(raw), self.registry).stages[0]
        runtime = StageRuntime(self.log, self.editor.stage_backend(definition), self.root / "models", "job-test", definition)
        with StageSession(self.registry, self.editor.catalog, runtime) as session:
            return session.process(self.state if state is None else state, image_id="image-test")

    def register(self, descriptor, factory=None):
        if factory is None:
            class Noop(ReferenceOperation):
                def process(self, state):
                    return state
            factory = Noop
        self.registry.register(descriptor, factory)

    def test_json_roundtrip_defaults_multiple_instances_and_immutable_snapshot(self):
        data = pipeline(stage(), stage("exposure", "core.exposure"), stage("again"))
        status = self.editor.load_data(data)
        snapshot = self.editor.preflight()
        self.assertEqual(snapshot.stages[1].parameter("stops"), 0)
        self.assertEqual(parse_pipeline(read_json(self.root / "last.json")["pipeline"], self.registry), snapshot)
        self.editor.set_parameters("exposure", {"stops": 1})
        self.editor.set_enabled("exposure", False)
        self.assertTrue(snapshot.stages[1].enabled)
        self.assertEqual(snapshot.stages[1].parameter("stops"), 0)
        self.editor.reorder(("again", "exposure", "statistics"))
        self.assertEqual([s.id for s in self.editor.status.definition.stages], ["again", "exposure", "statistics"])
        self.editor.remove("again")
        self.editor.add(stage("new"))
        self.assertEqual(self.editor.status.definition.stages[0].parameter("stops"), 1)
        self.assertEqual(snapshot.stages[1].parameter("stops"), 0)
        with self.assertRaises(FrozenInstanceError):
            snapshot.name = "changed"

    def test_add_registered_operations_uses_defaults_and_model_readiness(self):
        self.install_model_fixture()
        first = self.editor.add_operation("core.exposure", 1).definition
        second = self.editor.add_operation("core.exposure", 1).definition
        self.assertEqual(first.stages[0], second.stages[0])
        self.assertNotEqual(second.stages[0].id, second.stages[1].id)
        self.assertEqual(second.stages[1].parameter("stops"), 0)

        status = self.editor.add_operation("test.analysis", 1, model_ref="test-model")
        self.assertEqual(status.stages[-1].state, "unavailable")
        self.assertFalse(status.definition.stages[-1].enabled)
        self.assertEqual(status.definition.stages[-1].model_ref, "test-model")
        self.assertEqual(parse_pipeline(read_json(self.root / "last.json")["pipeline"], self.registry), status.definition)
        with self.assertRaises(RetouchingError):
            self.editor.add_operation("test.analysis", 1)
        self.assertIs(self.editor.status, status)

    def test_invalid_import_and_edit_preserve_current_and_autosave(self):
        self.editor.load_data(pipeline(stage()))
        old, saved = self.editor.status, (self.root / "last.json").read_bytes()
        invalid = [[], {}, {**pipeline(), "schema_version": True}, {**pipeline(), "schema_version": 9},
                   pipeline(stage(), stage()), pipeline({"id": "bad"}), pipeline([]),
                   pipeline({**stage(), "extra": 2}), pipeline({**stage(), "enabled": 1}),
                   pipeline({**stage(), "operation_version": True}), pipeline(stage(operation="unknown")),
                   pipeline({**stage(), "operation_version": 2}),
                   pipeline(stage("e", "core.exposure", parameters={"stops": True})),
                   pipeline(stage("e", "core.exposure", parameters={"stops": 5})),
                   pipeline(stage("e", "core.exposure", parameters={"stops": 10 ** 1000})),
                   pipeline(stage("e", "core.exposure", parameters={"stops": float("nan")})),
                   pipeline(stage("e", "core.exposure", parameters={"extra": 2})),
                   pipeline({**stage(), "model_ref": "unexpected"})]
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(RetouchingError):
                self.editor.load_data(data)
            self.assertIs(self.editor.status, old)
            self.assertEqual((self.root / "last.json").read_bytes(), saved)
        with self.assertRaises(RetouchingError):
            self.editor.reorder(("wrong",))
        with self.assertRaises(RetouchingError):
            self.editor.set_enabled("absent", True)
        with patch("retouching_tool.json_io.os.replace", side_effect=PermissionError("simulated atomic-save denial")):
            with self.assertRaises(RetouchingError):
                self.editor.set_enabled("statistics", False)
        self.assertIs(self.editor.status, old)
        self.assertEqual((self.root / "last.json").read_bytes(), saved)
        self.assertIn("simulated atomic-save denial", self.log.records[-1]["exception"])

    def install_model_fixture(self):
        content = b"synthetic checkpoint identity fixture, never inference"
        manifest = ModelManifest("test-model", "fixture-1", (ModelFile("fixture.bin", hashlib.sha256(content).hexdigest()),),
                                 ("directml",), "https://example.test/model", "Synthetic test bytes authored for tests; no production weights")
        self.editor.catalog = ModelCatalog((manifest,))
        descriptor = OperationDescriptor("test.analysis", 1, "Synthetic model analysis", provides=(LUMINANCE,), model_refs=("test-model",))
        self.register(descriptor)
        consumer = OperationDescriptor("test.consumer", 1, "Required-context consumer", requires=(LUMINANCE,))
        self.register(consumer)
        return content

    def test_history_is_transactional_and_preserves_distinct_stage_ids(self):
        editor = self.editor
        editor.load_data(pipeline(stage("one", "core.exposure")))
        editor.save(self.root / "trial.json")
        self.assertFalse(editor.can_undo or editor.modified_stages())
        editor.set_parameter("one", "stops", .7123456)
        self.assertEqual(editor.modified_stages(), {"one"})
        first, second = editor.duplicate("one").definition.stages
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(first.parameters, second.parameters)
        editor.reset_parameters(second.id)
        self.assertNotEqual(editor.status.definition.stages[1].parameters, first.parameters)
        editor.set_enabled(second.id, False)
        editor.reorder((second.id, first.id))
        end = editor.remove(first.id).definition
        with patch("retouching_tool.json_io.os.replace", side_effect=PermissionError("read only")):
            with self.assertRaises(RetouchingError):
                editor.undo()
        self.assertEqual(editor.status.definition, end)
        self.assertFalse(editor.can_redo)
        for _ in range(6):
            editor.undo()
        self.assertFalse(editor.has_unsaved_changes or editor.can_undo)
        for _ in range(6):
            editor.redo()
        self.assertEqual(editor.status.definition, end)
        editor.undo()
        editor.remove(second.id)
        self.assertFalse(editor.can_redo)
        editor.new_pipeline()
        self.assertFalse(editor.can_undo or editor.can_redo)

    def test_edit_reuses_verified_file_and_history_cannot_undo_forced_disable(self):
        content = self.install_model_fixture()
        path = self.root / "models" / "fixture.bin"
        path.parent.mkdir()
        path.write_bytes(content)
        raw = pipeline(*(stage(key, "test.analysis", model_ref="test-model") for key in ("a", "b")),
                       stage("exposure", "core.exposure"))
        with patch("hashlib.file_digest", wraps=hashlib.file_digest) as digest:
            self.editor.load_data(raw)
            self.assertEqual(digest.call_count, 1)
            self.editor.set_parameter("exposure", "blend", .5)
            self.editor.set_parameter("exposure", "blend", .2)
            self.assertEqual(digest.call_count, 1)
            self.editor.preflight()
            self.assertEqual(digest.call_count, 2)
            path.write_bytes(b"unexpected change")
            self.editor.set_parameter("exposure", "blend", .3)
            self.assertEqual(digest.call_count, 3)
            self.assertTrue(all(s.issues and not s.stage.enabled for s in self.editor.status.stages[:2]))
            path.write_bytes(content)
            self.editor.recheck()
            self.editor.undo()
            self.assertTrue(all(not s.issues and not s.stage.enabled for s in self.editor.status.stages[:2]))
            self.editor.set_enabled("a", True)
            self.assertTrue(self.editor.status.stages[0].stage.enabled)

    def test_guidance_distinguishes_optional_faces_latest_mask_and_protection(self):
        from retouching_tool.pipeline.image_state import EXPOSED_SKIN, FACE_REGIONS, FACIAL_FEATURES
        from retouching_tool.operations.alibaba_skin import SMOOTHING
        from retouching_tool.operations.skin_shine import DESCRIPTOR as SHINE
        self.register(OperationDescriptor("test.detect", 1, "Detect faces", provides=(FACE_REGIONS,)))
        self.register(OperationDescriptor("test.mask", 1, "Skin map", provides=(EXPOSED_SKIN,)))
        self.register(OperationDescriptor("test.protect", 1, "Protect", requires=(FACE_REGIONS,), provides=(FACIAL_FEATURES,)))
        self.register(replace(SMOOTHING, model_refs=(), backends=("directml",), inference_runtime="onnxruntime"))
        self.register(SHINE)
        editor = self.editor
        editor.load_data(pipeline(stage("faces", "test.detect"), stage("m1", "test.mask"),
            stage("m2", "test.mask"), stage("smooth", SMOOTHING.operation), stage("protect", "test.protect"),
            stage("shine", SHINE.operation)))
        self.assertIn("Detected faces · #1 Detect faces", editor.guidance("smooth").target)
        self.assertIn("Whole image", editor.guidance("smooth", standalone=True).target)
        self.assertIn("Protected by #5 Protect", editor.guidance("shine").target)
        self.assertIn("#3 Skin map", editor.guidance("shine").target)
        editor.set_enabled("faces", False)
        self.assertIn("Whole image", editor.guidance("smooth").target)
        self.assertIn("whole image", editor.guidance("smooth").warning)
        self.assertIn("unavailable", editor.guidance("shine").warning)
        self.assertIn("Enable #1", editor.guidance("protect").fix)
        editor.set_parameter("smooth", "use_exposed_skin", True)
        self.assertIn("#3 Skin map", editor.guidance("smooth").target)
        editor.set_enabled("m2", False)
        self.assertIn("#2 Skin map", editor.guidance("smooth").target)
        self.assertIn("Preview in pipeline", editor.guidance("smooth", standalone=True).fix)
        editor.set_enabled("m1", False)
        self.assertIn("Enable", editor.guidance("smooth").fix)

    def test_asset_disable_dependency_and_explicit_recovery(self):
        content = self.install_model_fixture()
        data = pipeline(stage("model", "test.analysis", model_ref="test-model"), stage("consumer", "test.consumer"))
        explicit = self.root / "explicit.json"
        atomic_json(explicit, data)
        before = explicit.read_bytes()
        status = self.editor.load(explicit)
        self.assertFalse(status.definition.stages[0].enabled)
        self.assertEqual([s.state for s in status.stages], ["unavailable", "blocked"])
        self.assertEqual(status.stages[0].issues[0].code, "MODEL_MISSING")
        self.assertIn("fixture.bin", status.stages[0].issues[0].message)
        self.assertEqual(status.stages[0].model_page, "https://example.test/model")
        self.assertEqual(explicit.read_bytes(), before)
        self.assertFalse(read_json(self.root / "last.json")["pipeline"]["stages"][0]["enabled"])
        with self.assertRaises(RetouchingError):
            self.editor.set_enabled("model", True)
        with self.assertRaises(RetouchingError):
            self.editor.preflight()
        self.editor.set_enabled("consumer", False)
        self.assertTrue(self.editor.status.executable)
        path = self.root / "models" / "fixture.bin"
        path.parent.mkdir()
        path.write_bytes(b"wrong bytes")
        self.assertEqual(self.editor.recheck().stages[0].issues[0].code, "MODEL_CHECKSUM_INVALID")
        path.write_bytes(content)
        status = self.editor.recheck()
        self.assertEqual(status.stages[0].state, "skipped")
        self.assertFalse(status.definition.stages[0].enabled)
        self.editor.set_enabled("model", True)
        self.editor.set_enabled("consumer", True)
        self.assertTrue(self.editor.status.executable)
        self.editor.reorder(("consumer", "model"))
        self.assertFalse(self.editor.status.executable)
        self.editor.reorder(("model", "consumer"))
        path.unlink()
        with self.assertRaises(RetouchingError) as failure:
            self.run_stage(stage("model", "test.analysis", model_ref="test-model"))
        self.assertEqual(failure.exception.code, "STAGE_UNAVAILABLE")
        self.assertFalse(self.editor.recheck().definition.stages[0].enabled)
        codes = [e["code"] for e in self.log.records]
        self.assertIn("STAGE_ASSET_RECOVERED", codes)
        self.assertIn("STAGE_CONTEXT_BLOCKED", codes)

    def test_assets_unknown_backend_unreadable_and_unsafe_paths(self):
        content = self.install_model_fixture()
        self.assertEqual(self.editor.catalog.check("unknown", self.root, "directml")[0].code, "MODEL_UNKNOWN")
        self.assertEqual(self.editor.catalog.check("test-model", self.root, "cuda")[0].code, "MODEL_BACKEND_UNSUPPORTED")
        with patch("pathlib.Path.resolve", side_effect=PermissionError("simulated access denial")):
            issue = self.editor.catalog.check("test-model", self.root, "directml")[0]
            self.assertEqual(issue.code, "MODEL_UNREADABLE")
            self.assertIn("simulated access denial", issue.message)
            self.assertIn("PermissionError", issue.technical_cause)
        with patch("pathlib.Path.resolve", side_effect=[self.root, self.root.parent / "outside.bin"]):
            self.assertEqual(self.editor.catalog.check("test-model", self.root, "directml")[0].code, "MODEL_PATH_INVALID")
        multiple = ModelManifest("multiple", "fixture-1", (ModelFile("a.bin", hashlib.sha256(content).hexdigest()),
            ModelFile("b.bin", hashlib.sha256(content).hexdigest())), ("directml",), "https://example.test/model", "Authored synthetic test bytes")
        self.assertEqual(len(ModelCatalog((multiple,)).check("multiple", self.root, "directml")), 2)
        for path in ("../outside", "C:/absolute", "/absolute", "a:stream", "\\\\host\\share\\asset"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                ModelFile(path, hashlib.sha256(content).hexdigest())

    def test_statistics_survive_exposure_until_remeasured(self):
        measured = self.run_stage(stage())
        self.assertIs(measured.pixels, self.state.pixels)
        self.assertIs(measured.metadata, self.state.metadata)
        stats = measured.entry(LUMINANCE.key).value
        self.assertAlmostEqual(stats.mean_luminance, .4375, places=6)
        self.assertEqual(sum(stats.histogram), 4)
        self.assertEqual(stats.clipped_low, 1)
        self.assertEqual(stats.clipped_high, 1)
        after = self.run_stage(stage("e", "core.exposure", parameters={"stops": 1}), measured)
        np.testing.assert_array_equal(after.pixels, np.minimum(self.state.pixels * 2, 1))
        self.assertEqual(after.pixels.dtype, np.float32)
        self.assertEqual(after.pixel_revision, 1)
        self.assertIs(after.metadata, self.state.metadata)
        self.assertIs(after.entry(LUMINANCE.key), measured.entry(LUMINANCE.key))
        skipped = self.run_stage(stage("disabled", enabled=False), after)
        self.assertIs(skipped.entry(LUMINANCE.key), measured.entry(LUMINANCE.key))
        refreshed = self.run_stage(stage("again"), skipped)
        latest, = refreshed.context
        self.assertEqual((latest.producer_id, latest.pixel_revision), ("again", 1))
        self.assertGreater(latest.value.mean_luminance, stats.mean_luminance)
        np.testing.assert_array_equal(self.state.pixels[0, 1], [.25, .25, .25])
        with self.assertRaises(ValueError):
            self.state.pixels.flags.writeable = True
        with self.assertRaises(ValueError):
            self.state.pixels[0, 0] = 1
        codes = [event["code"] for event in self.log.records]
        self.assertIn("EXPOSURE_CLIPPED", codes)
        self.assertIn("IMAGE_CLIPPING_DETECTED", codes)
        for event in self.log.records:
            if event["code"] in ("STAGE_COMPLETED", "EXPOSURE_CLIPPED", "IMAGE_STATISTICS"):
                self.assertEqual(event["job_id"], "job-test")
                self.assertEqual(event["image_id"], "image-test")
                self.assertIn("stage_instance_id", event)

    def test_pass_through_disabled_and_zero_stops(self):
        self.assertIs(self.run_stage(stage(enabled=False)), self.state)
        result = self.run_stage(stage("e", "core.exposure"))
        self.assertIs(result.pixels, self.state.pixels)
        self.assertEqual(result.pixel_revision, 0)
        self.assertIn("STAGE_SKIPPED", [r["code"] for r in self.log.records])

    def test_missing_stale_and_wrong_version_required_context_fail(self):
        self.register(OperationDescriptor("test.needs_stats", 1, "Consumer", requires=(LUMINANCE,)))
        measured = self.run_stage(stage())
        for state in (self.state, replace(measured, context=(replace(measured.context[0], pixel_revision=1),)),
                      replace(measured, geometry_revision=1),
                      replace(measured, metadata=SourceMetadata("different-image")),
                      replace(measured, context=(replace(measured.context[0], spec=ContextSpec(LUMINANCE.key, 2)),))):
            with self.subTest(state=state.pixel_revision), self.assertRaises(RetouchingError) as error:
                self.run_stage(stage("consumer", "test.needs_stats"), state)
            self.assertEqual(error.exception.code, "CONTEXT_REQUIRED")
        self.assertIn("CONTEXT_REQUIRED", self.log.records[-2]["exception"])

    def test_static_context_survives_pixel_edits_until_geometry_changes(self):
        self.register(OperationDescriptor("test.consumer", 1, "Consumer", requires=(LUMINANCE,)))
        status = self.editor.load_data(pipeline(stage(), stage("e", "core.exposure", parameters={"stops": 1}), stage("c", "test.consumer")))
        self.assertEqual(status.stages[-1].state, "ready")
        self.editor.set_enabled("e", False)
        self.assertTrue(self.editor.status.executable)
        self.editor.set_enabled("statistics", False)
        self.assertFalse(self.editor.status.executable)
        spatial = ContextSpec("test.spatial", pixel_sensitive=False)
        self.register(OperationDescriptor("test.spatial", 1, "Spatial provider", provides=(spatial,)))
        self.register(OperationDescriptor("test.spatial_consumer", 1, "Spatial consumer", requires=(spatial,)))
        self.register(OperationDescriptor("test.geometry", 1, "Geometry edit", changes_pixels=True, changes_geometry=True))
        status = self.editor.load_data(pipeline(stage("s", "test.spatial"), stage("e", "core.exposure"), stage("c", "test.spatial_consumer")))
        self.assertTrue(status.executable)
        self.editor.add(stage("g", "test.geometry"))
        self.editor.reorder(("s", "e", "g", "c"))
        self.assertFalse(self.editor.status.executable)

    def test_shared_stage_pass_and_fresh_stage_per_image_match(self):
        raw = stage("e", "core.exposure", parameters={"stops": -.5, "blend": .4})
        definition = parse_pipeline(pipeline(raw), self.registry).stages[0]
        inputs = [self.state, ImageState.from_pixels(np.full((3, 5, 3), .3, dtype=np.float32), self.state.metadata)]
        fresh = [self.run_stage(raw, image) for image in inputs]
        runtime = StageRuntime(self.log, self.editor.stage_backend(definition), self.root, "stage-pass", definition)
        with StageSession(self.registry, self.catalog, runtime) as session:
            shared = [session.process(image, image_id=f"fixture-{index}") for index, image in enumerate(inputs)]
        for first, second in zip(fresh, shared):
            np.testing.assert_array_equal(first.pixels, second.pixels)
            self.assertEqual(first.context, second.context)
            self.assertEqual(first.metadata, second.metadata)

    def test_blend_mixes_stage_input_and_result_and_preserves_legacy_identity(self):
        raw = stage("exposure", "core.exposure", parameters={"stops": 1})
        definition = self.editor.load_data(pipeline(raw)).definition
        self.assertEqual(definition.to_json()["stages"][0], raw)
        explicit = self.editor.set_parameter("exposure", "blend", 1).definition.stages[0]
        self.assertEqual(explicit.identity, definition.stages[0].identity)
        full = self.run_stage(raw)
        partial = self.editor.set_parameter("exposure", "blend", .25).definition
        self.assertNotEqual(partial.stages[0].identity, explicit.identity)
        self.assertEqual(parse_pipeline(read_json(self.editor.autosave)["pipeline"], self.registry), partial)
        mixed = self.run_stage(partial.to_json()["stages"][0])
        np.testing.assert_array_equal(mixed.pixels, self.state.pixels * .75 + full.pixels * .25)
        self.assertFalse(mixed.pixels.flags.writeable)
        self.assertEqual(mixed.pixel_revision, full.pixel_revision)
        self.assertIs(mixed.metadata, self.state.metadata)
        zero = self.editor.set_parameter("exposure", "blend", 0).definition
        original = self.run_stage(zero.to_json()["stages"][0])
        self.assertIs(original.pixels, self.state.pixels)
        self.assertEqual(original.pixel_revision, self.state.pixel_revision)
        for value in (-.01, 1.01, True, float("nan")):
            with self.subTest(value=value), self.assertRaises(RetouchingError):
                self.editor.set_parameter("exposure", "blend", value)
        with self.assertRaisesRegex(RetouchingError, "unknown parameters"):
            self.editor.load_data(pipeline(stage(parameters={"blend": .25})))

    def test_blend_modes_apply_per_channel_at_opacity_only_to_edited_pixels(self):
        class LocalEdit(ReferenceOperation):
            def process(self, state):
                pixels = state.pixels.copy()
                pixels[0, 0] = [.75, .25, .5]
                return ImageState.from_pixels(pixels, state.metadata, pixel_revision=state.pixel_revision + 1)

        self.register(OperationDescriptor("test.local_edit", 1, "Local edit", changes_pixels=True), LocalEdit)
        state = ImageState.from_pixels(np.array([[[.25, .75, .5], [.3, .2, .8]]], dtype=np.float32),
                                       self.state.metadata)
        targets = {"normal": [.75, .25, .5], "darken": [.25, .25, .5], "multiply": [.1875, .1875, .25],
                   "lighten": [.75, .75, .5], "screen": [.8125, .8125, .75], "overlay": [.375, .625, .5],
                   "difference": [.5, .5, 0]}
        self.assertEqual(set(targets), set(BLEND_MODE.choices))
        for mode, target in targets.items():
            for amount in (0, .25, 1):
                with self.subTest(mode=mode, amount=amount):
                    raw = stage("edit", "test.local_edit", parameters={"blend_mode": mode, "blend": amount})
                    result = self.run_stage(raw, state)
                    np.testing.assert_array_equal(result.pixels[0, 0],
                                                  (1 - amount) * state.pixels[0, 0] + amount * np.array(target))
                    np.testing.assert_array_equal(result.pixels[0, 1], state.pixels[0, 1])
                    self.assertFalse(result.pixels.flags.writeable)

    def test_blend_mode_round_trip_validation_and_legacy_identity(self):
        raw = stage("edit", "core.exposure", parameters={"stops": 1, "blend": .75})
        old = self.editor.load_data(pipeline(raw)).definition.stages[0]
        normal = self.editor.set_parameter("edit", "blend_mode", "normal").definition
        self.assertEqual(normal.to_json()["stages"][0], raw)
        self.assertEqual(normal.stages[0].identity, old.identity)
        screen = self.editor.set_parameter("edit", "blend_mode", "screen").definition
        self.assertNotEqual(screen.stages[0].identity, old.identity)
        self.assertEqual(parse_pipeline(screen.to_json(), self.registry), screen)
        with self.assertRaisesRegex(RetouchingError, "Blend mode"):
            self.editor.set_parameter("edit", "blend_mode", "invalid")
        self.assertEqual(self.editor.status.definition, screen)
        with self.assertRaisesRegex(RetouchingError, "unknown parameters"):
            self.editor.load_data(pipeline(stage(parameters={"blend_mode": "screen"})))

    def test_spatial_preservation_and_geometry_invalidation_at_runtime(self):
        spatial = ContextSpec("test.spatial", pixel_sensitive=False)
        self.register(OperationDescriptor("test.spatial", 1, "Synthetic spatial context", provides=(spatial,)))
        context = ContextEntry(spatial, "producer", "test.spatial", 1, 0, 0, self.state.width, self.state.height, (),
                               source_id=self.state.metadata.source_id, producer_settings_hash="a" * 64)
        original = replace(self.state, context=(context,))
        changed = self.run_stage(stage("e", "core.exposure", parameters={"stops": -1}), original)
        self.assertIs(changed.entry(spatial.key), context)
        self.assertEqual(changed.pixel_revision, 1)
        class Resize(ReferenceOperation):
            def process(self, state):
                return ImageState.from_pixels(state.pixels[:1, :1], state.metadata, pixel_revision=state.pixel_revision + 1,
                                              geometry_revision=state.geometry_revision + 1)
        self.register(OperationDescriptor("test.resize", 1, "Synthetic crop", changes_pixels=True, changes_geometry=True), Resize)
        cropped = self.run_stage(stage("crop", "test.resize"), changed)
        self.assertIsNone(cropped.entry(spatial.key))
        self.assertEqual((cropped.width, cropped.height), (1, 1))
        with self.assertRaises(RetouchingError) as error:
            self.run_stage(stage("crop", "test.resize", parameters={"blend": .5}), changed)
        self.assertEqual(error.exception.code, "STAGE_BLEND_GEOMETRY")

    def test_blend_rejects_stale_output_measurements_with_stage_context(self):
        class MeasuredExposure(Exposure):
            def process(self, state):
                return Statistics.process(self, super().process(state))

        self.register(replace(EXPOSURE, operation="test.measured", provides=(LUMINANCE,)), MeasuredExposure)
        with self.assertRaises(RetouchingError) as error:
            self.run_stage(stage("mixed", "test.measured", parameters={"stops": 1, "blend": .5}))
        self.assertEqual(error.exception.code, "STAGE_BLEND_CONTEXT")
        failure = next(e for e in self.log.records if e["code"] == "STAGE_PROCESS_FAILED")
        self.assertIn("STAGE_BLEND_CONTEXT", failure["exception"])
        self.assertEqual((failure["job_id"], failure["image_id"], failure["stage_instance_id"]),
                         ("job-test", "image-test", "mixed"))

    def test_optional_stale_context_is_absent_and_fallback_is_visible(self):
        observed = []
        class Fallback(ReferenceOperation):
            def process(self, state):
                observed.append(state.entry(LUMINANCE.key))
                if observed[-1] is None:
                    self.runtime.emit("SYNTHETIC_OPTIONAL_FALLBACK", "Synthetic no-op fallback: optional measurements absent", level="WARNING")
                return state
        self.register(OperationDescriptor("test.optional", 1, "Optional-context fixture", optional=(LUMINANCE,)), Fallback)
        measured = self.run_stage(stage())
        self.run_stage(stage("optional", "test.optional"), replace(measured, pixel_revision=1))
        self.assertIs(observed[-1], measured.entry(LUMINANCE.key))
        self.run_stage(stage("optional", "test.optional"), replace(measured, geometry_revision=1))
        self.assertIsNone(observed[-1])
        self.assertTrue(any(event["code"] == "SYNTHETIC_OPTIONAL_FALLBACK" and event["image_id"] == "image-test" for event in self.log.records))

    def test_prepare_process_release_failures_preserve_causes_and_release(self):
        for where in ("prepare", "prepare_interrupt", "process", "release", "process_and_release"):
            calls = []
            class Failing(ReferenceOperation):
                def prepare(self, runtime):
                    super().prepare(runtime)
                    calls.append("prepare")
                    if where == "prepare":
                        raise OSError("simulated preparation failure")
                    if where == "prepare_interrupt":
                        raise KeyboardInterrupt("simulated interruption during preparation")
                def process(self, state):
                    calls.append("process")
                    if where.startswith("process"):
                        try:
                            raise MemoryError("simulated bounded worker memory exhaustion")
                        except MemoryError as exc:
                            raise RetouchingError("SIMULATED_PROCESS_FAILURE", "simulated processing failure") from exc
                    return state
                def release(self):
                    calls.append("release")
                    if where in ("release", "process_and_release"):
                        raise OSError("simulated release failure")
            name = f"test.{where}"
            self.register(OperationDescriptor(name, 1, name), Failing)
            with self.subTest(where=where), self.assertRaises(KeyboardInterrupt if where == "prepare_interrupt" else Exception) as error:
                self.run_stage(stage("failure", name))
            self.assertEqual(calls[-1], "release")
            if where.startswith("process"):
                self.assertEqual(error.exception.code, "SIMULATED_PROCESS_FAILURE")
                event = next(e for e in reversed(self.log.records) if e["code"] == "STAGE_PROCESS_FAILED")
                self.assertIn("MemoryError", event["exception"])
                self.assertEqual(event["image_id"], "image-test")
            self.assertTrue(any(e["code"] == f"STAGE_{'PREPARE' if where.startswith('prepare') else 'RELEASE' if where == 'release' else 'PROCESS'}_FAILED" for e in self.log.records))

    def test_bad_stage_result_rejected(self):
        class Bad(ReferenceOperation):
            def process(self, state):
                return replace(state, metadata=SourceMetadata("replacement"))
        self.register(OperationDescriptor("test.bad", 1, "Bad result"), Bad)
        with self.assertRaises(RetouchingError) as error:
            self.run_stage(stage("bad", "test.bad"))
        self.assertEqual(error.exception.code, "STAGE_RESULT_INVALID")

    def test_invalid_working_pixels_rejected_and_caller_array_is_owned(self):
        for array in (np.zeros((1, 1, 3), dtype=np.uint8), np.zeros((0, 1, 3), dtype=np.float32),
                      np.full((1, 1, 3), np.nan, dtype=np.float32), np.full((1, 1, 3), 1.1, dtype=np.float32)):
            with self.assertRaises(RetouchingError):
                ImageState.from_pixels(array, self.state.metadata)
        original = np.full((2, 2, 3), .5, dtype=np.float32)
        state = ImageState.from_pixels(original, self.state.metadata)
        original[:] = 0
        self.assertEqual(float(state.pixels[0, 0, 0]), .5)

    def test_nonempty_startup_restore_and_explicit_file_preservation(self):
        explicit = self.root / "pipeline.json"
        atomic_json(explicit, pipeline(stage(), stage("e", "core.exposure", parameters={"stops": .25})))
        service = ApplicationService(self.root, load_config(self.root), self.log)
        snapshot = service.startup(LaunchOptions((), explicit, None), "directml")
        self.assertEqual(len(snapshot.stages), 2)
        self.assertFalse(snapshot.processing_available)
        service.pipeline_service.set_enabled("e", False)
        restored = ApplicationService(self.root, load_config(self.root), self.log).startup(LaunchOptions((), None, None), "directml")
        self.assertFalse(restored.stages[1].stage.enabled)
        self.assertEqual(restored.stages[1].stage.parameter("stops"), .25)
        self.assertTrue(read_json(explicit)["stages"][1]["enabled"])

    def test_headless_registry_service_and_executor_imports_remain_lazy(self):
        code = """
import sys
class RejectHeavy:
    def find_spec(self, fullname, *args):
        if fullname.startswith(('PySide6', 'shiboken6', 'onnxruntime', 'torch', 'numpy')):
            raise RuntimeError('Heavy import crossed boundary: ' + fullname)
sys.meta_path.insert(0, RejectHeavy())
from retouching_tool.application.pipeline_service import PipelineService
from retouching_tool.pipeline.registry import application_registry, reference_registry
from retouching_tool.pipeline.executor import StageSession
from retouching_tool.pipeline.image_state import ImageState
from retouching_tool.pipeline.definition import parse_pipeline
registry = reference_registry()
parse_pipeline({'schema_version': 1, 'name': 'Headless', 'stages': []}, registry)
assert len(registry.descriptors()) == 2
assert any(d.operation == 'retouch.deblur_restormer_motion' for d in application_registry().descriptors())
"""
        result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
