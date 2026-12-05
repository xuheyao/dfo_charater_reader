"""Real-source grouping, independent slot controls and local pose adapters."""
from __future__ import annotations
import json
import struct
import unittest
from unittest.mock import patch

from tests import test_service as fixtures
from dfo_reader.service import ReaderError, ReaderService
from dfo_reader.wardrobe import item_groups, layer_weight

IMG, SKIN, image = fixtures.IMG, fixtures.SKIN, fixtures.image


class WardrobeNameTests(unittest.TestCase):
    def test_suffix_components_are_grouped_but_tn_and_masks_are_separate(self):
        root = "sprite/character/archer/equipment/avatar/coat/"
        names = [root + value for value in ("(tn)ac_coat0000a.img", "ac_coat0000b.img",
                 "ac_coat0000a.img", "ac_coat0000d.img", "ac_coat0000a2.img",
                 "ac_coat0000a_mask1.img", "unknown.img")]
        slot = item_groups("coat.npk", "source/coat.npk", "coat", names)
        plain = next(item for item in slot.items if item.id == slot.default_item_id)
        self.assertEqual(plain.label, "ac_coat0000")
        self.assertEqual(len(plain.entry_names), 4)
        self.assertTrue(all("(tn)" not in name and "mask" not in name for name in plain.entry_names))
        self.assertEqual(sum(len(item.entry_names) for item in slot.items), len(names))
        self.assertEqual(len(slot.items), 4)
        self.assertTrue(all(item.frame_count is None for item in slot.items))

    def test_suffix_order_places_back_hair_and_pants_under_front_clothes(self):
        values = [("ac_hair0000a.img", "hair"), ("ac_pants0000d.img", "pants"),
                  ("ac_hair0000d.img", "hair"), ("ac_coat0000a.img", "coat"),
                  ("ac_body0000.img", "skin")]
        ordered = sorted(values, key=lambda value: layer_weight(*value))
        self.assertEqual([slot for _, slot in ordered], ["skin", "hair", "pants", "coat", "hair"])


