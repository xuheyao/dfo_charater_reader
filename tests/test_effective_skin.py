"""Wardrobe skin is the actual pose source, with strict original index bounds."""
from copy import deepcopy
from dataclasses import replace
import unittest
from unittest.mock import patch

from tests import test_service as fixtures
from dfo_reader.service import ReaderError, ReaderService
from dfo_reader.wardrobe_state import new_character_state, select_item
from dfo_reader.body_demos import BodyDemoSet


class EffectiveSkinTests(unittest.TestCase):
    setUp = fixtures.ServiceTests.setUp
    tearDown = fixtures.ServiceTests.tearDown
    write_pack = fixtures.ServiceTests.write_pack
    setup_body = fixtures.ServiceTests.setup_body

    def reader(self):
        self.setup_body()
        selected = fixtures.IMG.replace("0000", "0001")
        self.write_pack(fixtures.SKIN, [(fixtures.IMG, fixtures.image()),
            (selected, fixtures.image(colors=((1, 2, 3, 255), (5, 6, 7, 255)), x=8))])
        reader = ReaderService()
        self.addCleanup(reader.close)
        character = reader.scan(self.root).characters[0]
        wardrobe = reader.wardrobe(character.id)
        skin = next(slot for slot in wardrobe.slots if slot.id == "skin")
        item = next(item for item in skin.items if item.entry_names == (selected,))
        outfit = deepcopy(wardrobe.default_outfit)
        outfit["skin"] = {"enabled": True, "item_id": item.id}
        return reader, character.id, fixtures.SKIN + "::" + fixtures.IMG, item, outfit

    def test_pose_pixels_and_references_follow_selected_skin_not_stale_table(self):
        reader, character, original, item, outfit = self.reader()
        effective = reader.effective_pose_table(character, outfit)
        self.assertEqual(effective.entry_name, item.entry_names[0])
        self.assertEqual(effective.frame_count, 2)
        clip = reader.load_pose(character, original, 1, outfit=outfit)
        self.assertEqual(clip.body_sheet_id, effective.id)
        self.assertEqual(clip.frames[0].body_sheet_id, effective.id)
        self.assertEqual(clip.frames[0].image_index, 1)
        body = next(layer for layer in clip.frames[0].layers if layer.kind == "body")
        self.assertIn(item.entry_names[0] + "#IMG1", body.source)
        self.assertEqual(body.image.getpixel((0, 0)), (5, 6, 7, 255))
        self.assertTrue(all(fixtures.IMG not in path for path in clip.source_paths))
        self.assertIsNone(clip.frames[0].duration_ms)

    def test_gallery_single_preview_and_local_batch_share_the_same_effective_table(self):
        reader, character, original, _, outfit = self.reader()
        effective = reader.effective_pose_table(character, outfit)
        page = reader.pose_page(character, original, page_size=2, outfit=outfit, apply_outfit=True)
        self.assertEqual(page.total_items, 2)
        self.assertEqual([cell.image_index for cell in page.items], [0, 1])
        self.assertTrue(all(cell.id.startswith(effective.id + "#IMG") for cell in page.items))
        definition = {"body_sheet_id": original, "frames": [{"image_index": 0, "duration_ms": 40},
                      {"image_index": 1, "duration_ms": 70}]}
        before = deepcopy(definition)
        clip = reader.build_custom_clip(character, definition, outfit=outfit)
        self.assertEqual([frame.body_sheet_id for frame in clip.frames], [effective.id, effective.id])
        self.assertEqual([frame.image_index for frame in clip.frames], [0, 1])
        self.assertEqual([frame.duration_ms for frame in clip.frames], [40, 70])
        self.assertEqual(definition, before)

    def test_short_skin_cannot_clamp_or_remap_an_original_index_or_page(self):
        reader, character, original, _, outfit = self.reader()
        with self.assertRaisesRegex(ReaderError, "0–1"):
            reader.load_pose(character, original, 2, outfit=outfit)
        with self.assertRaisesRegex(ReaderError, "未改用其他索引"):
            reader.pose_page(character, original, 1, page_size=2, outfit=outfit, apply_outfit=True)
        with self.assertRaisesRegex(ReaderError, "0–1"):
            reader.build_custom_clip(character, {"body_sheet_id": original,
                "frames": [{"image_index": 0, "duration_ms": 10}, {"image_index": 2, "duration_ms": 10}]}, outfit=outfit)

    def test_hidden_skin_and_nude_hair_overlay_keep_identity_without_mutating_state(self):
        reader, character, original, item, outfit = self.reader()
        outfit["skin"]["enabled"] = False
        before = deepcopy(outfit)
        expected = reader.effective_pose_table(character, outfit)
        bare = reader.load_pose(character, original, 1, outfit=outfit, apply_outfit=False)
        hairy = reader.load_pose(character, original, 1, outfit=outfit, apply_outfit=False, keep_hair=True)
        self.assertEqual(bare.frames[0].body_sheet_id, expected.id)
        self.assertTrue(any(item.entry_names[0] in layer.source for layer in bare.frames[0].layers))
        self.assertTrue(any("/hair/" in layer.source for layer in hairy.frames[0].layers))
        self.assertEqual(outfit, before)

    def test_state_object_source_validation_and_missing_skin_never_fall_back(self):
        reader, character, original, item, _ = self.reader()
        state = select_item(new_character_state(reader.wardrobe(character)), "skin", item.id)
        self.assertEqual(reader.effective_pose_table(character, state).entry_name, item.entry_names[0])
        with self.assertRaises(ReaderError):
            reader.effective_pose_table(character, replace(state, source_key="different-source"))
        missing = select_item(state, "skin", "missing-skin")
        values = dict(missing.slots)
        values["skin"] = replace(values["skin"], enabled=False)
        with self.assertRaises(ReaderError):
            reader.effective_pose_table(character, replace(missing, slots=values))
        self.assertEqual(reader.effective_pose_table(character).id, original)

    def test_skin_replacement_in_coat_archive_keeps_its_real_archive_reference(self):
        reader, character, original, _, _ = self.reader()
        reader.close()
        replacement = fixtures.IMG.replace("0000", "0999")
        coat_archive = fixtures.SKIN.replace("skin.npk", "coat.npk")
        coat = fixtures.IMG.replace("/skin/", "/coat/").replace("body0000", "coat0000a")
        self.write_pack(coat_archive, [(coat, fixtures.image()), (replacement, fixtures.image())])
        reader.scan(self.root)
        wardrobe = reader.wardrobe(character)
        item = next(item for slot in wardrobe.slots if slot.id == "skin" for item in slot.items if item.archive_id == coat_archive)
        outfit = {"skin": {"enabled": True, "item_id": item.id}}
        effective = reader.effective_pose_table(character, outfit)
        self.assertEqual(effective.id, coat_archive + "::" + replacement)
        clip = reader.load_pose(character, original, 0, outfit=outfit)
        self.assertEqual(clip.frames[0].body_sheet_id, effective.id)
        self.assertTrue(any(coat_archive in source.lower() and replacement in source for source in clip.source_paths))

    def test_standing_logo_requires_selected_skin_shape_compatibility_and_names_actual_table(self):
        reader, character, _, item, outfit = self.reader()
        reviewed = BodyDemoSet("sm_body0000.img", 3, (2,), (), (), ())
        with patch.dict("dfo_reader.body_demos.DEMOS", {"swordman": reviewed}):
            self.assertEqual(reader.outfit_standing_thumbnail(character, outfit).status, "unavailable")
        reader.close()
        self.write_pack(fixtures.SKIN, [(fixtures.IMG, fixtures.image()),
            (item.entry_names[0], fixtures.image(colors=((1, 2, 3, 255),) * 3, x=4))])
        reader.scan(self.root)
        with patch.dict("dfo_reader.body_demos.DEMOS", {"swordman": reviewed}):
            logo = reader.outfit_standing_thumbnail(character, outfit)
        self.assertEqual(logo.status, "ok")
        self.assertEqual(logo.image_index, 2)
        self.assertTrue(logo.id.startswith(item.archive_id + "::" + item.entry_names[0] + "#IMG"))


if __name__ == "__main__":
    unittest.main()
