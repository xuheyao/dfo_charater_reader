"""Independent v0.6 source guards and immutable recording-overlay regressions."""
from __future__ import annotations
from dataclasses import asdict, replace
import hashlib
import json
import struct
import unittest
from unittest.mock import patch

from tests import test_service as fixtures
from dfo_reader.body_demos import BodyDemoSet
from dfo_reader.job_variants import BELLATRIX_SHA256, TEANA_JOB_ID, replay_profile
from dfo_reader.replay_outfit import OverlayComponent, actor_key, avatar_slot, plan_overlay
from dfo_reader.service import ReaderError, ReaderService
from dfo_reader.skill_replay import ReplayFrame, ReplayLayer, SkillReplay

BODY = fixtures.IMG
COAT = BODY.replace("/skin/", "/coat/").replace("body0000", "coat0000a")


def draw(path=BODY, *, role="body", index=2, **changes):
    return replace(ReplayLayer(path, index, 20, 30, 5, 8, -2, 0.3, 0.4,
        (255, 255, 255, 255), 2, role, 3, ((1, 2),), b"shader", (1, 0, 1)), **changes)


def recording(*layers):
    return SkillReplay("fixture.rep", 1.5, (ReplayFrame(10, 11, tuple(layers), (3,)),),
                       tuple(layer.image_path for layer in layers), 21, (), ())


class OverlayPlannerTests(unittest.TestCase):
    def test_interleaved_fx_and_weapon_are_same_objects_in_same_order(self):
        body = draw()
        coat = draw(COAT, role="clothes")
        fx = draw("sprite/effect/a.img", role="effects", index=14, x=15)
        weapon = draw("sprite/character/swordman/equipment/weapon/sword0101b.img", role="clothes")
        replay = recording(body, fx, weapon, coat)
        before = asdict(replay)
        new = COAT.replace("0000a", "0001d")
        plan = plan_overlay(replay, BODY.rsplit("/", 1)[0] + "/",
            components=(OverlayComponent("skin", BODY, "skin"), OverlayComponent("coat", new, "coat")),
            enabled_slots=("skin", "coat"), apply=True)
        self.assertTrue(plan.supported)
        self.assertEqual(plan.uncovered_samples, ())
        retained = [value.source for value in plan.frames[0] if not value.archive_id]
        self.assertEqual(retained, [fx, weapon])
        self.assertIs(retained[0], fx)
        self.assertIs(retained[1], weapon)
        new_draw = next(value.source for value in plan.frames[0] if value.slot == "coat")
        self.assertEqual(actor_key(new_draw), actor_key(body))
        self.assertEqual(asdict(replay), before)

    def test_opaque_body_only_nonmonotone_weapon_anchors_fall_back(self):
        weapon = draw("sprite/character/swordman/equipment/weapon/sword0101b.img", role="clothes")
        replay = recording(weapon, draw())  # weight650 before body50
        plan = plan_overlay(replay, BODY.rsplit("/", 1)[0], components=(OverlayComponent("coat", COAT, "coat"),),
                            enabled_slots=("coat",), apply=True)
        self.assertEqual(plan.uncovered_samples, (0,))
        self.assertEqual([value.source for value in plan.frames[0]], list(replay.frames[0].layers))

    def test_orphan_clothing_duplicate_body_and_unknown_suffix_keep_whole_sample(self):
        cases = ((draw(), draw(COAT, role="clothes", x=21)),
                 (draw(), draw()), (draw(), draw(COAT.replace("0000a", "0000z"), role="clothes")))
        for layers in cases:
            with self.subTest(layers=layers):
                replay = recording(*layers)
                plan = plan_overlay(replay, BODY.rsplit("/", 1)[0], apply=True)
                self.assertEqual(plan.uncovered_samples, (0,))
                self.assertTrue(plan.diagnostics)

    def test_tinted_body_only_shadow_acquires_only_selected_skin(self):
        replay = recording(draw(rgba=(0, 0, 0, 100)))
        skin = BODY.replace("0000", "0001")
        plan = plan_overlay(replay, BODY.rsplit("/", 1)[0], apply=True,
            components=(OverlayComponent("skin", skin, "skin"), OverlayComponent("coat", COAT, "coat")),
            enabled_slots=("skin", "coat"))
        self.assertEqual([value.slot for value in plan.frames[0]], ["skin"])
        self.assertEqual(actor_key(plan.frames[0][0].source), actor_key(replay.frames[0].layers[0]))

    def test_component_validation_failure_keeps_complete_sample(self):
        replay = recording(draw(), draw(COAT, role="clothes"))
        plan = plan_overlay(replay, BODY.rsplit("/", 1)[0], apply=True,
            components=(OverlayComponent("coat", COAT, "coat"),), enabled_slots=("coat",),
            validate=lambda component, body: (False, "canvas mismatch"))
        self.assertEqual(plan.uncovered_samples, (0,))
        self.assertEqual([value.source for value in plan.frames[0]], list(replay.frames[0].layers))


class ServiceOverlayTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body
    _public_replay = fixtures.ServiceTests._public_replay
    _mock_replay = fixtures.ServiceTests._mock_replay

    def setup_recording(self):
        self._public_replay()
        fx = "sprite/character/swordman/effect/fixture.img"
        self.write_pack("sprite_character_swordman_effect_fixture.npk", [(fx, fixtures.image())])
        self.reader = ReaderService()
        self.addCleanup(self.reader.close)
        self.character = self.reader.scan(self.root).characters[0]
        raw = self._mock_replay(scale=-2)
        raw = replace(raw, frames=tuple(replace(frame, layers=(frame.layers[0],
            replace(frame.layers[0], image_path=fx, role="effects"),
            replace(frame.layers[0], image_path=COAT, role="clothes"))) for frame in raw.frames), strings=(BODY, COAT, fx))
        with patch("dfo_reader.skill_replay.load_replay", return_value=raw):
            clip = self.reader.load_clip(self.character.id, self.character.jobs[0].id, "public-skill:Male Slayer:44")
        self.assertTrue(clip.can_override_outfit)
        return clip, raw

    def test_overlay_reuses_fx_and_preserves_all_sample_values_and_affine_state(self):
        clip, raw = self.setup_recording()
        wardrobe = self.reader.wardrobe(self.character.id)
        skin = next(slot for slot in wardrobe.slots if slot.id == "skin").items[1]
        outfit = {slot: dict(value) for slot, value in wardrobe.default_outfit.items()}
        outfit["skin"]["item_id"] = skin.id
        with patch("dfo_reader.skill_replay.load_replay", side_effect=AssertionError("must not decode recording again")):
            result = self.reader.apply_recording_outfit(self.character.id, clip, outfit)
            again = self.reader.apply_recording_outfit(self.character.id, result, wardrobe.default_outfit)
        self.assertEqual(result.outfit_status, "render_overlay")
        for before, after, reverted in zip(clip.frames, result.frames, again.frames):
            self.assertEqual((after.source_index, after.source_tick, after.duration_ms, after.preview_duration_ms, after.image_index),
                (before.source_index, before.source_tick, before.duration_ms, before.preview_duration_ms, before.image_index))
            fx = next(layer for layer in before.layers if layer.kind == "effects")
            self.assertIs(next(layer for layer in after.layers if layer.kind == "effects"), fx)
            self.assertIs(next(layer for layer in reverted.layers if layer.kind == "effects"), fx)
            body = next(layer for layer in after.layers if layer.kind == "body")
            self.assertEqual((body.x, body.y), (before.layers[0].x, before.layers[0].y))
            self.assertEqual((body.render_transform.scale_x, body.render_transform.scale_y), (-2, -2))
            self.assertEqual(body.render_transform.offset_x, 2)  # selected crop7 minus original pivot5
            self.assertIn("RENDER_OVERLAY=", body.source)
        self.assertIs(result._recording_origin, clip)
        self.assertNotIn("_recording_context", asdict(result))

    def test_short_or_wrong_canvas_component_falls_back_with_concrete_indices(self):
        clip, raw = self.setup_recording()
        self.reader.close()
        path = COAT.replace("0000a", "0001a")
        self.write_pack(fixtures.SKIN.replace("skin.npk", "coat.npk"), [(COAT, fixtures.image()),
            (path, fixtures.image(colors=((1, 2, 3, 255),)))])
        self.character = self.reader.scan(self.root).characters[0]
        with patch("dfo_reader.skill_replay.load_replay", return_value=raw):
            clip = self.reader.load_clip(self.character.id, self.character.jobs[0].id, "public-skill:Male Slayer:44")
        slot = next(slot for slot in self.reader.wardrobe(self.character.id).slots if slot.id == "coat")
        result = self.reader.apply_recording_outfit(self.character.id, clip, {"coat": {"item_id": slot.items[1].id}})
        self.assertEqual(result.outfit_status, "partial_overlay")
        self.assertIn("取樣索引：0, 1", "\n".join(result.outfit_diagnostics))
        for before, after in zip(clip.frames, result.frames):
            self.assertEqual(before.layers, after.layers)
            self.assertTrue(all(left is right for left, right in zip(before.layers, after.layers)))

    def test_overlay_rejects_foreign_and_reopened_source_context(self):
        clip, raw = self.setup_recording()
        with self.assertRaises(ReaderError):
            self.reader.apply_recording_outfit("swordman", clip, {})
        self.reader.scan(self.root)
        with self.assertRaises(ReaderError):
            self.reader.apply_recording_outfit(self.character.id, clip, {})

    def test_overlay_memory_budget_retains_baseline_without_partial_decode(self):
        clip, raw = self.setup_recording()
        wardrobe = self.reader.wardrobe(self.character.id)
        skin = next(slot for slot in wardrobe.slots if slot.id == "skin").items[1]
        self.reader.max_clip_bytes = 1
        result = self.reader.apply_recording_outfit(self.character.id, clip, {"skin": {"item_id": skin.id}})
        self.assertEqual(result.outfit_status, "recorded_outfit_fallback")
        self.assertIs(result.frames, clip.frames)
        self.assertIn("預算", "\n".join(result.outfit_diagnostics))

    def test_selected_same_count_wrong_canvas_retains_all_original_draws(self):
        clip, raw = self.setup_recording()
        skin_path = BODY.replace("0000", "0001")
        wrong = bytearray(fixtures.image(x=7))
        for index in range(3):
            struct.pack_into("<i", wrong, 32 + index * 36 + 28, 12)
        self.write_pack(fixtures.SKIN, [(BODY, fixtures.image()), (skin_path, bytes(wrong))])
        # Reopen first so the source metadata belongs to one consistent state.
        self.character = self.reader.scan(self.root).characters[0]
        with patch("dfo_reader.skill_replay.load_replay", return_value=raw):
            clip = self.reader.load_clip(self.character.id, self.character.jobs[0].id, "public-skill:Male Slayer:44")
        skin = next(slot for slot in self.reader.wardrobe(self.character.id).slots if slot.id == "skin").items[1]
        result = self.reader.apply_recording_outfit(self.character.id, clip, {"skin": {"item_id": skin.id}})
        self.assertEqual(result.outfit_status, "partial_overlay")
        self.assertTrue(any("畫布" in message for message in result.outfit_diagnostics))
        self.assertTrue(all(left.layers == right.layers for left, right in zip(clip.frames, result.frames)))

    def test_pose_and_local_action_capability_is_explicit(self):
        self.setup_body()
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        clip = reader.load_pose(character.id, reader.pose_library(character.id)[0].id, 1)
        self.assertTrue(clip.can_override_outfit)
        self.assertIn("skin", clip.outfit_supported_slots)


class PublicTreeTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body

    def catalog(self, rows):
        self.setup_body()
        folder = self.packs / "数据列表"
        folder.mkdir(exist_ok=True)
        (folder / "公开技能目录.json").write_text(json.dumps(rows), encoding="utf-8")
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        return reader, character

    def row(self, pageid, title, owners, level="10", type="Active"):
        return {"pageid": pageid, "title": title, "required_level": level, "type": type,
                "categories": [], "owners": [{"base": base, "name": name, "family": "swordman",
                    "base_cn": "通用技能" if base == "Common" else base} for base, name in owners]}

    def test_common_and_inherited_skills_only_base_and_native_positions_unknown(self):
        owner = "Male Slayer"
        rows = [self.row(1, "Shared", [(owner, owner), (owner, "Advanced")]),
                self.row(2, "Exclusive", [(owner, "Advanced")], "30", "Passive"),
                self.row(3, "Common skill", [("Common", "Common")], "1")]
        reader, character = self.catalog(rows)
        base = reader.skill_tree(character.id, character.id + "|" + owner)
        advanced = reader.skill_tree(character.id, character.id + "|Advanced")
        self.assertEqual({node.label for node in base.nodes}, {"Shared", "Common skill"})
        self.assertEqual([node.label for node in advanced.nodes], ["Exclusive"])
        self.assertEqual(advanced.nodes[0].required_level, 30)
        self.assertFalse(advanced.native_layout_verified)
        self.assertIsNone(advanced.nodes[0].source_row)
        self.assertEqual(advanced.nodes[0].prerequisites, ())
        # v0.5.1 local source references may name a shared skill under an
        # advancement. Display deduplication must not invalidate that source.
        restored = reader.load_clip(character.id, character.id + "|Advanced", "public-skill:Male Slayer:1")
        self.assertEqual(restored.sequence_source, "metadata_only")
        with self.assertRaises(ReaderError):
            reader.load_clip(character.id, character.id + "|" + owner, "public-skill:Male Slayer:2")

    def test_native_icon_raw_hash_guard_and_unmapped_fallback(self):
        reader, character = self.catalog([self.row(44, "Icon", [("Male Slayer", "Male Slayer")])])
        path = "sprite/character/swordman/effect/skillicon.img"
        pack = "sprite_character_swordman_effect.npk"
        self.write_pack(pack, [(path, fixtures.image())])
        reader.scan(self.root)
        from PIL import Image
        canvas = Image.new("RGBA", (10, 10)); canvas.putpixel((4, 6), (255, 0, 0, 255))
        ref = {"archive_id": pack, "entry_name": path, "image_index": 0, "size": (10, 10),
            "pixel_sha256": hashlib.sha256(canvas.tobytes()).hexdigest(), "reference_url": "https://example.test/icon",
            "reference_sha1": "fixture", "evidence": "independent fixture", "match_indices": (0,)}
        with patch.dict("dfo_reader.skill_icons.ICON_REFERENCES", {("Male Slayer", 44): ref}, clear=True), \
             patch.dict("dfo_reader.skill_icons.ICON_VERIFICATION_METHODS", {("Male Slayer", 44): "visual_reviewed_native_icon"}, clear=True):
            cell = reader.skill_icon(character.id, "public-skill:Male Slayer:44")
            self.assertEqual((cell.status, cell.icon_kind), ("ok", "visual_reviewed_native_icon"))
            reader._thumbnail_cache.clear()
            with patch.dict(ref, {"pixel_sha256": "0" * 64}):
                failed = reader.skill_icon(character.id, "public-skill:Male Slayer:44")
            self.assertEqual(failed.status, "unavailable")
        self.assertEqual(reader.skill_icon(character.id, "unknown").status, "unavailable")

    def test_demo_empty_sequences_and_payload_digest_are_independent_guards(self):
        self.setup_body()
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        demo = BodyDemoSet("sm_body0000.img", 3, (0,), (1,), (2,), (0,), entry_sha256="0" * 64)
        with patch.dict("dfo_reader.body_demos.DEMOS", {"swordman": demo}, clear=True):
            self.assertTrue(all(not action.available for action in reader.basic_actions(character.id)))
        with patch.dict("dfo_reader.body_demos.DEMOS", {"swordman": replace(demo, entry_sha256="")}, clear=True):
            actions = reader.basic_actions(character.id)
        self.assertEqual(sum(action.available for action in actions), 4)
        self.assertTrue(all(not action.available for action in actions if action.id.rsplit(":", 1)[1] in ("attack", "jump", "crouch")))

    def test_transformation_profile_binds_digest_and_identity(self):
        self.assertEqual(replay_profile("public:Female Mage", "Mage/Bellatrix.rep", BELLATRIX_SHA256)["initial_sample_index"], 127)
        self.assertFalse(replay_profile("public:Female Mage", "Mage/Bellatrix.rep", "0" * 64))
        self.assertFalse(replay_profile("public:Male Mage", "Mage/Bellatrix.rep", BELLATRIX_SHA256))


if __name__ == "__main__":
    unittest.main()