# Give the fixture helpers to a fresh class, without inheriting its test methods.
class AvatarAdapterTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body
    source = fixtures.ServiceTests.source

    def service(self):
        self.setup_body()
        self.reader = ReaderService()
        self.addCleanup(self.reader.close)
        self.character = self.reader.scan(self.root).characters[0]
        self.table = self.reader.pose_library(self.character.id)[0]
        return self.reader

    def test_wardrobe_discovers_every_real_slot_and_d_suffix_default(self):
        self.setup_body()
        pants = IMG.replace("/skin/", "/pants/").replace("body0000", "pants0000d")
        path = self.write_pack(SKIN.replace("skin.npk", "pants.npk"), [(pants, image())])
        before = path.read_bytes()
        face = IMG.replace("/skin/", "/face/").replace("body0000", "face0100b")
        self.write_pack(SKIN.replace("skin.npk", "face.npk"), [(face, image())])
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        wardrobe = reader.wardrobe(character.id)
        self.assertEqual({slot.id for slot in wardrobe.slots}, {"skin", "shoes", "pants", "coat", "hair", "face"})
        self.assertTrue(wardrobe.default_outfit["pants"]["enabled"])
        self.assertFalse(wardrobe.default_outfit["face"]["enabled"])
        clip = reader.load_pose(character.id, reader.pose_library(character.id)[0].id, 0)
        self.assertTrue(any("pants0000d.img#IMG0" in layer.source for layer in clip.frames[0].layers))
        self.assertEqual(path.read_bytes(), before)

    def test_every_skin_table_has_its_own_range_and_canonical_reference(self):
        reader = self.service()
        tables = reader.pose_library(self.character.id)
        self.assertEqual(len(tables), 2)
        self.assertEqual([table.frame_count for table in tables], [3, 3])
        second = reader.load_pose(self.character.id, tables[1].id, 2)
        self.assertEqual(second.sequence_source, "image_slice")
        self.assertEqual(second.timing_source, "preview_only")
        self.assertIsNone(second.duration_ms)
        self.assertIsNone(second.frames[0].duration_ms)
        self.assertEqual(second.body_sheet_id, tables[1].id)
        self.assertEqual(second.frames[0].body_sheet_id, tables[1].id)
        self.assertEqual(second.frames[0].layers[0].x, 2)
        self.assertTrue(all(layer.image.size == (1, 1) for layer in second.frames[0].layers))

    def test_each_slot_visibility_and_replacement_is_independent(self):
        reader = self.service()
        wardrobe = reader.wardrobe(self.character.id)
        outfit = wardrobe.default_outfit
        outfit = {key: dict(value) for key, value in outfit.items()}
        outfit["pants"]["enabled"] = False
        outfit["hair"]["enabled"] = False
        clip = reader.load_pose(self.character.id, self.table.id, 0, outfit=outfit)
        names = [layer.source for layer in clip.frames[0].layers]
        self.assertFalse(any("/pants/" in name or "/hair/" in name for name in names))
        self.assertTrue(any("/coat/" in name for name in names))
        self.assertTrue(any("/shoes/" in name for name in names))
        self.assertTrue(reader.wardrobe(self.character.id).default_outfit["pants"]["enabled"])
        outfit["skin"]["enabled"] = False
        hidden = reader.load_pose(self.character.id, self.table.id, 0, outfit=outfit)
        self.assertFalse(any(layer.kind == "body" for layer in hidden.frames[0].layers))

    def test_short_component_keeps_valid_frames_and_reports_missing_index(self):
        reader = self.service()
        reader.close()
        pants = IMG.replace("/skin/", "/pants/").replace("body0000", "pants0000d")
        self.write_pack(SKIN.replace("skin.npk", "pants.npk"), [(pants, image(colors=((3, 4, 5, 255),)))])
        reader.scan(self.root)
        clip = reader.load_clip(self.character.id, "", "npk:" + SKIN)
        self.assertEqual(len(clip.frames), 3)
        self.assertTrue(any("pants0000d" in layer.source for layer in clip.frames[0].layers))
        self.assertFalse(any("pants0000d" in layer.source for layer in clip.frames[1].layers))
        self.assertTrue(any("沒有圖片索引 1" in note for note in clip.notes))

    def test_local_gaps_mixed_tables_and_zero_duration_are_preserved_exactly(self):
        reader = self.service()
        tables = reader.pose_library(self.character.id)
        definition = {"label": "local", "body_sheet_id": tables[0].id,
            "frames": [{"image_index": 2, "duration_ms": 45}, {"image_index": None, "duration_ms": 27},
                       {"image_index": 0, "duration_ms": 0, "body_sheet_id": tables[1].id}],
            "source_ref": {"action_id": "read-only-original"}}
        clip = reader.build_custom_clip(self.character.id, definition)
        self.assertEqual([frame.image_index for frame in clip.frames], [2, None, 0])
        self.assertEqual([frame.duration_ms for frame in clip.frames], [45, 27, 0])
        self.assertEqual([frame.source_index for frame in clip.frames], [0, 1, 2])
        self.assertEqual(clip.frames[1].layers, ())
        self.assertEqual(clip.frames[2].body_sheet_id, tables[1].id)
        self.assertEqual(clip.body_sheet_id, "")
        self.assertEqual((clip.duration_ms, clip.timing_source, clip.sequence_source), (72, "authored", "local_action"))
        self.assertEqual(definition["source_ref"]["action_id"], "read-only-original")
        empty = reader.build_custom_clip(self.character.id, {"frames": []})
        self.assertEqual((empty.frames, empty.duration_ms), ((), 0))

    def test_invalid_table_index_and_foreign_item_do_not_guess(self):
        reader = self.service()
        for index in (-1, 3, True, 2.5):
            with self.assertRaises(ReaderError):
                reader.load_pose(self.character.id, self.table.id, index)
        with self.assertRaises(ReaderError):
            reader.load_pose(self.character.id, "other.npk::foreign.img", 0)
        with self.assertRaises(ReaderError):
            reader.load_pose(self.character.id, self.table.id, 0, outfit={"pants": {"item_id": "foreign"}})
        with self.assertRaises(ReaderError):
            reader.load_pose(self.character.id, self.table.id, 0, outfit={"unknown": {"enabled": True}})

    def test_source_bound_demo_guard_keeps_small_fixture_unavailable(self):
        reader = self.service()
        actions = reader.basic_actions(self.character.id)
        self.assertEqual(len(actions), 7)
        self.assertTrue(all(not action.available for action in actions))
        self.assertTrue(all(action.kind == "基礎動作演示" for action in actions))
        clip = reader.load_clip(self.character.id, "", actions[0].id)
        self.assertEqual(clip.frames, ())
        self.assertEqual(clip.sequence_source, "visual_template")

    def test_repeated_local_pose_shares_pixels_under_source_memory_budget(self):
        reader = self.service()
        reader.max_clip_bytes = 20  # body + four one-pixel clothing components
        clip = reader.build_custom_clip(self.character.id, {"body_sheet_id": self.table.id,
            "frames": [{"image_index": 0, "duration_ms": 3}] * 100})
        self.assertEqual(len(clip.frames), 100)
        self.assertIs(clip.frames[0].layers[0].image, clip.frames[99].layers[0].image)

    def test_explicit_body_reference_skips_unsupported_recordings_without_alias_guess(self):
        from dfo_reader.skill_replay import ReplayFormatError
        self.setup_body()
        data = self.packs / "数据列表"
        data.mkdir()
        row = {"pageid": 1, "title": "Test", "type": "Active", "removed": False,
               "owners": [{"base": "Creator", "name": "Creator", "family": "mage"}]}
        (data / "公开技能目录.json").write_text(json.dumps([row]), encoding="utf-8")
        folder = self.root / "Replay/SkillReplay/CreatorMage"
        folder.mkdir(parents=True)
        for name in ("A", "B", "C", "D"):
            (folder / (name + ".rep")).write_bytes(b"read-only-mock")
        reader = ReaderService()
        self.addCleanup(reader.close)
        reader.scan(self.root)
        replay = fixtures.ServiceTests._mock_replay(self)
        with patch("dfo_reader.skill_replay.load_replay", side_effect=[ReplayFormatError("unknown")] * 3 + [replay]) as load:
            wardrobe = reader.wardrobe("public:Creator")
        self.assertEqual(load.call_count, 4)
        self.assertEqual(len(wardrobe.slots), 5)
        self.assertIn("D.rep", reader._state.body_group_evidence["public:Creator"][0])
        self.assertEqual(reader._state.character_groups["public:Creator"].id, "swordman")
        # The deliberately different public family did not select an alias;
        # only the mocked real draw path established this exact source group.
        self.assertEqual(reader.pose_library("public:Creator")[0].id, SKIN + "::" + IMG)

    def test_copied_replay_pose_has_an_exact_body_table_and_ambiguous_actor_is_gap(self):
        from dataclasses import replace
        self.setup_body()
        data = self.packs / "数据列表"
        data.mkdir()
        row = {"pageid": 44, "title": "Test Skill", "type": "Active", "removed": False,
               "owners": [{"base": "Male Slayer", "name": "Test", "family": "swordman"}]}
        (data / "公开技能目录.json").write_text(json.dumps([row]), encoding="utf-8")
        folder = self.root / "Replay/SkillReplay/Swordman"
        folder.mkdir(parents=True)
        (folder / "TestSkill.rep").write_bytes(b"read-only-mock")
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        replay = fixtures.ServiceTests._mock_replay(self)
        with patch("dfo_reader.skill_replay.load_replay", return_value=replay):
            clip = reader.load_clip(character.id, "", "public-skill:Male Slayer:44")
        self.assertEqual(clip.body_sheet_id, SKIN + "::" + IMG)
        self.assertTrue(all(frame.body_sheet_id == clip.body_sheet_id for frame in clip.frames))
        first = replay.frames[0]
        other_actor = replace(first.layers[0], x=80)
        changed = replace(replay, frames=(replace(first, layers=first.layers + (other_actor,)),))
        # Give the changed mocked recording its corresponding new file identity
        # so this exercises ambiguity after source-cache invalidation.
        (folder / "TestSkill.rep").write_bytes(b"read-only-mock-with-second-actor")
        with patch("dfo_reader.skill_replay.load_replay", return_value=changed):
            ambiguous = reader.load_clip(character.id, "", "public-skill:Male Slayer:44")
        self.assertIsNone(ambiguous.frames[0].image_index)
        self.assertEqual(ambiguous.frames[0].body_sheet_id, "")

    def test_internal_slot_paths_override_the_containing_package_name(self):
        self.setup_body()
        body_override = IMG.replace("body0000", "body80300")
        coat_name = IMG.replace("/skin/", "/coat/").replace("body0000", "coat0000a")
        archive = SKIN.replace("skin.npk", "coat.npk")
        self.write_pack(archive, [(coat_name, image()), (body_override, image(x=8))])
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        wardrobe = reader.wardrobe(character.id)
        coat = next(slot for slot in wardrobe.slots if slot.id == "coat")
        skin = next(slot for slot in wardrobe.slots if slot.id == "skin")
        self.assertFalse(any("/skin/" in name for item in coat.items for name in item.entry_names))
        self.assertTrue(any(item.archive_id == archive and body_override in item.entry_names for item in skin.items))
        table = next(table for table in reader.pose_library(character.id) if table.archive_id == archive)
        self.assertEqual(table.id, archive + "::" + body_override)
        clip = reader.load_pose(character.id, table.id, 0)
        self.assertEqual(clip.frames[0].layers[0].x, 3)
        self.assertIn("body0000.img", next(slot for slot in wardrobe.slots if slot.id == "skin").default_item_id)

    def test_only_exact_offcanvas_avatar_placeholder_is_omitted_without_codec_guess(self):
        def marker(x):
            payload = b"\x78\x9c\x9d\x92"
            row = struct.pack("<9i", 14, 6, 1, 1, 4, x, 0, 10, 10)
            return b"Neople Img File\0" + struct.pack("<4i", 36, 0, 4, 1) + struct.pack("<i", 1) + b"\0" * 4 + row + payload
        self.setup_body()
        coat_a = IMG.replace("/skin/", "/coat/").replace("body0000", "coat0000a")
        coat_b = coat_a.replace("0000a", "0000b")
        archive = SKIN.replace("skin.npk", "coat.npk")
        self.write_pack(archive, [(coat_a, image()), (coat_b, marker(10))])
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        table = reader.pose_library(character.id)[0]
        clip = reader.load_pose(character.id, table.id, 0)
        self.assertTrue(any("佔位層" in note for note in clip.notes))
        self.assertFalse(any("未能解碼" in note for note in clip.notes))
        self.assertTrue(any(coat_b in source for source in clip.source_paths))
        reader.close()
        self.write_pack(archive, [(coat_a, image()), (coat_b, marker(9))])
        reader.scan(self.root)
        visible_but_bad = reader.load_pose(character.id, table.id, 0)
        self.assertTrue(any("未能解碼" in note for note in visible_but_bad.notes))


if __name__ == "__main__":
    unittest.main()
